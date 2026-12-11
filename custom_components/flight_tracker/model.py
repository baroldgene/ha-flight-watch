"""Saved occurrence rules and Home Assistant projections."""
from datetime import UTC, date, datetime, timedelta
import re
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

DOMAIN = "flight_tracker"
DEFAULT_ACTIVITY_LEAD_MINUTES = 60
MANUAL_TRACKING_WINDOW = timedelta(hours=24)
INPUTS = ("flight_number", "departure_date", "origin", "destination", "title", "tags")
IDENTITY = INPUTS[:4]
TIME_FIELDS = tuple(
    f"{kind}_{leg}"
    for kind in ("scheduled", "estimated", "actual")
    for leg in ("departure", "arrival")
) + ("actual_gate_departure", "actual_gate_arrival")
TERMINAL = {"at_gate", "canceled", "completed"}
MOVING = {"left_gate", "taxiing", "in_flight", "landed"}
PHASE_EVENTS = {
    "scheduled": "scheduled", "delayed": "delay_changed", "left_gate": "left_gate", "taxiing": "taxiing",
    "in_flight": "takeoff", "landed": "landing", "at_gate": "at_gate", "canceled": "canceled",
}
LIFECYCLE_EVENTS = (*PHASE_EVENTS.values(), "eta_changed")
ACTIVITY_EVENT_FLAGS = {
    "live_activity_manual_start": "activity_manual_start_sent",
    "live_activity_scheduled_start": "activity_scheduled_start_sent",
    "live_activity_ready": "activity_ready_sent",
}
LABELS = {
    "unknown": "Awaiting flight data",
    "scheduled": "Scheduled",
    "delayed": "Delayed",
    "left_gate": "Left gate",
    "taxiing": "Taxiing",
    "in_flight": "In flight",
    "landed": "Landed",
    "at_gate": "At gate",
    "canceled": "Canceled",
    "completed": "Completed",
}


def normalize(fields):
    """Normalize submitted fields. A blank optional value clears it."""
    result = {}
    for key, raw in fields.items():
        if key == "tags":
            tags = {}
            for tag in raw:
                if value := tag.strip():
                    tags.setdefault(value.lower(), value)
            result[key] = list(tags.values())
            continue
        value = raw.strip()
        if key == "flight_number":
            value = "".join(value.upper().split())
            if not re.fullmatch(r"(?:[A-Z]{3}|[A-Z][A-Z0-9]|[0-9][A-Z])[0-9]{1,4}[A-Z]?", value):
                raise ValueError(key)
        elif key == "departure_date":
            try:
                if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                    raise ValueError
                value = date.fromisoformat(value).isoformat()
            except ValueError:
                raise ValueError(key) from None
        elif key in ("origin", "destination"):
            value = value.upper()
            if value and not re.fullmatch(r"[A-Z]{3,4}", value):
                raise ValueError(key)
        elif len(value) > 100:
            raise ValueError(key)
        result[key] = value or None
    return result


def new_record(fields, **extra):
    return {
        "id": uuid4().hex,
        **dict.fromkeys(INPUTS),
        "tags": [],
        **fields,
        "snapshot": {},
        "health": {},
        "track_now": False,
        "tracking_paused": False,
        **extra,
    }


def instant(value):
    if value is None:
        return None
    return datetime.fromisoformat(value)


def phase(record):
    if record.get("legacy_completed"):
        return "completed"
    return record["snapshot"].get("phase", "unknown")


def landing_time(record):
    if phase(record) in ("landed", "at_gate"):
        data = record["snapshot"]
        return instant(
            data.get("actual_arrival") or record.get("landed_at")
            or data.get("actual_gate_arrival") or record.get("phase_since")
        )
    return None


def expected_departure(record):
    snapshot = record["snapshot"]
    return instant(snapshot.get("estimated_departure") or snapshot.get("scheduled_departure"))


