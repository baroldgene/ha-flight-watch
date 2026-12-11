"""Expose shared and per-flight events."""
from homeassistant.components.event import EventEntity
from homeassistant.const import MATCH_ALL
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .model import ACTIVITY_EVENT_FLAGS, DOMAIN, LIFECYCLE_EVENTS, expected_departure, live_activity, phase, utc_now


async def async_setup_entry(hass, entry, async_add_entities):
    flights = entry.runtime_data
    async_add_entities([FlightWatchEvents(flights)])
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


class FlightWatchEvents(EventEntity):
    _attr_should_poll = False
    _attr_has_entity_name = True
    _attr_name = "Events"
    _attr_icon = "mdi:airplane-takeoff"
    _attr_event_types = [*ACTIVITY_EVENT_FLAGS, *LIFECYCLE_EVENTS]
    _unrecorded_attributes = frozenset({MATCH_ALL})

    def __init__(self, flights):
        self.flights = flights
        self._attr_unique_id = f"{flights.entry.entry_id}_events"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, flights.entry.entry_id)}, name="Flight Watch",
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(self.hass, self.flights.event_signal, self._emit))

    @callback
    def _emit(self, event_type, record):
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id("sensor", DOMAIN, record["id"])
        snapshot = record["snapshot"]
        airports = {}
        for side in ("origin", "destination"):
            airport = snapshot.get(side) or {}
            airports[side] = airport.get("iata") or airport.get("icao") or record[side]
        activity = live_activity(record, utc_now(), self.flights.time_zone, self.flights.entry.data.get("activity_url"))
        departure = expected_departure(record)
        self._trigger_event(event_type, {
            "flight_id": record["id"], "flight_entity_id": entity_id,
            "flight_number": record["flight_number"], "title": activity["title"],
            "phase": phase(record), "tags": record["tags"], "delay_minutes": snapshot.get("delay_minutes"),
            "departure_date": record["departure_date"],
            "departure_time": snapshot.get("actual_departure") or (departure.isoformat() if departure else None),
            "scheduled_departure": snapshot.get("scheduled_departure"),
            "estimated_departure": snapshot.get("estimated_departure"),
            "estimated_arrival": snapshot.get("estimated_arrival"),
            **{field: record.get(field, False) for field in ACTIVITY_EVENT_FLAGS.values()},
            **airports, "activity": activity,
        })
        self.async_write_ha_state()


class FlightEvent(EventEntity):
    _attr_should_poll = False
    _attr_icon = "mdi:airplane"
    _attr_event_types = list(LIFECYCLE_EVENTS)

    def __init__(self, flights, saved_id):
        self.flights = flights
        self.saved_id = saved_id
        self._attr_unique_id = saved_id
        self._object_id = f"flight_{flights.records[saved_id]['flight_number'].lower()}_changes"

    @property
    def suggested_object_id(self):
        return self._object_id

    @property
    def name(self):
        record = self.flights.records.get(self.saved_id)
        return f"{record['title'] or record['flight_number']} changes" if record else "Flight changes"

    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(self.hass, self.flights.event_signal, self._emit))
        self.async_on_remove(async_dispatcher_connect(self.hass, self.flights.signal, self.async_write_ha_state))

    @callback
    def _emit(self, event_type, record):
        if record["id"] != self.saved_id or event_type not in self.event_types:
            return
        self._trigger_event(event_type, {
            "flight_id": self.saved_id, "phase": phase(record), "delay_minutes": record["snapshot"].get("delay_minutes"),
        })
        self.async_write_ha_state()
