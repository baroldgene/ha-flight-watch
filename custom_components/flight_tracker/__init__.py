"""Flight Watch custom integration."""
import asyncio
from datetime import timedelta
from pathlib import Path

from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace import LOVELACE_DATA
from homeassistant.components.lovelace.resources import ResourceStorageCollection
from homeassistant.const import Platform
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.loader import async_get_integration

from .coordinator import Flights
from .model import DOMAIN, utc_now
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = (Platform.SENSOR, Platform.EVENT)
RESOURCE_PATH = "/flight_watch_static"
CARD_MODULE = f"{RESOURCE_PATH}/flight-watch.js"


async def async_setup(hass, config):
    async_setup_services(hass)
    await hass.http.async_register_static_paths([
        StaticPathConfig(RESOURCE_PATH, str(Path(__file__).parent / "frontend"), False),
    ])
    return True


async def async_setup_entry(hass, entry):
    resources, card = await _async_find_card_resource(hass)
    if resources is not None:
        integration = await async_get_integration(hass, DOMAIN)
        url = f"{CARD_MODULE}?v={integration.version}"
        data = {"url": url, "res_type": "module"}
        if card is None:
            await resources.async_create_item(data)
        elif card["url"] != url or card["type"] != "module":
            await resources.async_update_item(card["id"], data)

    flights = entry.runtime_data = Flights(hass, entry)
    await flights.load()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def tick(_now):
        now = utc_now()
        await flights.check_activities(now, source="scheduled")
        await flights.resume_due_tracking(now)
        await flights.purge_landed_history()
        await flights.refresh(automatic=True)
        await flights.check_activities(utc_now(), source="scheduled")

    entry.async_on_unload(async_track_time_interval(hass, tick, timedelta(minutes=1)))
    return True


async def async_unload_entry(hass, entry):
    flights = entry.runtime_data
    flights.stopping = True
    if flights.refresh_task and not flights.refresh_task.done():
        await asyncio.gather(flights.refresh_task, return_exceptions=True)
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not unloaded:
        flights.stopping = False
    return unloaded


async def async_remove_entry(hass, entry):
    resources, card = await _async_find_card_resource(hass)
    if card is not None:
        await resources.async_delete_item(card["id"])
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()


async def _async_find_card_resource(hass):
    resources = hass.data[LOVELACE_DATA].resources
    if not isinstance(resources, ResourceStorageCollection):
        return None, None
    await resources.async_get_info()
    card = next(
        (item for item in resources.async_items() if item["url"].split("?", 1)[0] == CARD_MODULE),
        None,
    )
    return resources, card
