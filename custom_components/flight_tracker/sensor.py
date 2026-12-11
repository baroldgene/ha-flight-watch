"""Expose saved flights and the dashboard sensor."""
from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from .model import DOMAIN, display_row, flight_period, map_flight, phase, utc_now


async def async_setup_entry(hass, entry, async_add_entities):
    flights = entry.runtime_data
    dashboard = DashboardSensor(flights)
    async_add_entities([dashboard])
    known = set()

    @callback
    def sync():
        added = flights.records.keys() - known
        if added:
            async_add_entities([FlightSensor(flights, key) for key in sorted(added)])
        known.clear()
        known.update(flights.records)

    sync()
    entry.async_on_unload(async_dispatcher_connect(hass, flights.signal, sync))


class FlightSensor(SensorEntity):
    _attr_should_poll = False
    _attr_icon = "mdi:airplane"
    _unrecorded_attributes = frozenset({"last_successful_update", "source_health", "position_observed_at"})

    def __init__(self, flights, saved_id):
        self.flights = flights
        self.saved_id = saved_id
        self._attr_unique_id = saved_id
        self._object_id = f"flight_{flights.records[saved_id]['flight_number'].lower()}"

    @property
    def suggested_object_id(self):
        return self._object_id

    @property
    def name(self):
        record = self.flights.records.get(self.saved_id)
        return (record["title"] or record["flight_number"]) if record else "Saved flight"

    @property
    def native_value(self):
        record = self.flights.records.get(self.saved_id)
        return phase(record) if record else None

    @property
    def extra_state_attributes(self):
        record = self.flights.records.get(self.saved_id)
        return display_row(record, self.entity_id, utc_now()) if record else {}

    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(self.hass, self.flights.signal, self._write))
        self.flights.publish()

    @callback
    def _write(self):
        if self.saved_id in self.flights.records:
            self.async_write_ha_state()


class DashboardSensor(SensorEntity):
    _attr_should_poll = False
    _attr_icon = "mdi:airplane-clock"
    _attr_name = "Flight Watch Dashboard"
    _unrecorded_attributes = frozenset({"saved", "active", "flights"})

    def __init__(self, flights):
        self.flights = flights
        self._attr_unique_id = f"{flights.entry.entry_id}_dashboard"

    @property
    def native_value(self):
        return len(self.flights.records)

    @property
    def extra_state_attributes(self):
        registry = er.async_get(self.hass)
        now = utc_now()
        time_zone = self.flights.time_zone
        saved, active_rows, plotted = [], [], {}
        for record in sorted(self.flights.records.values(), key=lambda rec: rec["departure_date"]):
            entity = registry.async_get_entity_id("sensor", DOMAIN, record["id"])
            row = display_row(record, entity, now)
            row["period"] = flight_period(record, now, time_zone)
            saved.append(row)
            if row["period"] == "current":
                active_rows.append(row)
                if item := map_flight(record, now, time_zone):
                    plotted[item["id"]] = item
        return {
            "config_entry_id": self.flights.entry.entry_id,
            "time_zone": self.hass.config.time_zone,
            "saved": saved,
            "active": active_rows,
            "flights": list(plotted.values())[:20],
        }

    async def async_added_to_hass(self):
        self.async_on_remove(async_dispatcher_connect(self.hass, self.flights.signal, self.async_write_ha_state))
        self.async_on_remove(self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, self._registry_changed))

    @callback
    def _registry_changed(self, event):
        registry = er.async_get(self.hass)
        entity = registry.async_get(event.data["entity_id"])
        if entity and entity.domain == "sensor" and entity.platform == DOMAIN and entity.unique_id in self.flights.records:
            self.async_write_ha_state()
