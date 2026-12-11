"""Fixture-driven acceptance checks on the target Home Assistant version."""
import asyncio
from datetime import UTC, datetime, timedelta
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase, TestCase
from unittest.mock import patch
from zoneinfo import ZoneInfo

from homeassistant import loader
from homeassistant.bootstrap import async_from_config_dict
from homeassistant.components.event import DATA_COMPONENT as EVENT_COMPONENT
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.config_entries import SOURCE_RECONFIGURE, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er, service, translation, trigger
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.script import Script

from custom_components.flight_tracker.model import DOMAIN, active, flight_period, map_flight, new_record, phase
from custom_components.flight_tracker.provider import Provider, merge, parse_flight, resolve, retry_delay

NOW = datetime(2026, 11, 1, 5, 45, tzinfo=UTC)
DASHBOARD = "sensor.flight_watch_dashboard"


def airport(iata, icao, zone, latitude, longitude):
    return {
        "code": {"iata": iata, "icao": icao},
        "timezone": {"name": zone, "offset": -18000},
        "position": {"latitude": latitude, "longitude": longitude},
    }


EWR = airport("EWR", "KEWR", "America/New_York", 40.69, -74.17)
PMO = airport("PMO", "LICJ", "Europe/Rome", 38.18, 13.09)
CLE = airport("CLE", "KCLE", "America/New_York", 41.41, -81.85)


def flight(departure=NOW + timedelta(minutes=30), *, origin=EWR, destination=PMO, provider_id=None, status="Scheduled"):
    return {
        "identification": {"id": provider_id, "number": {"default": "UA735", "alternative": "OO735"}},
        "airline": {"code": {"iata": "UA", "icao": "UAL"}},
        "airport": {"origin": origin, "destination": destination},
        "status": {"text": status},
        "time": {"scheduled": {"departure": departure.timestamp(), "arrival": (departure + timedelta(hours=7)).timestamp()}},
    }


def schedule(*flights):
    return {"result": {"response": {"data": list(flights)}}}


def departure_board(*flights):
    return {"result": {"response": {"airport": {"pluginData": {
        "details": EWR, "schedule": {"departures": {"data": [{"flight": row} for row in flights]}},
    }}}}}


class MatchingTests(TestCase):
    def test_departure_estimate_survives_partial_updates_until_withdrawn(self):
        row = flight(status="Delayed")
        estimate = NOW + timedelta(minutes=45)
        row["time"]["estimated"] = {"departure": estimate.timestamp()}
        delayed = parse_flight(row)[1]

        partial = flight(status="")
        partial["time"]["estimated"] = {"arrival": (NOW + timedelta(hours=8)).timestamp()}
        updated = merge(delayed, parse_flight(partial)[1])
        self.assertEqual(updated["estimated_departure"], estimate.isoformat())
        self.assertEqual(updated["delay_minutes"], 15)
        self.assertEqual(updated["phase"], "delayed")

        partial["time"]["estimated"]["departure"] = None
        cleared = merge(updated, parse_flight(partial)[1])
        self.assertIsNone(cleared["estimated_departure"])
        self.assertIsNone(cleared["delay_minutes"])
        self.assertEqual(cleared["phase"], "scheduled")

    def test_gate_departure_status_and_takeoff_precedence(self):
        row = flight(status="Left Gate")
        self.assertEqual(parse_flight(row)[1]["phase"], "left_gate")
        row["status"] = {"text": "Taxiing"}
        row["time"]["other"] = {"actualGateDeparture": NOW.timestamp()}
        self.assertEqual(parse_flight(row)[1]["phase"], "taxiing")
        row["time"]["real"] = {"departure": (NOW + timedelta(minutes=10)).timestamp()}
        self.assertEqual(parse_flight(row)[1]["phase"], "in_flight")

    def test_dst_midnight_repeat_and_same_day_legs(self):
        previous_date = flight(datetime(2026, 11, 1, 3, 59, tzinfo=UTC), provider_id="bad")
        second_leg = flight(origin=CLE, provider_id="def")
        chosen = flight()
        number_only = {"identification": {"number": {"default": "UA735"}}}
        parsed = [parse_flight(item) for item in (previous_date, chosen, second_leg, number_only)]
        record = new_record({"flight_number": "UA735", "departure_date": "2026-11-01"})
        self.assertEqual(resolve(record, parsed), (None, "ambiguous"))
        record["origin"] = "KEWR"
        record["flight_number"] = "OO735"
        record["departure_date"] = "2026-10-31"
        self.assertEqual(resolve(record, parsed)[0]["provider_id"], "bad")
        record["departure_date"] = "2026-11-01"
        found, status = resolve(record, parsed)
        self.assertEqual(status, "matched")
        self.assertIsNone(found["provider_id"])
        self.assertEqual(found["scheduled_departure"], "2026-11-01T06:15:00+00:00")
        record["snapshot"] = found
        self.assertTrue(active(record, NOW))
        self.assertIsNone(map_flight(record, NOW, ZoneInfo("America/Denver")))

    def test_retry_uses_both_header_formats(self):
        self.assertEqual(retry_delay("900", NOW, timedelta()), timedelta(minutes=15))
        self.assertEqual(
            retry_delay("Sun, 01 Nov 2026 06:15:00 GMT", NOW, timedelta()),
            timedelta(minutes=30),
        )

    def test_canceled_occurrence_leaves_active(self):
        record = new_record({"flight_number": "UA735", "departure_date": "2026-11-01"}, track_now=True)
        record["snapshot"], _ = resolve(record, [parse_flight(flight(status="Canceled"))])
        self.assertEqual(phase(record), "canceled")
        self.assertFalse(active(record, NOW))

    def test_saved_flight_periods(self):
        zone = ZoneInfo("America/Denver")
        record = new_record({"flight_number": "UA735", "departure_date": "2026-11-01"})
        self.assertEqual(flight_period(record, NOW, zone), "future")
        self.assertEqual(flight_period(record, NOW + timedelta(days=2), zone), "past")
        record["snapshot"], _ = resolve(record, [parse_flight(flight())])
        self.assertEqual(flight_period(record, NOW, zone), "current")
        record["snapshot"]["phase"] = "at_gate"
        self.assertEqual(flight_period(record, NOW, zone), "past")


class HomeAssistantTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name)
        (path / "custom_components").symlink_to(Path(__file__).resolve().parents[1] / "custom_components")
        self.hass = HomeAssistant(directory.name)
        loader.async_setup(self.hass)
        self.hass.config.skip_pip = True
        self.addAsyncCleanup(self.hass.async_stop, force=True)
        self.assertIsNotNone(await async_from_config_dict({
            "frontend": {},
            "http": {"server_host": "127.0.0.1", "server_port": 18767},
            "homeassistant": {"time_zone": "America/Denver"},
        }, self.hass))
        for module in ("model", "provider", "coordinator", "sensor", "services"):
            mock = patch(f"custom_components.flight_tracker.{module}.utc_now", side_effect=lambda: self.now)
            self.addCleanup(mock.stop)
            mock.start()
        self.now = NOW
        result = await self.hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
        self.assertEqual(result["type"], "form")
        result = await self.hass.config_entries.flow.async_configure(
            result["flow_id"], {"activity_url": "/flights/active"},
        )
        self.assertEqual(result["type"], "create_entry")
        self.entry = result["result"]
        self.assertEqual(self.entry.state, ConfigEntryState.LOADED)
        self.assertIs(self.entry.data["poll_provider"], True)
        self.awaiting = {}

    async def action(self, name, data=None, *, entity=None, reply=False):
        target = {"entity_id": entity} if entity else None
        result = await self.hass.services.async_call(
            DOMAIN, name, data, target=target, blocking=True, return_response=reply,
        )
        await self.hass.async_block_till_done()
        return result

    def instance(self, **kwargs):
        return {"config_entry_id": self.entry.entry_id, **kwargs}

    def fetch(self, endpoint, key):
        return self.awaiting[(endpoint, key)]

    async def test_card_is_registered_as_a_dashboard_module(self):
        resources = self.hass.data[LOVELACE_DATA].resources
        version = (await loader.async_get_integration(self.hass, DOMAIN)).version
        url = f"/flight_watch_static/flight-watch.js?v={version}"
        [item] = resources.async_items()
        self.assertEqual((item["url"], item["type"]), (url, "module"))

        await resources.async_update_item(item["id"], {"url": url.replace(str(version), "0.0.1")})
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        self.assertEqual(resources.async_items(), [item])

        await self.hass.config_entries.async_remove(self.entry.entry_id)
        self.assertEqual(resources.async_items(), [])

    async def test_landed_entity_history_expires_without_deleting_the_flight(self):
        purges = []

        @callback
        def capture_purge(call):
            purges.append(call.data)

        self.hass.services.async_register("recorder", "purge_entities", capture_purge)
        result = await self.action(
            "add_flight", self.instance(flight_number="UA735", departure_date="2026-11-01"), reply=True,
        )
        saved_id = result["flight_id"]
        coordinator = self.entry.runtime_data
        row = coordinator.records[saved_id]
        await coordinator.commit({saved_id: {
            **row, "snapshot": {"phase": "at_gate", "actual_arrival": NOW.isoformat()},
        }})
        await self.hass.async_block_till_done()
        self.now = NOW + timedelta(minutes=59)
        await coordinator.purge_landed_history()
        self.assertEqual(purges, [])
        self.now += timedelta(minutes=1)
        await coordinator.purge_landed_history()
        await coordinator.purge_landed_history()
        self.assertEqual(len(purges), 1)
        self.assertEqual(set(purges[0]["entity_id"]), {"sensor.flight_ua735", "event.flight_ua735_changes"})
        self.assertEqual(purges[0]["keep_days"], 0)
        self.assertEqual(self.hass.states.get(DASHBOARD).attributes["saved"][0]["period"], "past")
        await self.action("update_flight", {"title": "Gate arrival"}, entity="sensor.flight_ua735")
        await coordinator.purge_landed_history()
        self.assertEqual(purges[-1]["entity_id"], ["sensor.flight_ua735", "event.flight_ua735_changes"])
        self.assertEqual(len(purges), 2)
        await self.action("remove_flight", entity="sensor.flight_ua735")
        self.assertEqual(self.hass.states.get(DASHBOARD).attributes["saved"], [])

    async def test_lifecycle_actions_and_persistence(self):
        registry_services = self.hass.services.async_services_internal()[DOMAIN]
        with patch.object(type(self.hass.services), "async_services_internal", return_value={DOMAIN: registry_services}):
            descriptions = (await service.async_get_all_descriptions(self.hass))[DOMAIN]
        self.assertTrue(descriptions["add_flight"]["fields"]["config_entry_id"]["required"])
        self.assertFalse(descriptions["get_live_activity_payload"]["response"]["optional"])
        strings = await translation.async_get_translations(self.hass, "en", "services", {DOMAIN})
        self.assertEqual(strings[f"component.{DOMAIN}.services.add_flight.name"], "Add flight")
        result = await self.action("add_flight", self.instance(
            flight_number=" ua 735 ", departure_date="2026-11-01", tags=[" Family ", "family", "", "Work trip"],
        ), reply=True)
        saved_id = result["flight_id"]
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, saved_id)
        event_id = registry.async_get_entity_id("event", DOMAIN, saved_id)
        self.assertEqual(entity_id, "sensor.flight_ua735")
        self.assertEqual(self.hass.states.get(DASHBOARD).attributes["saved"][0]["entity_id"], entity_id)
        self.assertEqual(self.hass.states.get(DASHBOARD).attributes["saved"][0]["tags"], ["Family", "Work trip"])
        with self.assertRaises(ServiceValidationError):
            await self.action("update_flight", {"origin": "not an airport"}, entity=entity_id)
        with self.assertRaises(ServiceValidationError):
            await self.action("get_live_activity_payload", entity=[entity_id, DASHBOARD], reply=True)

        self.awaiting[("schedule", "UA735")] = schedule(flight()), None, None
        self.awaiting[("board", "EWR")] = departure_board(), None, None
        with patch.object(Provider, "fetch", side_effect=self.fetch) as fetch:
            first = await self.action("refresh_data", self.instance(), reply=True)
            self.assertEqual(first["flights"][saved_id], "refreshed")
            self.assertEqual(self.hass.states.get(entity_id).state, "scheduled")
            self.assertFalse(self.hass.states.get(DASHBOARD).attributes["flights"])
            result = await self.action("get_live_activity_payload", entity=entity_id, reply=True)
            self.assertTrue(result["message"].startswith("Waiting for takeoff"))
            self.assertIn("Scheduled departure", result["message"])
            self.assertEqual(result["data"]["url"], "/flights/active")
            self.assertTrue(result["data"]["chronometer"])
            self.assertEqual(result["data"]["critical_text"], "Waiting for takeoff")
            self.assertEqual(result["data"]["when"], int((NOW + timedelta(minutes=30)).timestamp()))
            self.assertFalse(result["data"]["when_relative"])
            tag = result["data"]["tag"]
            sequence = cv.SCRIPT_SCHEMA([{
                "action": f"{DOMAIN}.get_live_activity_payload",
                "target": {"entity_id": entity_id},
                "response_variable": "activity",
            }])
            run = await Script(self.hass, sequence, "Format flight activity", DOMAIN).async_run()
            self.assertEqual(run.variables["activity"]["data"]["tag"], tag)
            self.assertEqual(fetch.call_count, 1)
            result = await self.action("track_now", entity=entity_id, reply=True)
            self.assertEqual(result["status"], "already_tracking")
            self.assertEqual(fetch.call_count, 1)

            updates = "event.flight_watch_events"
            row = flight(status="Delayed")
            delayed_departure = int((NOW + timedelta(minutes=45)).timestamp())
            row["time"]["estimated"] = {"departure": delayed_departure}
            self.now += timedelta(minutes=6)
            self.awaiting["schedule", "UA735"] = schedule(row), None, None
            await self.action("refresh_data", self.instance(), reply=True)
            shared = self.hass.states.get(updates).attributes
            self.assertEqual(shared["event_type"], "delay_changed")
            self.assertEqual(shared["activity"]["data"]["critical_text"], "Delayed")
            self.assertTrue(shared["activity"]["data"]["chronometer"])
            self.assertEqual(shared["activity"]["data"]["when"], delayed_departure)

            self.now += timedelta(minutes=6)
            row = flight()
            self.awaiting["schedule", "UA735"] = schedule(row), None, None
            await self.action("refresh_data", self.instance(), reply=True)
            shared = self.hass.states.get(updates).attributes
            self.assertEqual(shared["event_type"], "scheduled")
            self.assertIsNone(shared["estimated_departure"])
            self.assertIsNone(shared["delay_minutes"])
            self.assertNotIn("min late", shared["activity"]["message"])
            self.assertEqual(shared["activity"]["data"]["when"], int((NOW + timedelta(minutes=30)).timestamp()))

            self.now += timedelta(minutes=6)
            row["time"]["other"] = {"actualGateDeparture": self.now.timestamp()}
            for provider_status, event, status in (("Scheduled", "left_gate", "Left gate"), ("Taxiing", "taxiing", "Taxiing")):
                row["status"]["text"] = provider_status
                self.awaiting["schedule", "UA735"] = schedule(row), None, None
                await self.action("refresh_data", self.instance(), reply=True)
                self.assertEqual(self.hass.states.get(entity_id).state, event)
                shared = self.hass.states.get(updates).attributes
                self.assertEqual(shared["event_type"], event)
                self.assertTrue(shared["activity_ready_sent"])
                self.assertTrue(shared["activity"]["message"].startswith(status))
                self.assertEqual(shared["activity"]["data"]["critical_text"], status)
                self.assertEqual(shared["activity"]["data"]["tag"], tag)
                self.assertNotIn("chronometer", shared["activity"]["data"])
                self.now += timedelta(minutes=6)

            row = flight(provider_id="abcd", status="In flight")
            row["time"]["real"] = {"departure": (self.now - timedelta(minutes=2)).timestamp()}
            row["time"]["estimated"] = {"arrival": (self.now + timedelta(hours=6)).timestamp()}
            self.awaiting[("schedule", "UA735")] = schedule(row), None, None
            wrong_leg = {**row, "airport": {"origin": CLE, "destination": PMO}}
            wrong_leg["trail"] = [{"lat": 1, "lng": 1, "ts": self.now.timestamp()}]
            self.awaiting[("details", "abcd")] = wrong_leg, None, None
            await self.action("refresh_data", self.instance(), reply=True)
            self.assertFalse(self.hass.states.get(DASHBOARD).attributes["flights"])
            self.assertEqual(self.hass.states.get(entity_id).state, "in_flight")
            self.assertEqual(self.hass.states.get(event_id).attributes["event_type"], "takeoff")
            shared = self.hass.states.get("event.flight_watch_events").attributes
            self.assertEqual(shared["event_type"], "takeoff")
            self.assertTrue(shared["activity_ready_sent"])
            self.assertNotIn("chronometer", shared["activity"]["data"])
            self.assertEqual(shared["activity"]["data"]["critical_text"], "In flight")
            self.assertGreater(shared["activity"]["data"]["progress_max"], 0)

            self.now += timedelta(minutes=6)
            arrival = self.now + timedelta(hours=7)
            detail = {
                **row,
                "airport": {"origin": {"code": EWR["code"]}, "destination": PMO},
                "time": {**row["time"], "estimated": {"arrival": arrival.timestamp()}},
                "trail": [{"lat": 42.1, "lng": -73.8, "ts": self.now.timestamp(), "hd": 70}],
            }
            self.awaiting[("details", "abcd")] = detail, None, None
            await self.action("refresh_data", self.instance(), reply=True)
            self.assertEqual(self.hass.states.get(DASHBOARD).attributes["flights"][0]["id"], "abcd")
            self.assertEqual(self.hass.states.get(entity_id).state, "in_flight")
            self.assertEqual(self.hass.states.get(event_id).attributes["event_type"], "eta_changed")
            shared = self.hass.states.get(updates).attributes
            self.assertEqual(shared["event_type"], "eta_changed")
            self.assertEqual(shared["estimated_arrival"], arrival.isoformat())
            self.assertEqual(shared["activity"]["data"]["tag"], tag)
            self.assertEqual(shared["activity"]["data"]["progress_max"], int(timedelta(hours=7, minutes=8).total_seconds()))
            before = self.hass.states.get(event_id).state
            last_good = self.hass.states.get(entity_id).attributes["last_successful_update"]
            self.now += timedelta(minutes=16)
            self.awaiting[("schedule", "UA735")] = None, "HTTP 429", "1800"
            self.awaiting[("details", "abcd")] = None, "Provider request failed", None
            await self.action("refresh_data", self.instance(), reply=True)
            self.assertEqual(self.hass.states.get(entity_id).state, "in_flight")
            self.assertEqual(self.hass.states.get(event_id).state, before)
            self.assertEqual(self.hass.states.get(entity_id).attributes["position_availability"], "stale")
            self.assertEqual(self.hass.states.get(entity_id).attributes["last_successful_update"], last_good)
            self.assertEqual(self.hass.states.get(entity_id).attributes["source_health"]["schedule"]["error"], "HTTP 429")
            self.assertFalse(self.hass.states.get(DASHBOARD).attributes["flights"])
            calls = fetch.call_count
            await self.action("refresh_data", self.instance(), reply=True)
            self.assertEqual(fetch.call_count, calls)

            self.now += timedelta(minutes=31)
            self.awaiting[("schedule", "UA735")] = schedule(row), None, None
            row["time"]["real"]["arrival"] = self.now.timestamp()
            row["status"]["text"] = "Landed"
            self.awaiting[("details", "abcd")] = row, None, None
            await self.action("refresh_data", self.instance(), reply=True)
            self.assertEqual(self.hass.states.get(entity_id).state, "landed")
            self.assertEqual(self.hass.states.get(event_id).attributes["event_type"], "landing")
            self.assertEqual(self.hass.states.get("event.flight_watch_events").attributes["event_type"], "landing")
            self.now += timedelta(minutes=6)
            row["time"]["other"] = {"actualGateArrival": self.now.timestamp()}
            self.awaiting[("details", "abcd")] = row, None, None
            await self.action("refresh_data", self.instance(), reply=True)
            self.assertEqual(self.hass.states.get(entity_id).state, "at_gate")
            self.assertEqual(self.hass.states.get("event.flight_watch_events").attributes["event_type"], "at_gate")
            self.assertFalse(self.hass.states.get(DASHBOARD).attributes["active"])

        renamed = "sensor.palermo"
        registry.async_update_entity(entity_id, new_entity_id=renamed)
        await self.hass.async_block_till_done()
        await self.action("update_flight", {"title": "Palermo", "tags": ["Personal"]}, entity=renamed)
        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get(DASHBOARD).attributes["saved"][0]["entity_id"], renamed)
        self.assertEqual(self.hass.states.get(renamed).attributes["tags"], ["Personal"])
        result = await self.action("get_live_activity_payload", entity=renamed, reply=True)
        self.assertEqual(result["data"]["tag"], tag)
        self.assertEqual(result["title"], "Palermo")
        self.assertEqual(result["data"]["progress"], 100)
        await self.action("update_flight", {"tags": []}, entity=renamed)
        self.assertFalse(self.hass.states.get(renamed).attributes["tags"])
        self.assertEqual(self.hass.states.get(renamed).state, "at_gate")
        await self.action("update_flight", {"departure_date": "2026-11-02"}, entity=renamed)
        self.assertEqual(self.hass.states.get(renamed).state, "unknown")
        self.assertIsNone(self.hass.states.get(renamed).attributes["provider_id"])
        await self.action("remove_flight", entity=renamed)
        self.assertIsNone(self.hass.states.get(renamed))
        self.assertIsNone(self.hass.states.get(event_id))
        self.assertFalse(self.hass.states.get(DASHBOARD).attributes["saved"])

    async def test_board_fallback_and_coalescing(self):
        await self.action("add_flight", self.instance(flight_number="UA735", departure_date="2026-11-01", origin="EWR"))
        row = flight(origin=None, status="Delayed")
        row["time"]["estimated"] = {"departure": (NOW + timedelta(minutes=55)).timestamp()}
        self.awaiting[("schedule", "UA735")] = schedule(), None, None
        self.awaiting[("board", "EWR")] = departure_board(row), None, None
        coordinator = self.entry.runtime_data
        with patch.object(Provider, "fetch", side_effect=self.fetch) as fetch:
            await asyncio.gather(coordinator.refresh(automatic=True), coordinator.refresh())
        self.assertEqual(fetch.call_count, 2)
        record = next(iter(coordinator.records.values()))
        self.assertEqual(phase(record), "delayed")
        self.assertEqual(record["snapshot"]["origin"]["iata"], "EWR")
        self.assertEqual(record["snapshot"]["delay_minutes"], 25)
        await self.hass.async_block_till_done()
        self.assertTrue(self.hass.states.get("event.flight_watch_events").attributes["activity_ready_sent"])
        updated = {**record, "snapshot": {**record["snapshot"], "delay_minutes": 35}}
        await coordinator.commit({record["id"]: updated})
        await self.hass.async_block_till_done()
        self.assertEqual(self.hass.states.get("event.flight_watch_events").attributes["event_type"], "delay_changed")

    async def test_shared_start_event_uses_configured_lead_and_starts_flights_added_in_progress(self):
        self.assertEqual(self.entry.data["activity_lead_minutes"], 60)
        flow = await self.hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": self.entry.entry_id},
        )
        result = await self.hass.config_entries.flow.async_configure(
            flow["flow_id"], {"activity_lead_minutes": 30, "activity_url": "/flights/active"},
        )
        self.assertEqual(result["type"], "abort")
        self.assertEqual(self.entry.data["activity_lead_minutes"], 30)
        await self.hass.async_block_till_done()
        entity_id = "event.flight_watch_events"
        self.assertIsNotNone(self.hass.data[EVENT_COMPONENT].get_entity(entity_id))
        notifications = []

        @callback
        def notify(call):
            notifications.append(call.data)

        self.hass.services.async_register("notify", "mobile_app_test_phone", notify)
        sequence = cv.SCRIPT_SCHEMA([{
            "variables": {"activity": "{{ trigger.to_state.attributes.activity }}"},
        }, {
            "action": "notify.mobile_app_test_phone",
            "data": {"title": "{{ activity.title }}", "message": "{{ activity.message }}", "data": "{{ activity.data }}"},
        }])
        script = Script(self.hass, sequence, "Start flight activity", DOMAIN, script_mode="parallel")
        trigger_config = await trigger.async_validate_trigger_config(self.hass, cv.TRIGGER_SCHEMA([{
            "trigger": "event.received", "target": {"entity_id": entity_id},
            "options": {"event_type": ["live_activity_ready"]},
        }]))
        unsubscribe = await trigger.async_initialize_triggers(
            self.hass, trigger_config, script.async_run, "automation", "Flight departure", logging.getLogger(__name__).log,
        )
        self.assertIsNotNone(unsubscribe)
        self.addCleanup(unsubscribe)

        flights = self.entry.runtime_data
        departure = NOW + timedelta(minutes=75)
        records = {}
        for number, snapshot in (
            ("UA735", {"estimated_departure": departure.isoformat(), "scheduled_departure": (NOW + timedelta(minutes=65)).isoformat()}),
            ("UA736", {"scheduled_departure": departure.isoformat()}),
        ):
            saved_id = await flights.add({"flight_number": number, "departure_date": "2026-11-01", "origin": "EWR"})
            records[saved_id] = {**flights.records[saved_id], "snapshot": {"phase": "scheduled", **snapshot}}
        await flights.commit({**flights.records, **records})
        await self.hass.async_block_till_done()

        self.now += timedelta(minutes=44)
        await flights.check_activities(self.now)
        await self.hass.async_block_till_done()
        self.assertEqual(notifications, [])
        self.now += timedelta(minutes=1)
        await asyncio.gather(flights.check_activities(self.now), flights.check_activities(self.now))
        await self.hass.async_block_till_done()
        self.assertCountEqual([notice["title"] for notice in notifications], ["UA735", "UA736"])
        self.assertCountEqual([notice["data"]["tag"] for notice in notifications], [f"flight-watch-{key}" for key in records])
        self.assertTrue(all(notice["data"]["live_update"] for notice in notifications))
        self.assertTrue(all(notice["data"]["chronometer"] for notice in notifications))
        self.assertEqual({notice["data"]["when"] for notice in notifications}, {int(departure.timestamp())})
        payload = self.hass.states.get(entity_id).attributes
        self.assertEqual(payload["departure_time"], departure.isoformat())
        self.assertEqual(payload["origin"], "EWR")
        self.assertEqual(payload["flight_entity_id"], "sensor.flight_ua736")

        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        await self.hass.async_block_till_done()
        flights = self.entry.runtime_data
        await flights.check_activities(self.now + timedelta(minutes=1))
        await self.hass.async_block_till_done()
        self.assertEqual(len(notifications), 2)

        late = await self.action("add_flight", self.instance(
            flight_number="UA737", departure_date="2026-11-01", tags=["Family"],
        ), reply=True)
        row = flight(departure=NOW, status="In flight")
        row["identification"]["number"]["default"] = "UA737"
        row["time"]["real"] = {"departure": NOW.timestamp()}
        self.awaiting["schedule", "UA737"] = schedule(row), None, None
        with patch.object(Provider, "fetch", side_effect=self.fetch):
            await flights.refresh(saved_id=late["flight_id"])
        await self.hass.async_block_till_done()
        self.assertEqual(notifications[-1]["title"], "UA737")
        self.assertNotIn("chronometer", notifications[-1]["data"])
        self.assertEqual(len(notifications), 3)
        payload = self.hass.states.get(entity_id).attributes
        self.assertEqual(payload["phase"], "in_flight")
        self.assertCountEqual(payload["tags"], ["Family"])

    async def test_track_now_starts_early_and_stopping_rearms_the_lead_time(self):
        event_id = "event.flight_watch_events"
        settings = {key: value for key, value in self.entry.data.items() if key != "activity_lead_minutes"}
        self.hass.config_entries.async_update_entry(self.entry, data=settings)
        data = await self.action("add_flight", self.instance(flight_number="UA735", departure_date="2026-11-01"), reply=True)
        saved_id = data["flight_id"]
        entity_id = "sensor.flight_ua735"
        departure = NOW + timedelta(hours=4)
        row = flight(departure=departure)
        row["time"]["estimated"] = {"departure": departure.timestamp()}
        self.awaiting["schedule", "UA735"] = schedule(row), None, None
        with (
            patch.object(Provider, "fetch", side_effect=self.fetch) as fetch,
            patch("custom_components.flight_tracker.utc_now", side_effect=lambda: self.now),
        ):
            self.assertEqual((await self.action("track_now", entity=entity_id, reply=True))["status"], "refreshed")
            first = self.hass.states.get(event_id)
            self.assertEqual(first.attributes["event_type"], "live_activity_ready")
            self.assertEqual((await self.action("track_now", entity=entity_id, reply=True))["status"], "already_tracking")
            self.assertEqual(fetch.call_count, 1)
            await self.action("stop_tracking", entity=entity_id)
            self.assertTrue(self.hass.states.get(entity_id).attributes["resume_at_lead_time"])
            with patch(
                "custom_components.flight_tracker.async_track_time_interval", wraps=async_track_time_interval,
            ) as interval:
                self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
            _, tick, period = interval.call_args.args
            self.assertEqual(period, timedelta(minutes=1))
            await self.hass.async_block_till_done()
            self.now = departure - timedelta(minutes=61)
            await tick(self.now)
            self.assertTrue(self.entry.runtime_data.records[saved_id]["tracking_paused"])
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(self.hass.states.get(event_id).state, first.state)
            self.now += timedelta(minutes=1)
            await tick(self.now)
            await self.hass.async_block_till_done()
            resumed = self.hass.states.get(event_id)
            self.assertNotEqual(resumed.state, first.state)
            self.assertEqual(resumed.attributes["event_type"], "live_activity_scheduled_start")
            self.assertTrue(resumed.attributes["activity_ready_sent"])
            self.assertFalse(resumed.attributes["activity_manual_start_sent"])
            self.assertEqual(resumed.attributes["activity"]["data"]["tag"], first.attributes["activity"]["data"]["tag"])
            await self.action("stop_tracking", entity=entity_id)
            self.now += timedelta(minutes=1)
            await tick(self.now)
            self.assertTrue(self.entry.runtime_data.records[saved_id]["tracking_paused"])
            self.assertEqual(self.hass.states.get(event_id).state, resumed.state)

    async def test_manual_and_scheduled_activity_events_are_independent(self):
        events = []
        modes = ("live_activity_manual_start", "live_activity_scheduled_start", "live_activity_ready")

        @callback
        def capture(event):
            state = event.data["new_state"]
            if state and state.attributes.get("event_type") in modes:
                events.append(state.attributes)

        self.addCleanup(async_track_state_change_event(self.hass, "event.flight_watch_events", capture))
        departure = NOW + timedelta(hours=4)
        for number in ("UA735", "UA736"):
            await self.action("add_flight", self.instance(flight_number=number, departure_date="2026-11-01"))
            row = flight(departure=departure)
            row["identification"]["number"]["default"] = number
            row["time"]["estimated"] = {"departure": departure.timestamp()}
            self.awaiting["schedule", number] = schedule(row), None, None

        with patch.object(Provider, "fetch", side_effect=self.fetch):
            await self.action("track_now", entity="sensor.flight_ua735", reply=True)
            await self.action("refresh_data", self.instance(), reply=True)
        self.assertEqual([(event["flight_number"], event["event_type"]) for event in events], [
            ("UA735", "live_activity_manual_start"), ("UA735", "live_activity_ready"),
        ])
        manual_tag = events[0]["activity"]["data"]["tag"]

        self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
        await self.hass.async_block_till_done()
        events.clear()
        self.now = departure - timedelta(hours=1)
        flights = self.entry.runtime_data
        await asyncio.gather(
            flights.check_activities(self.now, source="scheduled"),
            flights.check_activities(self.now, source="scheduled"),
        )
        await self.hass.async_block_till_done()
        self.assertEqual([(event["flight_number"], event["event_type"]) for event in events], [
            ("UA735", "live_activity_scheduled_start"),
            ("UA736", "live_activity_scheduled_start"), ("UA736", "live_activity_ready"),
        ])
        self.assertEqual(events[0]["activity"]["data"]["tag"], manual_tag)
        self.assertTrue(events[0]["activity_manual_start_sent"])
        self.assertFalse(events[1]["activity_manual_start_sent"])
        self.assertTrue(all(event["activity_scheduled_start_sent"] for event in events))

    async def test_track_now_resumes_live_activity_after_leaving_gate(self):
        added = await self.action("add_flight", self.instance(flight_number="UA735", departure_date="2026-11-01"), reply=True)
        entity_id = "sensor.flight_ua735"
        event_id = "event.flight_watch_events"
        self.awaiting[("board", "EWR")] = departure_board(), None, None
        with patch.object(Provider, "fetch", side_effect=self.fetch):
            for state, status in (("left_gate", "Left Gate"), ("taxiing", "Taxiing")):
                with self.subTest(state=state):
                    self.now += timedelta(minutes=6)
                    self.awaiting["schedule", "UA735"] = schedule(flight(status=status)), None, None
                    await self.action("refresh_data", self.instance(), reply=True)
                    self.assertEqual(self.hass.states.get(entity_id).state, state)
                    await self.action("stop_tracking", entity=entity_id)
                    before = self.hass.states.get(event_id)
                    self.assertTrue(self.hass.states.get(entity_id).attributes["tracking_paused"])

                    self.now += timedelta(minutes=6)
                    self.assertEqual((await self.action("track_now", entity=entity_id, reply=True))["status"], "refreshed")
                    self.assertFalse(self.hass.states.get(entity_id).attributes["tracking_paused"])
                    ready = self.hass.states.get(event_id)
                    self.assertNotEqual(ready.state, before.state)
                    self.assertEqual(ready.attributes["event_type"], "live_activity_ready")
                    self.assertEqual(ready.attributes["phase"], state)
                    self.assertTrue(ready.attributes["activity_manual_start_sent"])
                    self.assertFalse(ready.attributes["activity_scheduled_start_sent"])
                    self.assertEqual(ready.attributes["activity"]["data"]["tag"], f"flight-watch-{added['flight_id']}")
                    self.assertNotIn("chronometer", ready.attributes["activity"]["data"])

    async def test_track_now_leaves_distant_flight_inactive(self):
        await self.action("add_flight", self.instance(flight_number="UA735", departure_date="2026-11-07"))
        self.awaiting["schedule", "UA735"] = schedule(flight(departure=NOW + timedelta(days=6))), None, None
        with patch.object(Provider, "fetch", side_effect=self.fetch):
            result = await self.action("track_now", entity="sensor.flight_ua735", reply=True)
            self.assertEqual(result["status"], "awaiting_flight_data")
            self.assertFalse(self.hass.states.get(DASHBOARD).attributes["active"])
            self.assertEqual(self.hass.states.get("event.flight_watch_events").attributes["event_type"], "scheduled")
            self.now += timedelta(minutes=6)
            self.awaiting["schedule", "UA735"] = schedule(flight(departure=NOW + timedelta(days=6), status="Canceled")), None, None
            await self.action("refresh_data", self.instance(), reply=True)
        shared = self.hass.states.get("event.flight_watch_events").attributes
        self.assertEqual(shared["event_type"], "canceled")
        self.assertFalse(shared["activity_ready_sent"])
        self.assertNotIn("chronometer", shared["activity"]["data"])

    async def test_stop_tracking_hides_live_position_and_skips_refresh_until_resumed(self):
        saved_id = (await self.action(
            "add_flight", self.instance(flight_number="UA735", departure_date="2026-11-01"), reply=True,
        ))["flight_id"]
        entity_id = "sensor.flight_ua735"
        row = flight(provider_id="abcd", status="In flight")
        row["time"]["real"] = {"departure": NOW.timestamp()}
        row["trail"] = [{"lat": 42.1, "lng": -73.8, "ts": NOW.timestamp(), "hd": 70}]
        self.awaiting["schedule", "UA735"] = schedule(row), None, None
        self.awaiting["details", "abcd"] = row, None, None

        with patch.object(Provider, "fetch", side_effect=self.fetch) as fetch:
            await self.action("refresh_data", self.instance(), reply=True)
            self.assertEqual(self.hass.states.get(DASHBOARD).attributes["flights"][0]["id"], "abcd")
            await self.action("stop_tracking", entity=entity_id)
            self.assertTrue(await self.hass.config_entries.async_reload(self.entry.entry_id))
            await self.hass.async_block_till_done()
            dashboard = self.hass.states.get(DASHBOARD).attributes
            self.assertFalse(dashboard["active"])
            self.assertFalse(dashboard["flights"])
            self.assertTrue(dashboard["saved"][0]["tracking_paused"])
            self.assertEqual(self.hass.states.get(entity_id).state, "in_flight")

            self.now += timedelta(minutes=6)
            calls = fetch.call_count
            self.assertEqual(await self.entry.runtime_data.refresh(automatic=True), {saved_id: "paused"})
            self.assertEqual((await self.action("refresh_data", self.instance(), reply=True))["flights"], {saved_id: "paused"})
            self.assertEqual(fetch.call_count, calls)

            self.assertEqual((await self.action("track_now", entity=entity_id, reply=True))["status"], "refreshed")
            dashboard = self.hass.states.get(DASHBOARD).attributes
            self.assertFalse(dashboard["active"][0]["tracking_paused"])
            self.assertEqual(dashboard["flights"][0]["id"], "abcd")
            self.assertGreater(fetch.call_count, calls)

    async def test_disabled_polling_keeps_saved_rows(self):
        self.hass.config_entries.async_update_entry(self.entry, data={**self.entry.data, "poll_provider": False})
        result = await self.action(
            "add_flight", self.instance(flight_number="UA735", departure_date="2026-11-01"), reply=True,
        )
        with patch.object(Provider, "fetch") as fetch:
            refreshed = await self.action("refresh_data", self.instance(), reply=True)
            self.assertEqual(refreshed["flights"][result["flight_id"]], "provider_disabled")
            fetch.assert_not_called()
        self.assertEqual(self.hass.states.get(DASHBOARD).state, "1")

    async def test_import_real_local_todo_is_read_only_and_idempotent(self):
        result = await self.hass.config_entries.flow.async_init("local_todo", context={"source": SOURCE_USER})
        result = await self.hass.config_entries.flow.async_configure(result["flow_id"], {"todo_list_name": "Flights"})
        self.assertEqual(result["type"], "create_entry")
        await self.hass.async_block_till_done()
        todo = "todo.flights"
        await self.hass.services.async_call(
            "todo", "add_item", {
                "item": "Flight to Palermo",
                "description": '{"flight_number":"UA735","departure_date":"2026-11-01","origin":"EWR","provider_id":"bad"}',
            }, target={"entity_id": todo}, blocking=True,
        )
        await self.hass.services.async_call(
            "todo", "update_item", {"item": "Flight to Palermo", "status": "completed"},
            target={"entity_id": todo}, blocking=True,
        )
        request = self.instance(source=todo)
        first = await self.action("import_todo", request, reply=True)
        second = await self.action("import_todo", request, reply=True)
        self.assertEqual(first["imported"], 1)
        self.assertEqual(second["duplicates"], 1)
        row = self.hass.states.get(DASHBOARD).attributes["saved"][0]
        self.assertEqual(row["phase"], "completed")
        self.assertEqual(row["title"], "Flight to Palermo")
        self.assertIsNone(row["provider_id"])
        legacy = await self.hass.services.async_call(
            "todo", "get_items", {}, target={"entity_id": todo}, blocking=True, return_response=True,
        )
        self.assertEqual(len(legacy[todo]["items"]), 1)
        self.assertEqual(legacy[todo]["items"][0]["status"], "completed")
