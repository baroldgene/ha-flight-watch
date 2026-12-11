# Flight Tracker for Home Assistant

Developer handoff · 2026-12-10

## Goal

Build a standalone Home Assistant custom integration that follows flights a person explicitly saves. It should resolve the correct dated flight, show its schedule and delays before takeoff, and display actual movement and position as the provider reports them. Keep the existing Flightradar24 Tracking Card experience, add two purpose-built flight list cards, and make saved flights individually addressable in Home Assistant.

The integration prepares Live Activity payloads for user-written automations. Users choose when to start, update, or end an activity, which devices receive it, and whether to use Live Activities at all.

## Current setup and lessons

The reference installation runs Home Assistant 2026.12.1 and the HACS Flightradar24 integration v2.8.0. Its Flights dashboard has **Upcoming** and **Active** views. The current workflow uses `todo.flights` for saved entries, JSON in each item description for tracking state, a minute-based automation and FlightRadar24 movement events for refreshes, and MQTT topic `ha/flights/dashboard` to publish the dashboard state. The view reads `sensor.flights_dashboard` and uses the upstream `custom:flightradar24-tracking-card` for the map. Existing controls include **Track now** on a saved flight card, **Refresh data** in the Active flights heading, and an editor for the title, flight number, departure date, and optional departure airport. The current scripts also contain phone-specific notification logic. [Queue automation](../automations.yaml#L1401) · [Flight scripts](../scripts.yaml#L221)

| Observed case | What happened | Requirement it illustrates |
| --- | --- | --- |
| UA1302, CLE → DEN, Dec 10 | Flightradar24 supplied a dated occurrence with times and a flight ID. Tracking progressed through landing and arrival at the gate. | Bind movement to a specific occurrence so updates and completion affect the right flight. |
| UA5488, DEN → GJT, Dec 10 | The tracked-flights feed returned a generic `schedule` row keyed by flight number, without departure timestamps. The GJT arrivals board already had the dated record. It reported 1:25 p.m. scheduled departure, 1:35 p.m. estimated departure, and 2:36 p.m. scheduled arrival, all Mountain Time. | Resolve schedule information separately from live position. A registration or search hit alone is insufficient to identify the day's flight. |
| UA5488 map and manual controls | **Track now** opened an activity while data was pending. The map initially said **No tracked flights** because the active list had a saved flight but the map list lacked a matched live position. The dashboard was changed to show a waiting message. | Make saved, scheduled, and live-with-position distinct. The user should be able to tell which information is available. |

The current GJT arrivals/departures fallback was verified with UA5488. It affects flights on the monitored airport's board. No request errors or HTTP 429s were found in the logs inspected for that incident. Upstream v2.8.0 constructs schedule search rows from basic identity fields and enriches live matches through the details path. The missing time in the tracked row was consistent with that implementation. [Upstream lookup code](https://github.com/AlexandrErohin/home-assistant-flightradar24/blob/v2.8.0/custom_components/flightradar24/api/flight.py#L743-L791) · [Existing schedule fallback](../scripts.yaml#L510)

## Version 1 scope

- Own the lifecycle of explicitly saved commercial flight occurrences. Support add, edit, remove, refresh, and immediate tracking. Keep completed rows viewable and make removal an explicit action.
- Support schedules, estimated and actual departure and arrival, delay or cancellation when reported, and positions when available. A route through the user's home airport is one possible itinerary. For other routes, use the saved flight's own origin or a provider that can resolve the flight directly.
- Expose an entity per saved flight that users can inspect in Home Assistant and edit through an action. Provide an aggregate dashboard sensor, the existing Tracking Card, and two custom list cards.
- Provide a response-only Live Activity payload action and document how to use it from an automation.
- Focus provider requests on saved occurrences and their routes. Nearby aircraft discovery, popular flights, airport weather and aggregate statistics, tail-number fleets, and automatic notification delivery are outside the first release.

## Flight identity, storage, and entities

Use one persisted record per saved occurrence. A Home Assistant-managed versioned store is the proposed source of truth. Expose a sensor for each occurrence and use the same records to publish an aggregate sensor for the cards. Maintain a stable unique ID derived from an internal saved-flight ID. A friendly title, revised flight number, provider ID, or Home Assistant entity rename must never become the storage key.

| Data | Contract |
| --- | --- |
| User-editable fields | Operating flight number, departure date, optional origin and destination airports, optional friendly title, and user-defined tags. Normalize and validate flight numbers and IATA/ICAO airport inputs. Interpret the date as the local calendar date at departure. Use the Home Assistant time zone for display by default. Store provider timestamps with timezone information. |
| Provider identity | Resolve by operating number, departure date, and known airports. Use documented aliases where available. If the origin was omitted and multiple legs match, ask for an origin instead of guessing. Once confirmed, retain the provider's occurrence ID for live polling. Clear it and re-resolve if a user changes flight identity fields. A label-only edit keeps the match. |
| Sensor state and attributes | State reflects the flight phase, for example `scheduled`, `delayed`, `taxiing`, `in_flight`, `landed`, `at_gate`, `canceled`, or `unknown`. Attributes expose editable inputs, resolved route, scheduled/estimated/actual times, last successful update, and position availability. Missing values are null. Show source freshness separately from the phase so a delayed provider response doesn't turn a scheduled flight into an unknown phase. |
| Entity editing | The entity appears in the integration and entity picker so users can inspect it and reference it in automations. The card editor and a discoverable **Update flight** action write user fields. Provider facts and sensor attributes are read-only. Use the same validation for card and automation calls. Per-flight config subentries are optional if they improve the native editor without creating a second source of truth. |
| Aggregate sensor | Publish the saved and active lists with each record's stable ID and current entity ID. Expose a bounded `flights` attribute for map-compatible, confirmed positions. Keep raw provider responses and unbounded position history out of entity attributes. |

A **Track now** action requests a refresh and marks eligible near-term and live occurrences active. It emits the Live Activity start event when the occurrence has usable departure or live data. Current flights offer **Stop tracking**. Stopping before the configured Live Activity window resumes tracking at that window. The Active list also includes automatically eligible flights with a matched near-term departure or a provider-reported live phase. A completed or canceled occurrence leaves Active and remains visible in Saved. A disappeared position is insufficient to assert arrival.

## Provider and refresh

1. **Prove the schedule lookup first.** Test a flight whose route includes neither GJT nor another configured home airport. Resolve the dated occurrence and its schedule before the live feed has a position. Also test two dated occurrences with the same flight number and a same-day dual-leg example.
2. **Reuse selectively.** The existing integration and its unofficial FlightRadarAPI client are useful references for parsing, movement events, and per-endpoint cooldowns. For a prototype using that client, try a lookup for the saved flight's actual departure airport, cache shared airport results, and verify board coverage and lookahead. Keep at most one provider implementation in the first release. Isolate provider parsing from saved-flight matching so swapping the upstream source does not change the entities or cards. [Upstream MIT license](https://github.com/AlexandrErohin/home-assistant-flightradar24/blob/v2.8.0/LICENSE) · [FlightRadarAPI SDK](https://github.com/JeanExtreme002/FlightRadarAPI)
3. **Choose a viable provider before release.** Flightradar24's official API currently exposes live and historical data without future timetables. FlightAware AeroAPI is a candidate for both schedules and positions, subject to checking plan coverage, request cost, and usage terms against this workflow. The MIT source license governs reuse of code. Provider data access and redistribution have their own terms. Document the supported schedule horizon and incomplete-data behavior for whichever source is selected. [Flightradar24 API FAQ](https://fr24api.flightradar24.com/docs/faq) · [FlightAware AeroAPI](https://www.flightaware.com/commercial/aeroapi/)
4. **Keep polling proportional.** Idle when no flight needs data. Refresh future schedules less often than imminent and airborne flights. Coalesce overlapping refreshes and repeated clicks. Honor provider retry instructions and back off on 429s and transient failures. Preserve the last successful schedule and label aged position data. Store the last successful fetch, endpoint errors, and rate-limit expiry separately so a failing endpoint cannot silently make stale records look fresh. A manual refresh should report when a cooldown prevented a new request. [Home Assistant fetching guidance](https://contributors.home-assistant.io/core/integrations/fetching-data/) · [Upstream cooldown implementation](https://github.com/AlexandrErohin/home-assistant-flightradar24/blob/v2.8.0/custom_components/flightradar24/api/client.py#L112-L154)

Merge schedule and live data only after validating that both refer to the saved occurrence. Schedule and estimated times can populate the cards before the flight is live. Actual times, movement status, and coordinates come from a confirmed occurrence. Keep schedule estimates, actual movement, and position age distinguishable in the UI. Airport locations and planned routes must never appear as reported aircraft positions.

## Dashboard cards

| Card | Required behavior |
| --- | --- |
| **Flightradar24 Tracking Card** | Preserve the actual upstream Tracking Card used today, including aircraft selection, live marker and heading, observed track, origin/destination route display, and familiar configuration options. Pin the reused source to v2.8.0 for the initial port. Adapt the aggregate sensor `flights` payload to the card's expected fields, including the provider occurrence ID, route, coordinates and position where available. Package the resource so the new integration can render it with upstream disabled. Avoid duplicate JavaScript element registration and preserve existing dashboards during coexistence. Preserve source notices and basemap attribution. |
| **Flight List** | Provide one card type with all, current, future, and past filters. Let the user independently show **Add flight** and **Refresh data** in the header. Show the title or number, date, route, and phase, with status and arrival time in current rows. Show flight times, freshness, a pending-position message where applicable, and per-flight actions under **Details**. Show **Stop tracking** on current flights and **Track now** on other unfinished flights. Stopping keeps the flight saved and pauses provider updates until tracking resumes. Confirm removal. |

Make **Flight List** addable through the Home Assistant card picker. The map can keep its supported selection and follow/route behavior during migration. If the original and standalone resource types cannot safely coexist under the same tag, register a namespaced tag for the reused card and provide a one-line card-type migration. [Upstream Tracking Card documentation](https://github.com/AlexandrErohin/home-assistant-flightradar24/blob/v2.8.0/README.md#flightradar24-tracking-card) · [Upstream MIT license](https://github.com/AlexandrErohin/home-assistant-flightradar24/blob/v2.8.0/LICENSE)

## Home Assistant actions and Live Activity appearance

Use a separate integration domain. `flight_tracker` is the proposed domain used below. Provide UI-selectable actions for Add flight, Update flight, Remove flight, Track now, Stop tracking, and Refresh data. Describe each action and its selectors in `services.yaml`. Operations on a saved flight target its entity. Add and refresh target the integration instance. Provide an occurrence-level state change signal users can select for meaningful changes such as delay, takeoff, landing, and cancellation. Raw position refreshes should be distinguishable from those changes. [Home Assistant integration actions](https://contributors.home-assistant.io/core/integrations/actions/)

Include **Build flight Live Activity payload** as a response-only action, `flight_tracker.get_live_activity_payload`. It accepts one flight entity and formats the current saved snapshot. Reading the payload performs no provider request, state mutation, or notification delivery. Invalid or ambiguous targets produce a translated validation error. Return a Companion app-ready object with:

- `title` and `message`. Prefer the user's title with the flight number as fallback. Use plain status text and distinguish ETD/ETA from scheduled times and actual movement. Include a time zone where useful.
- Nested `data` with `live_update: true`, a stable and unique occurrence `tag`, a short `critical_text`, and an appropriate `notification_icon`. Include `url` only when configured.
- Optional `progress` and `progress_max` when actual departure and a usable arrival estimate allow time-based progress. Clamp the value and omit it when there is insufficient data. A confirmed landing may show a completed bar. A lack of position alone is not a progress signal.

Expose one **Flight Watch Events** entity for all saved flights. Emit `live_activity_ready` once per tracking start when the estimated or scheduled departure enters the configurable lead time, when a flight is first detected airborne, or when a near-term flight is tracked manually. Provide independent `live_activity_manual_start` and `live_activity_scheduled_start` events so an early manual start leaves the scheduled trigger available. Default the automatic lead time to 60 minutes and accept zero to wait until the flight is in progress. Emit lifecycle events including delay changes, takeoff, landing, gate arrival, and cancellation on the same entity. Include flight details, tags, the formatted activity, and flags for the start events already emitted so automations can filter later updates.

Document the stable tag so user automations can update or clear the same activity. Give users a sample that calls the formatter and explicitly chooses a notify action. Recipients, sound, update cadence, start/end conditions, and cleanup remain decisions for the user's automation. [Home Assistant Companion Live Activity payload](https://companion.home-assistant.io/docs/notifications/live-activities/)

```yaml
actions:
  - action: flight_tracker.get_live_activity_payload
    target:
      entity_id: sensor.flight_ua5488
    response_variable: activity
  - action: notify.mobile_app_your_phone
    data:
      title: "{{ activity.title }}"
      message: "{{ activity.message }}"
      data: "{{ activity.data }}"
```

The second action is an illustration for a user-authored automation. The integration never runs it. End an activity in that automation via the Companion app's clear command using the same tag.

## Migration and validation

- Build and package a standalone custom integration, with UI setup, a versioned manifest and frontend resources, installation instructions, and an example Flights dashboard. Target the known Home Assistant 2026.12.1 setup first and document the versions actually tested. A custom HACS repository is a suitable distribution path.
- Provide a non-destructive import from `todo.flights` or a documented import action using its supported API. Preserve the original saved rows, title, flight number, dates, airport codes, completion status, and a legacy-ID mapping. Make reruns idempotent. Revalidate old provider occurrence IDs before using them and leave old phone activity, retry, and notification bookkeeping behind.
- Compare the standalone dashboard against the existing one with the same small set of flights. Keep current dashboards and saved data intact during comparison. During live cutover, turn off overlapping polling and whichever legacy notification paths the user chooses to retire, and point automations at the new entities or actions. Preserve a rollback path to the existing saved list and dashboard. Avoid doubling live requests when comparing providers or integrations.

| Acceptance case | Expected result |
| --- | --- |
| Repeat flight numbers, multiple legs, midnight and daylight-saving transitions | Match the selected occurrence using the departure airport's local date. Ambiguous results require user input. Edits and restarts preserve the saved ID and its entity identity. |
| UA5488-style schedule row, including a route outside the monitored airport | A dated schedule can populate the cards before coordinates exist. A generic number-only row never attaches the wrong occurrence or creates an aircraft marker. |
| Taxi, takeoff, landing, gate arrival, and missing position | Confirmed transitions update the correct flight, with no false landing from feed silence. A marker appears when a matching position arrives and is clearly marked stale or withheld after it expires. |
| Provider 429, timeout, recovery, and simultaneous manual/automatic refresh | Last good values remain readable, health is visible, cooldowns are honored, and updates resume when the provider returns. |
| Card and automation behavior | Two list cards and the upstream Tracking Card operate with the old integration disabled, including mobile controls, per-flight editing, and no misleading empty map. The formatting action works with an ordinary `response_variable` and never contacts a phone on its own. |
| Restart and migration | Add, edit, completed status, and map selection recover from persistent records as appropriate. A repeated import creates no duplicates. Test one install alongside the existing upstream resources and one without them. |

Use recorded or synthetic fixtures for schedule-only, live, completed, ambiguous, and error responses. Cover the Home Assistant action flows and card rendering separately. Run a live comparison only after provider schedule coverage and request usage are understood.