def lifecycle_event(previous, current):
    if previous.get("revision") != current.get("revision"):
        return None
    current_phase = phase(current)
    if phase(previous) != current_phase:
        return PHASE_EVENTS.get(current_phase)
    before, after = previous["snapshot"], current["snapshot"]
    if current_phase == "delayed" and before.get("delay_minutes") != after.get("delay_minutes"):
        return "delay_changed"
    if current_phase == "in_flight" and before.get("estimated_arrival") != after.get("estimated_arrival"):
        return "eta_changed"
    return None


def manual_tracking_available(record, now):
    current = phase(record)
    if record.get("lookup") == "ambiguous" or current in TERMINAL:
        return False
    if current in ("left_gate", "taxiing", "in_flight"):
        return True
    if current == "landed":
        return active({**record, "tracking_paused": False}, now)
    departure = expected_departure(record)
    return departure is not None and timedelta() < departure - now <= MANUAL_TRACKING_WINDOW


def activity_start_events(record, now, lead_minutes, source):
    if record.get("tracking_paused") or record.get("lookup") == "ambiguous":
        return []
    current = phase(record)
    if current == "in_flight":
        scheduled = lead_minutes == 0
    elif source == "manual" and record["track_now"] and current in ("left_gate", "taxiing"):
        scheduled = False
    else:
        if current in TERMINAL | MOVING or record["snapshot"].get("actual_departure"):
            return []
        departure = expected_departure(record)
        if not departure or departure <= now:
            return []
        scheduled = (departure - now).total_seconds() <= lead_minutes * 60
        if not scheduled and not record["track_now"]:
            return []

    events = []
    if source == "manual" and record["track_now"]:
        events.append("live_activity_manual_start")
    elif source == "scheduled" and scheduled:
        events.append("live_activity_scheduled_start")
    events.append("live_activity_ready")
    return [event for event in events if not record.get(ACTIVITY_EVENT_FLAGS[event])]


def active(record, now):
    current = phase(record)
    if record.get("tracking_paused") or current in TERMINAL:
        return False
    if current == "landed":
        landed = landing_time(record)
        return bool(landed and now - landed <= timedelta(hours=2))
    if record["track_now"] or record.get("activity_ready_sent") or current in MOVING:
        return True
    departure = expected_departure(record)
    return bool(departure and now - timedelta(hours=6) <= departure <= now + timedelta(hours=2))


def flight_period(record, now, time_zone):
    if phase(record) in TERMINAL:
        return "past"
    if active(record, now):
        return "current"
    if phase(record) == "landed":
        return "past"
    snapshot = record["snapshot"]
    departure = expected_departure(record)
    if departure:
        return "future" if departure > now else "past"
    zone = (snapshot.get("origin") or {}).get("timezone")
    if isinstance(zone, str) and zone:
        try:
            time_zone = ZoneInfo(zone)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    today = now.astimezone(time_zone).date()
    return "future" if date.fromisoformat(record["departure_date"]) >= today else "past"


def position_status(record, now):
    position = record["snapshot"].get("position")
    if not position:
        return "pending"
    age = now - instant(position["observed_at"])
    return "available" if -timedelta(minutes=2) <= age <= timedelta(minutes=15) else "stale"


def display_row(record, entity_id, now):
    snapshot = record["snapshot"]
    return {
        "id": record["id"],
        "entity_id": entity_id,
        **{key: record.get(key) for key in INPUTS},
        "tags": record.get("tags", []),
        "phase": phase(record),
        "tracking_paused": record.get("tracking_paused", False),
        "resume_at_lead_time": record.get("resume_at_lead_time", False),
        "resolved_origin": snapshot.get("origin"),
        "resolved_destination": snapshot.get("destination"),
        "provider_id": snapshot.get("provider_id"),
        **{key: snapshot.get(key) for key in TIME_FIELDS},
        "delay_minutes": snapshot.get("delay_minutes"),
        "last_successful_update": record.get("last_successful_update"),
        "lookup": record.get("lookup"),
        "source_health": record["health"],
        "position_availability": position_status(record, now),
        "position_observed_at": (snapshot.get("position") or {}).get("observed_at"),
        "legacy_id": record.get("legacy_id"),
    }


