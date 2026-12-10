"""Emit occurrence events for meaningful changes."""
from homeassistant.components.event import EventEntity
from homeassistant.core import callback
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .model import phase


async def async_setup_entry(hass, entry, async_add_entities):
    flights = entry.runtime_data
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
