# Flight Watch

Flight Watch is a standalone Home Assistant custom integration for flights you save by operating flight number and departure date. It shows schedules and delays before takeoff and plots confirmed aircraft positions when available. Each saved occurrence has a sensor and a companion event entity. Completed flights stay in the Flight List until you remove them.

**Version 0.1.1-beta02** targets Home Assistant 2026.12.1. This iteration uses the Flightradar24 prototype provider.

## Install through Marketplace

On Home Assistant 2026.12.1 or later, use the built-in **Marketplace**, which replaces HACS. If you added Flight Watch in HACS before upgrading Home Assistant, its listing carries over to Marketplace. [Home Assistant Marketplace documentation](https://www.home-assistant.io/integrations/marketplace/)

1. Open **Settings → Marketplace** and select **Add from link**. Enter `https://github.com/baroldgene/ha-flight-watch` and connect GitHub if prompted.
2. Select **Add**. If Marketplace asks for the repository type, choose **Integration**. Open the **Flight Watch** listing.
3. To receive beta releases, open the **⋮** menu and select **Include pre-releases**, then select **Install**. To pick a specific version, use **⋮ → Install another version** and select its tag under **Version**.
4. Complete the Flight Watch setup. If the setup dialog doesn't open, go to **Settings → Devices & services → Add integration** and select **Flight Watch**. Restart Home Assistant if prompted.
5. Under **URL or dashboard path for Live Activities**, optionally enter an HTTPS URL or a path such as `/flights/active`. You can change this later with **Reconfigure**.
6. Reload the browser. Edit your dashboard, select **Add card → By card**, and add **Flight List** and **Flight Watch Tracking Card**. The default entity is `sensor.flight_watch_dashboard`. You can also paste the [example dashboard YAML](examples/flights-dashboard.yaml) into a dashboard's raw configuration editor.

Flight Watch registers its JavaScript module automatically with Home Assistant's default dashboard resource settings. Hard-refresh the dashboard after updating Flight Watch if it still shows the previous cards. For YAML-managed resources, list `/flight_watch_static/flight-watch.js?v=0.1.1-beta02` as a module under `lovelace.resources`.

On the new dashboard, change `custom:flightradar24-tracking-card` to `custom:flight-watch-tracking-card` and point `entity` at the Flight Watch dashboard sensor. Keep any existing map settings. The original card type can coexist on other dashboards. The map loads Leaflet and tiles in the browser and retains upstream basemap attribution.

## Dashboard cards

- Add **Flight List** from the card picker. Its visual editor lets you combine a flight period, a tag, and a departure date filter. Current includes recently landed flights during gate follow-up. Future uses the best known departure time or the saved date. Past includes completed flights and flights whose departure window has passed. **Add flight** is on by default and **Refresh data** is off by default.
- Use **Tags** in the add or edit dialog to label a flight, one tag per line. **Flight tag** matches a whole tag regardless of case. **Departure date** filters on the date saved for the flight. Relative windows include today in Home Assistant's time zone. Custom date ranges include both endpoints and can leave either end open. In YAML, use `tag`, `date_filter`, and `date_from` or `date_to` for custom dates.
- In Sections, the Flight List supports widths from 6 to 12 columns. Leave **Card height** blank for automatic height or enter a height in pixels to scroll the rows while keeping the header visible. A fixed row count in the Sections **Layout** tab takes precedence over the pixel height. The [example dashboard](examples/flights-dashboard.yaml) caps the Past flights card at 360 px.
- Current flights show a colored status and the best known arrival time alongside a relative time. Select **Details** for flight actions. **Stop tracking** pauses provider updates and removes the flight from the current list and map. Find it under **All flights** and select **Track now** to resume. Use **Edit** to change a flight's name or itinerary. **Delete** asks for confirmation.
- Drag the **Flight Watch Tracking Card** to explore the map. Select **Follow aircraft** to resume automatic tracking of the map view.

In dashboard YAML, **Flight List** uses `custom:flight-watch-saved`. To update a `custom:flight-watch-active` card, change its type to `custom:flight-watch-saved` and set `filter: current`, `show_add_flight: false`, and `show_refresh_data: true`. See [the example dashboard](examples/flights-dashboard.yaml).

If Recorder is enabled, Flight Watch clears the individual flight sensor's and event entity's recorded history on the first cleanup check at least one hour after a confirmed landing. Checks run once a minute. The saved flight remains available to view, edit, or delete.

## Provider coverage

Flight Watch polls saved flights automatically after setup. You can turn off **Enable live prototype polling** under **Reconfigure**. The prototype uses the same unofficial FlightRadarAPI SDK as the upstream integration. Section 2.3 of Flightradar24's terms restricts automated access to its unofficial endpoints. [Flightradar24 Terms of Service](https://www.flightradar24.com/terms-of-service)

- Flight Watch looks up dates up to seven UTC calendar days on either side of today. Actual provider coverage varies. A December 10, 2026 lookup returned future UA735 schedules from Newark to Palermo for December 12, 14, and 16 without live IDs. A DEN departures-board sample covered a little over two hours in 100 rows. An airport board is a near-term fallback with variable coverage.
- Use the date at the departure airport, even for a departure that falls on a different UTC date. Flight Watch displays times in the Home Assistant time zone. If multiple legs match, edit the flight and add the origin. Add the destination too if it distinguishes the leg.
- **Track now** requests a refresh and starts or resumes tracking when near-term or live data is available. Once a flight is current, its Details show **Stop tracking**. A stop before the Live Activity lead time pauses the flight until that window. A stop during or after the window takes effect until you resume it. Flights also become current near departure, starting two hours before the best known departure time, or when the provider reports movement. Schedule requests are at least five minutes apart and run less often for future flights. Confirmed occurrence details can refresh every two minutes. A cooldown or outage preserves the last successful values. Aircraft fixes older than 15 minutes disappear from the map.
- Gate arrival requires a provider report. A confirmed landing stays visible in Saved after the two-hour gate follow-up window. Provider coverage for gate times, cancellation, and position varies.

## Actions

Use **Developer tools → Actions** or the dashboard controls.

| Action | Input |
| --- | --- |
| Add flight | Flight Watch instance, operating flight number, departure date, and optional origin, destination, title, and list of tags |
| Update flight | One saved flight sensor and the fields to edit. Pass `tags: []` to clear its tags. |
| Remove flight | One saved flight sensor |
| Track now | One saved flight sensor |
| Stop tracking | One saved flight sensor |
| Refresh data | Flight Watch instance |
| Build flight Live Activity payload | One saved flight sensor and a response variable |
| Import flights from a to-do list | Flight Watch instance and a source list |

Use **Event received** on **Flight Watch Events** (`event.flight_watch_events`) to handle events from every saved flight. Select a flight's individual changes entity to watch only that occurrence. Position-only updates do not emit lifecycle events.

### Live Activities

Choose one start event on **Flight Watch Events**:

| Event | When to use it | Filter for later updates |
| --- | --- | --- |
| `live_activity_ready` | Start at the lead time, when you use **Track now** and data is ready, or when Flight Watch first detects an airborne flight. It fires once per tracking session. | `activity_ready_sent` |
| `live_activity_manual_start` | Start only for flights you start or resume with **Track now** when it finds enough data. | `activity_manual_start_sent` |
| `live_activity_scheduled_start` | Start at the configured lead time, even if you started tracking the flight early. With a positive lead time, the flight must still be awaiting departure. | `activity_scheduled_start_sent` |

Set the **Live Activity lead time** during setup or under **Reconfigure**. The default is 60 minutes before the estimated departure, with scheduled departure as a fallback. A lead time of `0` waits for the first detection that the flight is airborne. If you stop tracking before the lead time, Flight Watch resumes at the lead time and uses the same activity tag. **Track now** can start an activity for a matched flight due within 24 hours, after it leaves the gate, while it's taxiing, or while it's airborne.

The event carries flight details and a ready-to-send `activity` payload. Use attributes such as `tags` and `flight_number` in automation conditions to route notifications. For example, require a tag to send family flights to a particular phone. Replace the notify action below with your Companion app's action. [Home Assistant Event received trigger](https://www.home-assistant.io/triggers/event.received/) · [Companion Live Activities](https://companion.home-assistant.io/docs/notifications/live-activities/#starting)

```yaml
alias: Start flight Live Activity
mode: parallel
triggers:
  - trigger: event.received
    target:
      entity_id: event.flight_watch_events
    options:
      event_type:
        - live_activity_ready
actions:
  - variables:
      activity: "{{ trigger.to_state.attributes.activity }}"
  - action: notify.mobile_app_your_phone
    data:
      title: "{{ activity.title }}"
      message: "{{ activity.message }}"
      data: "{{ activity.data }}"
```

While the flight is waiting to depart, the Live Activity shows **Waiting for takeoff** or **Delayed** and counts down to the estimated departure, using the scheduled departure when no estimate is available. If Flightradar24 withdraws a delay without giving a new estimate, the countdown returns to the scheduled departure. When Flightradar24 reports **Left gate** or **Taxiing**, the activity shows that status and clears the departure countdown. [Home Assistant Companion timers](https://companion.home-assistant.io/docs/notifications/live-activities/#add-a-progress-bar-and-timer)

For later updates, select `scheduled`, `delay_changed`, `left_gate`, `taxiing`, `takeoff`, `eta_changed`, `landing`, `at_gate`, and `canceled` on the same event entity. The `eta_changed` event updates the arrival estimate and progress bar while the flight is airborne. These events carry the same payload. Use the filter in the table to update only flights started in your chosen mode. For example, the manual-only condition is `{{ trigger.to_state.attributes.activity_manual_start_sent }}`. Each occurrence uses the stable `flight-watch-<saved-id>` tag. To end the activity two hours after completion, use either `landing` or `at_gate` as your completion trigger and send `message: clear_notification` to the same phone after a two-hour delay. Set the notify action's nested `data.tag` to `{{ trigger.to_state.attributes.activity.data.tag }}`. [Home Assistant Companion Live Activities](https://companion.home-assistant.io/docs/notifications/live-activities/#ending)

## Migrate from `todo.flights`

1. Call `flight_tracker.import_todo` with your Flight Watch `config_entry_id` and `source: todo.flights`. Use a response variable to see how many entries imported, how many were duplicates, and which were skipped.
2. Check the copied titles, dates, airports, and completion status in **Flight List** with **All flights** selected. The import uses the source item's UID to prevent duplicates. It reads JSON descriptions with `flight_number`, `departure_date`, optional `origin`, `destination`, and `title`. It also accepts common legacy field names, a to-do due date, or a flight number and ISO date in the summary. Add any skipped rows manually. Provider IDs are resolved again, and the original to-do list stays available.
3. Build the new dashboard separately. Compare with polling disabled, or test the two integrations in sequence to avoid duplicate provider requests. At cutover, pause overlapping legacy polling and update any automations you want to move. To roll back, disable Flight Watch and return to the existing to-do list and dashboard.

## Development

The tests boot Home Assistant Core 2026.12.1 with a temporary config and use synthetic provider responses. Run them from the repository root using Python 3.14.

```sh
python -m pip install homeassistant==2026.12.1 home-assistant-frontend==20261125.5 FlightRadarAPI==1.6.1 ical==14.3.1
python -m unittest discover -s tests -v
```

The mobile browser test uses Playwright and Leaflet. Set `CHROME_PATH` to a local Chrome executable and, optionally, `UPSTREAM_CARD_PATH` to the original v2.8.0 card to run the coexistence check too.

```sh
npm install --prefix /tmp/flight-watch-tests playwright-core leaflet@1.9.4
NODE_PATH=/tmp/flight-watch-tests/node_modules node tests/frontend.cjs
```

## Credits and license

Flight Watch includes an adapted **Flightradar24 Tracking Card** from AlexandrErohin's [Home Assistant Flightradar24 integration v2.8.0](https://github.com/AlexandrErohin/home-assistant-flightradar24/tree/v2.8.0). The original card's [MIT notice](custom_components/flight_tracker/frontend/LICENSE) is included alongside its source. Flight Watch is released under the [MIT License](LICENSE). Provider data and basemap tiles are subject to their respective terms.