def map_flight(record, now, time_zone):
    data = record["snapshot"]
    if not data.get("provider_id") or position_status(record, now) != "available":
        return None
    position = data["position"]
    item = {
        "id": data["provider_id"],
        "saved_id": record["id"],
        "tracked_type": "live",
        "flight_number": record["flight_number"],
        "callsign": data.get("callsign"),
        "aircraft_code": data.get("aircraft_code"),
        "aircraft_registration": data.get("registration"),
        "coordinates": data.get("coordinates", []),
        **{k: position.get(k) for k in ("latitude", "longitude", "heading", "altitude", "ground_speed", "on_ground")},
    }
    for side, leg in (("origin", "departure"), ("destination", "arrival")):
        airport = data.get(side) or {}
        prefix = f"airport_{side}_"
        item.update({
            prefix + "code_iata": airport.get("iata") or airport.get("icao"),
            prefix + "city": airport.get("city"),
            prefix + "latitude": airport.get("latitude"),
            prefix + "longitude": airport.get("longitude"),
        })
        times = {}
        for kind, upstream in (("scheduled", "scheduled"), ("estimated", "estimated"), ("actual", "real")):
            value = instant(data.get(f"{kind}_{leg}"))
            times[f"time_{upstream}_{leg}"] = int(value.timestamp()) if value else None
        item.update(times)
        localized = datetime.fromtimestamp(next((t for t in reversed(times.values()) if t), now.timestamp()), time_zone)
        item[prefix + "timezone_offset"] = int(localized.utcoffset().total_seconds())
        item[prefix + "timezone_abbr"] = localized.tzname()
    return item


def live_activity(record, now, time_zone, url):
    data = record["snapshot"]
    state = phase(record)
    status = "Waiting for takeoff" if state == "scheduled" else LABELS[state]
    message = [status]
    delay = data.get("delay_minutes")
    if delay and delay > 0 and state in ("delayed", "scheduled"):
        message.append(f"{delay} min late")
    for leg, names in (
        ("departure", ("Departed", "ETD", "Scheduled departure")),
        ("arrival", ("Landed", "ETA", "Scheduled arrival")),
    ):
        for kind, label in zip(("actual", "estimated", "scheduled"), names, strict=True):
            value = instant(data.get(f"{kind}_{leg}"))
            if value:
                message.append(f"{label} {value.astimezone(time_zone):%H:%M %Z}")
                break
    payload = {
        "live_update": True,
        "tag": f"flight-watch-{record['id']}",
        "critical_text": record["flight_number"] if state in ("unknown", "completed") else status,
        "notification_icon": {
            "in_flight": "mdi:airplane", "landed": "mdi:airplane-landing",
            "at_gate": "mdi:airplane-landing", "canceled": "mdi:airplane-off",
        }.get(state, "mdi:airplane-clock"),
    }
    if url:
        payload["url"] = url
    start = instant(data.get("actual_departure"))
    end = instant(data.get("estimated_arrival"))
    if state in ("landed", "at_gate"):
        payload.update(progress=100, progress_max=100)
    elif state == "in_flight" and start and end and start < end:
        total = max(1, round((end - start).total_seconds()))
        payload.update(progress=max(0, min(total, round((now - start).total_seconds()))), progress_max=total)
    elif state in ("scheduled", "delayed") and start is None:
        if (departure := expected_departure(record)) and departure > now:
            payload.update(chronometer=True, when=int(departure.timestamp()), when_relative=False)
    return {"title": record["title"] or record["flight_number"], "message": " · ".join(message), "data": payload}


def utc_now():
    return datetime.now(UTC)
