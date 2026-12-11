"""Persist saved flights and coordinate provider polling and entity updates."""
import asyncio
from datetime import timedelta
import logging
import re
from zoneinfo import ZoneInfo

from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.storage import Store

from .model import (
    ACTIVITY_EVENT_FLAGS, DEFAULT_ACTIVITY_LEAD_MINUTES, DOMAIN, IDENTITY, MOVING, TERMINAL,
    active, activity_start_events, expected_departure, instant, landing_time,
    lifecycle_event, manual_tracking_available, new_record, phase, utc_now,
)
from .provider import TTL, Provider, airport, at, codes, merge, parse_flight, resolve, same_departure_date, same_route

_LOGGER = logging.getLogger(__name__)


class Flights:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}", atomic_writes=True)
        self.records = {}
        self.imports = {}
        self.purged_history = {}
        self.provider = Provider(hass)
        self.lock = asyncio.Lock()
        self.refresh_task = None
        self.stopping = False
        self.signal = f"{DOMAIN}_{entry.entry_id}"
        self.event_signal = f"{self.signal}_event"

    @property
    def time_zone(self):
        return ZoneInfo(self.hass.config.time_zone)

    @property
    def activity_lead_minutes(self):
        return self.entry.data.get("activity_lead_minutes", DEFAULT_ACTIVITY_LEAD_MINUTES)

    async def load(self):
        if data := await self.store.async_load():
            self.records = data["records"]
            self.imports = data.get("imports", {})
            self.provider.paused = {key: instant(value) for key, value in data.get("provider_pause", {}).items()}

    async def commit(self, records, imports=None):
        imports = self.imports if imports is None else imports
        await self.store.async_save({
            "records": records,
            "imports": imports,
            "provider_pause": {key: value.isoformat() for key, value in self.provider.paused.items()},
        })
        previous = self.records
        self.records = records
        self.imports = imports
        self.publish()
        for key, record in records.items():
            old = previous.get(key)
            if old is not None and old is not record and (event_type := lifecycle_event(old, record)):
                async_dispatcher_send(self.hass, self.event_signal, event_type, record)

    @callback
    def publish(self):
        async_dispatcher_send(self.hass, self.signal)

    async def add(self, fields):
        record = new_record(fields)
        async with self.lock:
            await self.commit({**self.records, record["id"]: record})
        return record["id"]

    async def update(self, saved_id, fields):
        async with self.lock:
            record = self.records[saved_id]
            updated = {**record, **fields}
            if any(record[key] != updated[key] for key in IDENTITY):
                updated.update(
                    snapshot={}, health={}, lookup=None, track_now=False, legacy_completed=False, phase_since=None,
                    landed_at=None, last_successful_update=None,
                    tracking_paused=False, resume_at_lead_time=False,
                    revision=record.get("revision", 0) + 1,
                    **dict.fromkeys(ACTIVITY_EVENT_FLAGS.values(), False),
                )
            await self.commit({**self.records, saved_id: updated})

    async def remove(self, saved_id):
        async with self.lock:
            await self.commit({key: val for key, val in self.records.items() if key != saved_id})

    async def check_activities(self, now, saved_id=None, *, source=None):
        async with self.lock:
            if self.stopping:
                return
            records = self.records.values() if saved_id is None else (self.records.get(saved_id),)
            updates = {}
            pending = []
            for record in records:
                if record and (events := activity_start_events(record, now, self.activity_lead_minutes, source)):
                    key = record["id"]
                    updates[key] = {**record, **{ACTIVITY_EVENT_FLAGS[event]: True for event in events}}
                    pending.extend((key, event) for event in events)
            if updates:
                await self.commit({**self.records, **updates})
                for key, event in pending:
                    async_dispatcher_send(self.hass, self.event_signal, event, updates[key])

    async def resume_due_tracking(self, now):
        async with self.lock:
            if self.stopping:
                return
            resumed = {}
            for key, record in self.records.items():
                if not record.get("resume_at_lead_time"):
                    continue
                departure = expected_departure(record)
                if departure and (departure - now).total_seconds() <= self.activity_lead_minutes * 60:
                    resumed[key] = {**record, "tracking_paused": False, "resume_at_lead_time": False}
            if resumed:
                await self.commit({**self.records, **resumed})

    async def purge_landed_history(self):
        if not self.hass.services.has_service("recorder", "purge_entities"):
            return
        cutoff = utc_now() - timedelta(hours=1)
        registry = er.async_get(self.hass)
        expired = {}
        for record in self.records.values():
            landed = landing_time(record)
            if not landed or landed > cutoff:
                continue
            for platform in ("sensor", "event"):
                if entity_id := registry.async_get_entity_id(platform, DOMAIN, record["id"]):
                    state = self.hass.states.get(entity_id)
                    expired[entity_id] = state.last_updated if state else None
        targets = [
            entity_id for entity_id, updated in expired.items()
            if entity_id not in self.purged_history or self.purged_history[entity_id] != updated
        ]
        if targets:
            try:
                await self.hass.services.async_call(
                    "recorder", "purge_entities", {"entity_id": targets, "keep_days": 0}, blocking=True,
                )
            except HomeAssistantError:
                _LOGGER.warning("Could not purge Flight Watch history", exc_info=True)
                return
        self.purged_history = expired

    async def track(self, saved_id):
        previous_refresh = None
        async with self.lock:
            if self.stopping or (record := self.records.get(saved_id)) is None:
                return "unavailable"
            current = phase(record)
            if current in TERMINAL:
                return "complete"
            if active(record, utc_now()):
                return "already_tracking"
            paused = record.get("tracking_paused")
            if current == "landed" and not paused:
                return "landed"
            revision = record.get("revision")
            if paused:
                await self.commit({
                    **self.records, saved_id: {**record, "tracking_paused": False, "resume_at_lead_time": False},
                })
                previous_refresh = self.refresh_task
        if previous_refresh and not previous_refresh.done():
            await asyncio.shield(previous_refresh)
        outcome = (await self.refresh(saved_id=saved_id)).get(saved_id, "unavailable")
        if outcome == "unavailable":
            return outcome
        async with self.lock:
            if self.stopping or (record := self.records.get(saved_id)) is None:
                return "unavailable"
            if record.get("revision") != revision:
                return "paused" if record.get("tracking_paused") else "unavailable"
            if not manual_tracking_available(record, utc_now()):
                return "awaiting_flight_data" if outcome in ("refreshed", "cooldown") else outcome
            if not record["track_now"]:
                await self.commit({**self.records, saved_id: {**record, "track_now": True}})
        await self.check_activities(utc_now(), saved_id, source="manual")
        return outcome

    async def stop_tracking(self, saved_id):
        async with self.lock:
            record = self.records[saved_id]
            if phase(record) not in TERMINAL and not record.get("tracking_paused"):
                departure = expected_departure(record)
                resume = bool(
                    departure and phase(record) not in MOVING
                    and (departure - utc_now()).total_seconds() > self.activity_lead_minutes * 60
                )
                updated = {
                    **record, "track_now": False, "tracking_paused": True,
                    "resume_at_lead_time": resume, "activity_ready_sent": False, "activity_manual_start_sent": False,
                    "revision": record.get("revision", 0) + 1,
                }
                if resume:
                    updated["activity_scheduled_start_sent"] = False
                await self.commit({**self.records, saved_id: updated})

    async def import_rows(self, rows):
        async with self.lock:
            records = self.records.copy()
            imports = self.imports.copy()
            added = 0
            for fields, legacy_id, complete in rows:
                if legacy_id in imports:
                    continue
                record = new_record(fields, legacy_id=legacy_id, legacy_completed=complete)
                records[record["id"]] = record
                imports[legacy_id] = record["id"]
                added += 1
            if added:
                await self.commit(records, imports)
            return added

    async def refresh(self, *, saved_id=None, automatic=False):
        task = self.refresh_task
        if task and not task.done():
            results = await asyncio.shield(task)
            if automatic or saved_id and saved_id in results or saved_id is None and len(results) == len(self.records):
                return results
            if self.refresh_task is not task:
                return await self.refresh(saved_id=saved_id, automatic=automatic)
        if self.stopping:
            return {saved_id: "unavailable"} if saved_id else {}
        self.refresh_task = self.entry.async_create_background_task(
            self.hass, self._refresh(saved_id, automatic), "Flight Watch refresh"
        )
        return await asyncio.shield(self.refresh_task)

    async def _refresh(self, saved_id, automatic):
        result = {}
        keys = [saved_id] if saved_id else tuple(self.records)
        for key in keys:
            if self.stopping:
                break
            record = self.records.get(key)
            if record is not None:
                result[key] = await self._refresh_one(key, record, automatic)
                await self.check_activities(utc_now(), key)
        self.publish()
        return result

    async def _refresh_one(self, key, record, automatic):
        now = utc_now()
        days = (instant(record["departure_date"]).date() - now.date()).days
        if phase(record) in TERMINAL:
            return "complete"
        if record.get("tracking_paused"):
            return "paused"
        if not self.entry.data.get("poll_provider"):
            return "provider_disabled"
        if not -7 <= days <= 7:
            return "outside_window"
        landed = landing_time(record)
        if landed and now - landed > timedelta(hours=2):
            return "landed"

        health = record["health"].copy()
        snapshot = record["snapshot"]
        lookup = record.get("lookup")
        last_update = record.get("last_successful_update")
        outcomes = []
        near = active(record, now) or phase(record) in MOVING

        async def get(endpoint, query, interval, extract):
            current = self.records.get(key)
            if current is None or current.get("revision") != record.get("revision"):
                return None
            prior = health.get(endpoint, {})
            attempted = instant(prior.get("attempted_at"))
            retry = instant(prior.get("retry_at"))
            if retry and retry > now or attempted and now - attempted < timedelta(seconds=interval):
                outcomes.append("cooldown")
                return None
            response = await self.provider.get(endpoint, query)
            body = extract(response.data) if response.data is not None else None
            error = response.error or ("Incomplete provider response" if body is None else None)
            health[endpoint] = {
                "last_success": response.fetched_at.isoformat() if not error else prior.get("last_success"),
                "attempted_at": (response.fetched_at or now).isoformat(),
                "error": error,
                "retry_at": response.retry_at.isoformat() if response.retry_at else None,
            }
            outcomes.append("cooldown" if response.cached else "provider_error" if error else "refreshed")
            return body

        schedule_interval = TTL["schedule"] if not automatic or near else (1800 if abs(days) <= 1 else 21600)
        schedule = await get(
            "schedule", record["flight_number"], schedule_interval, schedule_rows,
        )
        candidate = None
        candidate_time = None
        if schedule is not None:
            candidate, lookup = resolve(record, (parse_flight(row) for row in schedule))
            candidate_time = health["schedule"]["last_success"]
        if snapshot.get("provider_id"):
            lookup = "matched"

        # An airport board can fill missing estimates or a schedule missing from the number lookup.
        route = candidate or snapshot
        origin = record["origin"] or next(iter(sorted(codes(route.get("origin")))), None)
        destination = record["destination"]
        if lookup != "ambiguous" and (origin or destination) and (
            (schedule is not None and candidate is None) or not route or (
                schedule is not None and near
                and not route.get("actual_departure") and not route.get("estimated_departure")
            )
        ):
            direction, side = ("departures", "origin") if origin else ("arrivals", "destination")

            def board_rows(data):
                plugin = at(data, "result", "response", "airport", "pluginData")
                board = rows(at(plugin, "schedule", direction, "data"))
                if board is None:
                    return None
                return board, at(plugin, "details")

            board = await get("board", origin or destination, schedule_interval, board_rows)
            if board is not None:
                board, local = board
                board_flight, board_lookup = resolve(
                    record, (parse_flight(at(row, "flight"), local_airport(local, origin or destination), side) for row in board)
                )
                if candidate and board_flight:
                    if compatible(candidate, board_flight):
                        candidate = merge(candidate, board_flight)
                        candidate_time = max(candidate_time, health["board"]["last_success"])
                elif candidate is None and (
                    not snapshot.get("provider_id") or board_flight and compatible(snapshot, board_flight)
                ):
                    candidate = board_flight
                    lookup = board_lookup
                    candidate_time = health["board"]["last_success"]

        if candidate and (not snapshot or compatible(snapshot, candidate)):
            snapshot = merge(snapshot, candidate)
            last_update = max(filter(None, (last_update, candidate_time)))
        provider_id = snapshot.get("provider_id")
        if isinstance(provider_id, str) and re.fullmatch(r"[a-fA-F0-9]{1,16}", provider_id) and (
            near or snapshot.get("phase") in MOVING
        ):
            def confirmed_details(data):
                parsed = parse_flight(data)
                if not parsed or parsed[1]["provider_id"] != provider_id:
                    return None
                aliases, detail = parsed
                if record["flight_number"] not in aliases or not compatible(snapshot, detail):
                    return None
                if not same_departure_date(merge(snapshot, detail), record["departure_date"]):
                    return None
                return detail

            details = await get("details", provider_id, TTL["details"], confirmed_details)
            if details:
                snapshot = merge(snapshot, details)
                last_update = max(filter(None, (last_update, health["details"]["last_success"])))

        facts = {"snapshot": snapshot, "health": health, "lookup": lookup, "last_successful_update": last_update}
        if any(record.get(field) != value for field, value in facts.items()):
            async with self.lock:
                current = self.records.get(key)
                if current and current.get("revision") == record.get("revision"):
                    merged = {**current, **facts}
                    if phase(merged) != phase(current):
                        landed = landing_time(current)
                        merged["phase_since"] = now.isoformat()
                        if phase(merged) in ("landed", "at_gate"):
                            merged["landed_at"] = (landed or landing_time(merged)).isoformat()
                    if phase(merged) in TERMINAL:
                        merged["track_now"] = False
                    await self.commit({**self.records, key: merged})
        if self.records.get(key, {}).get("tracking_paused"):
            return "paused"
        if "refreshed" in outcomes:
            return "refreshed"
        return "provider_error" if "provider_error" in outcomes else "cooldown"


def rows(data):
    return data if isinstance(data, list) else None


def schedule_rows(data):
    response = at(data, "result", "response")
    # shortcut: reject a partial page, add bounded pagination if the flight list outgrows it.
    if at(response, "page", "more"):
        return None
    return rows(at(response, "data"))


def local_airport(raw, requested):
    local = airport(raw)
    if local and requested in codes(local):
        return local
    return None


def compatible(old, new):
    old_id, new_id = old.get("provider_id"), new.get("provider_id")
    if old_id and new_id:
        return old_id == new_id and same_route(old, new)
    return same_route(old, new) and old.get("scheduled_departure") == new.get("scheduled_departure")
