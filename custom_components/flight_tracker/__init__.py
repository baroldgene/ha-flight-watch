"""Flight Watch custom integration."""
import asyncio
from datetime import timedelta
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store

from .coordinator import Flights
from .model import DOMAIN
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = (Platform.SENSOR, Platform.EVENT)
RESOURCE_PATH = "/flight_watch_static"


async def async_setup(hass, config):
    async_setup_services(hass)
    await hass.http.async_register_static_paths([
        StaticPathConfig(RESOURCE_PATH, str(Path(__file__).parent / "frontend"), False),
    ])
    add_extra_js_url(hass, f"{RESOURCE_PATH}/flight-watch.js?v=0.1.0")
    return True


async def async_setup_entry(hass, entry):
    flights = entry.runtime_data = Flights(hass, entry)
    await flights.load()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    async def tick(_now):
        await flights.refresh(automatic=True)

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
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()
