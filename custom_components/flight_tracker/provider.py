"""Flightradar24 transport, parsing, and dated occurrence matching."""
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime
from math import isfinite
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from FlightRadarAPI.core import Core
from FlightRadarAPI.errors import CloudflareError, FlightRadarError
from FlightRadarAPI.request import APIClient
from curl_cffi.requests.exceptions import RequestException

from .model import instant, utc_now

TTL = {"schedule": 300, "board": 300, "details": 120}
MAX_POINTS = 60


def at(data, *keys):
    """Read a path in nullable provider JSON."""
    for key in keys:
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def number(value, minimum, maximum):
    if type(value) in (int, float) and isfinite(value) and minimum <= value <= maximum:
        return value
    return None


def timestamp(raw):
    value = number(raw, 1, 4_102_444_800)
    return datetime.fromtimestamp(value, UTC).isoformat() if value else None


def departure_delay(scheduled, estimated):
    if scheduled and estimated:
        return round((instant(estimated) - instant(scheduled)).total_seconds() / 60)
    return None


def code(value):
    if isinstance(value, str) and value.isascii() and value.isalnum() and 2 <= len(value) <= 4:
        return value.upper()
    return None


def airport(raw):
    if not isinstance(raw, dict):
        return None
    return {
        "iata": code(at(raw, "code", "iata")),
        "icao": code(at(raw, "code", "icao")),
        "city": at(raw, "position", "region", "city"),
        "timezone": at(raw, "timezone", "name"),
        "offset": number(at(raw, "timezone", "offset"), -43200, 50400),
        "latitude": number(at(raw, "position", "latitude"), -90, 90),
        "longitude": number(at(raw, "position", "longitude"), -180, 180),
    }


def codes(value):
    return {value.get(key) for key in ("iata", "icao") if value and value.get(key)}


def position(raw):
    lat = number(at(raw, "lat"), -90, 90)
    lon = number(at(raw, "lng"), -180, 180)
    observed = timestamp(at(raw, "ts"))
    if lat is None or lon is None or observed is None:
        return None
    return {
        "latitude": lat,
        "longitude": lon,
        "observed_at": observed,
        "altitude": number(at(raw, "alt"), -2000, 70000),
        "heading": number(at(raw, "hd"), 0, 360),
        "ground_speed": number(at(raw, "spd"), 0, 1500),
        "on_ground": at(raw, "ground") if at(raw, "ground") in (0, 1) else None,
    }


