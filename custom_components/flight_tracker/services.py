"""Actions for saved flights and legacy to-do import."""
from datetime import date, datetime
import json
import re

import probatio

from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.const import ATTR_CONFIG_ENTRY_ID
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError, Unauthorized
from homeassistant.helpers import config_validation as cv, entity_registry as er, service

from .model import DOMAIN, INPUTS, live_activity, normalize, utc_now


def invalid(key):
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)


def fields(data):
    try:
        return normalize({key: data[key] for key in INPUTS if key in data})
    except ValueError as err:
        raise invalid(f"invalid_{err.args[0]}") from None


def todo_row(source, item):
    """Project one supported to-do row without carrying over legacy provider state."""
    summary = item.get("summary") or ""
    description = item.get("description") or ""
    try:
        payload = json.loads(description)
    except (ValueError, TypeError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    number = (
        payload.get("flight_number") or payload.get("flightNumber") or payload.get("number")
        or payload.get("flight")
    )
    departure = (
        payload.get("departure_date") or payload.get("departureDate") or payload.get("date")
        or item.get("due") or item.get("due_date") or item.get("due_datetime")
    )
    datestr = re.search(r"\b\d{4}-\d{2}-\d{2}\b", summary)
    if not number:
        text = summary.replace(datestr.group(), "") if datestr else summary
        match = re.search(r"\b(?:[A-Z]{3}|[A-Z][A-Z0-9]|[0-9][A-Z])\s*\d{1,4}[A-Z]?\b", text.upper())
        number = match.group() if match else None
    if not departure and datestr:
        departure = datestr.group()
    if not number or not departure or not item.get("uid"):
        raise ValueError("Missing flight number, departure date, or UID")
    if isinstance(departure, str) and "T" in departure:
        departure = datetime.fromisoformat(departure).date().isoformat()
    elif isinstance(departure, datetime):
        departure = departure.date().isoformat()
    elif isinstance(departure, date):
        departure = departure.isoformat()
    result = normalize({
        "flight_number": str(number),
        "departure_date": departure,
        "origin": payload.get("origin") or payload.get("departure_airport") or payload.get("departureAirport") or "",
        "destination": payload.get("destination") or payload.get("arrival_airport") or payload.get("destinationAirport") or "",
        "title": payload.get("title") or summary,
    })
    return result, f"{source}:{item['uid']}", item.get("status") == "completed"


@callback
def async_setup_services(hass):
    entry_field = {probatio.Required(ATTR_CONFIG_ENTRY_ID): cv.string}
    input_schemas = {key: probatio.Schema([str] if key == "tags" else str) for key in INPUTS}
    optional = {
        probatio.Optional(key): schema
        for key, schema in input_schemas.items()
    }
    add_fields = {
        (probatio.Required(key) if key in ("flight_number", "departure_date") else probatio.Optional(key)): schema
        for key, schema in input_schemas.items()
    }

    def instance(call):
        return service.async_get_config_entry(hass, DOMAIN, call.data[ATTR_CONFIG_ENTRY_ID]).runtime_data

    async def target(call, policy):
        entity_ids = await service.async_extract_entity_ids(call)
        if len(entity_ids) != 1:
            raise invalid("one_flight")
        entity_id = next(iter(entity_ids))
        entity = er.async_get(hass).async_get(entity_id)
        if not entity or entity.platform != DOMAIN or entity.domain != "sensor" or entity.disabled:
            raise invalid("one_flight")
        entry = service.async_get_config_entry(hass, DOMAIN, entity.config_entry_id)
        if entity.unique_id not in entry.runtime_data.records:
            raise invalid("one_flight")
        if call.context.user_id:
            user = await hass.auth.async_get_user(call.context.user_id)
            if not user or not user.permissions.check_entity(entity_id, policy):
                raise Unauthorized(context=call.context, entity_id=entity_id, permission=policy)
        return entry.runtime_data, entity.unique_id

    async def add(call):
        saved_id = await instance(call).add(fields(call.data))
        if call.return_response:
            return {"flight_id": saved_id}

    async def update(call):
        flights, saved_id = await target(call, POLICY_CONTROL)
        try:
            await flights.update(saved_id, fields(call.data))
        except KeyError:
            raise invalid("one_flight") from None

    async def remove(call):
        flights, saved_id = await target(call, POLICY_CONTROL)
        await flights.remove(saved_id)
        registry = er.async_get(hass)
        for platform in ("sensor", "event"):
            if entity_id := registry.async_get_entity_id(platform, DOMAIN, saved_id):
                registry.async_remove(entity_id)

    async def track(call):
        flights, saved_id = await target(call, POLICY_CONTROL)
        try:
            outcome = await flights.track(saved_id)
        except KeyError:
            raise invalid("one_flight") from None
        if call.return_response:
            return {"status": outcome}
        if outcome in ("cooldown", "provider_error", "outside_window", "provider_disabled"):
            raise invalid(outcome)

    async def stop_tracking(call):
        flights, saved_id = await target(call, POLICY_CONTROL)
        try:
            await flights.stop_tracking(saved_id)
        except KeyError:
            raise invalid("one_flight") from None

    async def refresh(call):
        results = await instance(call).refresh()
        if call.return_response:
            return {"flights": results}
        if not results or "refreshed" in results.values():
            return
        for outcome in ("provider_error", "cooldown", "outside_window", "provider_disabled"):
            if outcome in results.values():
                raise invalid(outcome)

    async def payload(call):
        flights, saved_id = await target(call, POLICY_READ)
        if not (record := flights.records.get(saved_id)):
            raise invalid("one_flight")
        return live_activity(record, utc_now(), flights.time_zone, flights.entry.data.get("activity_url"))

    async def import_todo(call):
        flights = instance(call)
        source = call.data["source"]
        response = await hass.services.async_call(
            "todo", "get_items", target={"entity_id": source},
            service_data={"status": ["needs_action", "completed"]},
            blocking=True, return_response=True, context=call.context,
        )
        items = (response or {}).get(source, {}).get("items")
        if items is None:
            raise invalid("invalid_todo")
        rows, skipped = [], []
        for item in items:
            try:
                rows.append(todo_row(source, item))
            except (ValueError, TypeError, AttributeError):
                skipped.append(item.get("uid") or item.get("summary"))
        imported = await flights.import_rows(rows)
        if call.return_response:
            return {"imported": imported, "duplicates": len(rows) - imported, "skipped": skipped}
        if skipped:
            raise invalid("import_skipped")

    admin = service.async_register_admin_service
    admin(hass, DOMAIN, "add_flight", add, probatio.Schema({**entry_field, **add_fields}), SupportsResponse.OPTIONAL)
    admin(hass, DOMAIN, "refresh_data", refresh, probatio.Schema(entry_field), SupportsResponse.OPTIONAL)
    admin(hass, DOMAIN, "import_todo", import_todo, probatio.Schema({
        **entry_field, probatio.Required("source"): cv.entity_domain("todo"),
    }), SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "update_flight", update, cv.make_entity_service_schema(optional))
    hass.services.async_register(DOMAIN, "remove_flight", remove, cv.BASE_ENTITY_SCHEMA)
    hass.services.async_register(DOMAIN, "track_now", track, cv.BASE_ENTITY_SCHEMA, SupportsResponse.OPTIONAL)
    hass.services.async_register(DOMAIN, "stop_tracking", stop_tracking, cv.BASE_ENTITY_SCHEMA)
    hass.services.async_register(DOMAIN, "get_live_activity_payload", payload, cv.BASE_ENTITY_SCHEMA, SupportsResponse.ONLY)
