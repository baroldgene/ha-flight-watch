"""Emit occurrence events for meaningful changes."""
from datetime import timedelta

from homeassistant.components.event import EventEntity
from homeassistant.const import MATCH_ALL
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.event import async_track_time_interval

from .model import DOMAIN, live_activity, phase


async def async_setup_entry(hass, entry, async_add_entities):
    flights = entry.runtime_data
    async_add_entities([FlightDepartures(flights)])
    known = set()

    @callback
    def sync():
        added = flights.records.keys() - known
        if added:
            async_add_entities([FlightEvent(flights, key) for key in sorted(added)])
        known.clear()
        known.update(flights.records)

    sync()
    entry.async_on_unload(async_dispatcher_connect(hass, flights.signal, sync))


class FlightDepartures(EventEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Departures"
    _attr_icon = "mdi:airplane-takeoff"
    _attr_event_types = ["departure_soon"]
    _unrecorded_attributes = frozenset({MATCH_ALL})

    def __init__(self, flights):
        self.flights = flights
        self._attr_unique_id = f"{flights.entry.entry_id}_departures"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, flights.entry.entry_id)}, name="Flight Watch",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self):
        self.async_on_remove(async_track_time_interval(
            self.hass, self._check_departures, timedelta(minutes=1), cancel_on_shutdown=True,
        ))

    async def _check_departures(self, now):
        due = await self.flights.take_due_departures(now)
        registry = er.async_get(self.hass)
        for record, departure in due:
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, record["id"])
            snapshot = record["snapshot"]
            airports = {}
            for side in ("origin", "destination"):
                airport = snapshot.get(side) or {}
                airports[side] = airport.get("iata") or airport.get("icao") or record[side]
            activity = live_activity(record, now, self.flights.time_zone, self.flights.entry.data.get("activity_url"))
            self._trigger_event("departure_soon", {
                "flight_id": record["id"], "flight_entity_id": entity_id,
                "flight_number": record["flight_number"], "title": activity["title"],
                "departure_date": record["departure_date"], "departure_time": departure.isoformat(),
                "scheduled_departure": snapshot.get("scheduled_departure"),
                "estimated_departure": snapshot.get("estimated_departure"),
                **airports, "activity": activity,
            })
            self.async_write_ha_state()


class FlightEvent(EventEntity):
    _attr_should_poll = False
    _attr_icon = "mdi:airplane"
    _attr_event_types = [
        "scheduled", "delay_changed", "taxiing", "takeoff", "landing", "at_gate", "canceled",
    ]

    def __init__(self, flights, saved_id):
        self.flights = flights
        self.saved_id = saved_id
        self._attr_unique_id = saved_id
        self._object_id = f"flight_{flights.records[saved_id]['flight_number'].lower()}_changes"
        self.previous = self._facts(flights.records[saved_id])

    @property
    def suggested_object_id(self):
        return self._object_id

    @property
    def name(self):
        record = self.flights.records.get(self.saved_id)
        return f"{record['title'] or record['flight_number']} changes" if record else "Flight changes"

    @staticmethod
    def _facts(record):
        return phase(record), record["snapshot"].get("delay_minutes"), record.get("revision")

    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(self.hass, self.flights.signal, self._changed))
        self._changed()

    @callback
    def _changed(self):
        if not (record := self.flights.records.get(self.saved_id)):
            return
        old_phase, old_delay, old_revision = self.previous
        new_phase, new_delay, revision = self.previous = self._facts(record)
        event_type = None
        if old_revision == revision:
            if old_phase != new_phase:
                event_type = {
                    "delayed": "delay_changed", "in_flight": "takeoff", "landed": "landing",
                    "scheduled": "scheduled", "taxiing": "taxiing", "at_gate": "at_gate",
                    "canceled": "canceled",
                }.get(new_phase)
            elif old_delay != new_delay and new_phase == "delayed":
                event_type = "delay_changed"
        if event_type:
            self._trigger_event(event_type, {
                "flight_id": self.saved_id, "phase": new_phase, "delay_minutes": new_delay,
            })
        self.async_write_ha_state()