def parse_flight(raw, local=None, side=None):
    """Retain normalized facts and a bounded history of reported fixes."""
    operating = at(raw, "identification", "number", "default")
    if not isinstance(operating, str):
        return None
    aliases = {operating.upper()}
    alternative = at(raw, "identification", "number", "alternative")
    if isinstance(alternative, str):
        aliases.add(alternative.upper())
    airline = at(raw, "airline", "code") or {}
    for key in ("iata", "icao"):
        prefix = code(at(airline, key))
        for other in ("iata", "icao"):
            reported = code(at(airline, other))
            if prefix and reported and operating.upper().startswith(reported):
                aliases.add(prefix + operating.upper()[len(reported):])
    # FR24 supplies codeshares on the identified operating flight.
    codeshare = at(raw, "identification", "codeshare")
    for alias in codeshare if isinstance(codeshare, list) else ():
        value = alias if isinstance(alias, str) else at(alias, "number")
        if isinstance(value, str):
            aliases.add(value.upper())

    snapshot = {
        "provider_id": at(raw, "identification", "id"),
        "flight_number": operating.upper(),
        "callsign": at(raw, "identification", "callsign"),
        "origin": airport(at(raw, "airport", "origin")),
        "destination": airport(at(raw, "airport", "destination")),
        "registration": at(raw, "aircraft", "registration"),
        "aircraft_code": at(raw, "aircraft", "model", "code"),
    }
    if side and local:
        snapshot[side] = {
            **local, **{k: v for k, v in (snapshot[side] or {}).items() if v is not None},
        }
    for kind in ("scheduled", "estimated", "actual"):
        for leg in ("departure", "arrival"):
            path = "real" if kind == "actual" else kind
            snapshot[f"{kind}_{leg}"] = timestamp(at(raw, "time", path, leg))
    for leg in ("departure", "arrival"):
        snapshot[f"actual_gate_{leg}"] = timestamp(at(raw, "time", "other", f"actualGate{leg.title()}"))
    estimated = snapshot["estimated_departure"]
    scheduled = snapshot["scheduled_departure"]
    snapshot["delay_minutes"] = departure_delay(scheduled, estimated)

    trail = at(raw, "trail")
    if isinstance(trail, list):
        fixes = sorted(
            (fix for row in trail[:MAX_POINTS] if (fix := position(row))),
            key=lambda fix: fix["observed_at"],
        )
        if fixes:
            snapshot["position"] = fixes[-1]
            snapshot["coordinates"] = [[fix["latitude"], fix["longitude"]] for fix in fixes]

    status_fields = tuple(str(value or "").strip().lower() for value in (
        at(raw, "status", "text"), at(raw, "status", "generic", "status", "text"),
    ))
    status = " ".join(status_fields)
    if "cancel" in status:
        snapshot["phase"] = "canceled"
    elif snapshot["actual_gate_arrival"] or "arrived at gate" in status or "at gate" in status and snapshot["actual_arrival"]:
        snapshot["phase"] = "at_gate"
    elif snapshot["actual_arrival"] or "landed" in status:
        snapshot["phase"] = "landed"
    elif snapshot["actual_departure"] or any(
        label in status for label in ("airborne", "in flight", "in-flight", "en route", "en-route")
    ):
        snapshot["phase"] = "in_flight"
    elif "taxi" in status:
        snapshot["phase"] = "taxiing"
    elif snapshot["actual_gate_departure"] or any(
        label in status for label in ("left gate", "left the gate", "pushback", "pushed back")
    ):
        snapshot["phase"] = "left_gate"
    elif (snapshot["delay_minutes"] or 0) > 0 or "delayed" in status:
        snapshot["phase"] = "delayed"
    elif scheduled:
        snapshot["phase"] = "scheduled"

    # A missing estimate in a partial response leaves the last estimate intact.
    estimates = at(raw, "time", "estimated")
    cleared = isinstance(estimates, dict) and "departure" in estimates and estimates["departure"] is None
    on_time = any(value in ("scheduled", "on time", "on-time") for value in status_fields)
    if estimated is None and not (snapshot.get("phase") == "scheduled" and (cleared or on_time)):
        del snapshot["estimated_departure"]
    return aliases, snapshot


def same_departure_date(snapshot, departure_date):
    departure = instant(snapshot["scheduled_departure"])
    origin = snapshot["origin"] or {}
    if not departure:
        return False
    name = origin.get("timezone")
    if isinstance(name, str) and name:
        try:
            return departure.astimezone(ZoneInfo(name)).date().isoformat() == departure_date
        except (ZoneInfoNotFoundError, ValueError):
            pass
    # An offset on the supplied flight row is usable when the IANA zone is absent.
    if (offset := origin.get("offset")) is not None:
        return (departure + timedelta(seconds=offset)).date().isoformat() == departure_date
    return False


def matches(record, candidate):
    aliases, snapshot = candidate
    if record["flight_number"] not in aliases or not same_departure_date(snapshot, record["departure_date"]):
        return False
    return all(
        codes(snapshot[side]) and (not record[side] or record[side] in codes(snapshot[side]))
        for side in ("origin", "destination")
    )


def same_route(first, second):
    return all(codes(first.get(side)) & codes(second.get(side)) for side in ("origin", "destination"))


def resolve(record, candidates):
    """Return at most one dated leg, coalescing repeated rows for that leg."""
    found = []
    for candidate in candidates:
        if not candidate or not matches(record, candidate):
            continue
        snapshot = candidate[1]
        for index, old in enumerate(found):
            route_matches = same_route(snapshot, old)
            same_id = snapshot["provider_id"] and snapshot["provider_id"] == old["provider_id"] and route_matches
            duplicate = route_matches and snapshot["scheduled_departure"] == old["scheduled_departure"]
            conflicting_ids = snapshot["provider_id"] and old["provider_id"] and not same_id
            if same_id or duplicate and not conflicting_ids:
                found[index] = merge(old, snapshot)
                break
        else:
            found.append(snapshot)
    if len(found) > 1:
        return None, "ambiguous"
    return (found[0], "matched") if found else (None, "waiting")


PHASE_ORDER = {
    "unknown": 0, "scheduled": 1, "delayed": 1, "left_gate": 2, "taxiing": 3,
    "in_flight": 4, "landed": 5, "at_gate": 6, "canceled": 7,
}


def merge(old, new):
    output = {**old, **{k: v for k, v in new.items() if v is not None or k == "estimated_departure"}}
    output["delay_minutes"] = departure_delay(output.get("scheduled_departure"), output.get("estimated_departure"))
    for side in ("origin", "destination"):
        if old.get(side) and new.get(side):
            output[side] = {**old[side], **{k: v for k, v in new[side].items() if v is not None}}
    if "phase" in old and PHASE_ORDER[old["phase"]] > PHASE_ORDER[output["phase"]]:
        output["phase"] = old["phase"]
    if output.get("phase") == "scheduled" and (output["delay_minutes"] or 0) > 0:
        output["phase"] = "delayed"
    if old.get("position") and new.get("position") and old["position"]["observed_at"] > new["position"]["observed_at"]:
        for key in ("position", "coordinates"):
            output[key] = old[key]
    return output


@dataclass
class Result:
    data: dict | None = None
    fetched_at: datetime | None = None
    error: str | None = None
    retry_at: datetime | None = None
    cached: bool = False


def retry_delay(header, now, fallback):
    if header:
        try:
            return timedelta(seconds=max(0, int(header)))
        except (ValueError, OverflowError):
            try:
                return max(timedelta(), parsedate_to_datetime(header).astimezone(UTC) - now)
            except (ValueError, TypeError, OverflowError):
                pass
    return fallback


class Provider:
    """Serialize requests through the coordinator and cache per endpoint/key."""

    def __init__(self, hass):
        self.hass = hass
        self.cache = OrderedDict()
        self.paused = {}

    @staticmethod
    def fetch(endpoint, key):
        url = {
            "schedule": Core.api_flightradar_base_url + "/flight/list.json",
            "board": Core.api_airport_data_url,
            "details": Core.flight_data_url.format(key),
        }[endpoint]
        params = {
            "schedule": {"query": key, "fetchBy": "flight", "limit": 50, "page": 1},
            "board": {"code": key, "limit": 100, "page": 1, "format": "json"},
            "details": {},
        }[endpoint]
        try:
            response = APIClient().request_standalone(
                url, params=params, headers=Core.json_headers, timeout=12,
                allowed_error_codes=list(range(400, 600)),
            )
            status = response.get_status_code()
            if status >= 400:
                return None, f"HTTP {status}", response.get_headers().get("Retry-After")
            data = response.get_json_content()
            if not isinstance(data, dict):
                return None, "Unexpected provider response", None
            return data, None, None
        except CloudflareError as err:
            return None, f"HTTP {err.response.status_code}", err.response.headers.get("Retry-After")
        except (FlightRadarError, RequestException, ValueError):
            return None, "Provider request failed", None

    async def get(self, endpoint, key):
        now = utc_now()
        pair = (endpoint, key)
        previous = self.cache.get(pair)
        if previous and previous.retry_at and now < previous.retry_at:
            return Result(error=previous.error, retry_at=previous.retry_at, cached=True)
        if previous and previous.fetched_at and now - previous.fetched_at < timedelta(seconds=TTL[endpoint]):
            return Result(previous.data, previous.fetched_at, cached=True)
        if (pause := self.paused.get(endpoint)) and now < pause:
            return Result(error="Provider endpoint cooling down", retry_at=pause, cached=True)
        data, error, header = await self.hass.async_add_executor_job(self.fetch, endpoint, key)
        now = utc_now()
        if error:
            fallback = timedelta(minutes=15 if error in ("HTTP 403", "HTTP 429") else 5)
            retry = now + max(fallback, retry_delay(header, now, fallback))
            if error in ("HTTP 403", "HTTP 429") or header:
                self.paused[endpoint] = retry
            result = Result(error=error, retry_at=retry)
        else:
            result = Result(data, now)
        self.cache[pair] = result
        self.cache.move_to_end(pair)
        if len(self.cache) > 64:
            self.cache.popitem(last=False)
        return result
