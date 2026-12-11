import "./flight-watch-tracking-card.js?v=0.1.1-beta03";

const DOMAIN = "flight_tracker";
const DASHBOARD = "sensor.flight_watch_dashboard";
const LIST_TYPE = "flight-watch-saved";
const LIST_DEFAULTS = { filter: "all", date_filter: "all", show_add_flight: true, show_refresh_data: false };
const DAY_MS = 86_400_000;
const MIN_HEIGHT = 160;
const FIELDS = [
  ["flight_number", "Flight number", "text", true],
  ["departure_date", "Departure date", "date", true],
  ["origin", "Origin airport", "text", false, 4],
  ["destination", "Destination airport", "text", false, 4],
  ["title", "Name", "text", false, 100],
  ["tags", "Tags (one per line)", "textarea", false],
];
const FILTERS = [
  { value: "all", label: "All flights" },
  { value: "current", label: "Current flights" },
  { value: "future", label: "Future flights" },
  { value: "past", label: "Past flights" },
];
const DATE_FILTERS = [
  { value: "all", label: "Any departure date" },
  { value: "today", label: "Today" },
  { value: "next_7_days", label: "Next 7 days" },
  { value: "next_30_days", label: "Next 30 days" },
  { value: "past_7_days", label: "Past 7 days" },
  { value: "past_30_days", label: "Past 30 days" },
  { value: "custom", label: "Custom date range" },
];
const DATE_WINDOWS = { today: [0, 0], next_7_days: [0, 6], next_30_days: [0, 29], past_7_days: [-6, 0], past_30_days: [-29, 0] };
const PHASES = {
  unknown: "Awaiting flight data", scheduled: "Scheduled", delayed: "Delayed",
  left_gate: "Left gate", taxiing: "Taxiing", in_flight: "In flight", landed: "Landed", at_gate: "At gate",
  canceled: "Canceled", completed: "Completed",
};

function element(tag, value, className) {
  const node = document.createElement(tag);
  if (value) node.textContent = value;
  if (className) node.className = className;
  return node;
}

function button(label, onClick, className) {
  const node = element("button", label, className);
  node.type = "button";
  node.onclick = onClick;
  return node;
}

class FlightWatchList extends HTMLElement {
  static getConfigForm() {
    return {
      schema: [
        { name: "entity", required: true, selector: { entity: { filter: [{ domain: "sensor", integration: DOMAIN }] } } },
        { name: "title", selector: { text: {} } },
        { name: "filter", default: LIST_DEFAULTS.filter, selector: { select: { options: FILTERS, mode: "dropdown" } } },
        { name: "tag", selector: { text: {} } },
        { name: "date_filter", default: LIST_DEFAULTS.date_filter, selector: { select: { options: DATE_FILTERS, mode: "dropdown" } } },
        { name: "date_from", selector: { date: {} }, visible: { field: "date_filter", value: "custom" } },
        { name: "date_to", selector: { date: {} }, visible: { field: "date_filter", value: "custom" } },
        { name: "height", selector: { number: { min: MIN_HEIGHT, mode: "box", unit_of_measurement: "px" } } },
        { name: "show_add_flight", default: LIST_DEFAULTS.show_add_flight, selector: { boolean: {} } },
        { name: "show_refresh_data", default: LIST_DEFAULTS.show_refresh_data, selector: { boolean: {} } },
      ],
      computeLabel: ({ name }) => ({
        entity: "Flight Watch dashboard sensor", title: "Card title", filter: "Show flights",
        tag: "Flight tag", date_filter: "Departure date", date_from: "From date", date_to: "Through date",
        height: "Card height",
        show_add_flight: "Show Add flight button", show_refresh_data: "Show Refresh data button",
      })[name],
      computeHelper: ({ name }) => ({ tag: "Leave blank to show all tags.", height: "Leave blank for automatic height." })[name],
    };
  }

  static getStubConfig(hass) {
    return {
      entity: Object.keys(hass?.states || {}).find(
        (id) => id.startsWith("sensor.") && Array.isArray(hass.states[id].attributes.saved)
          && hass.states[id].attributes.config_entry_id,
      ) || DASHBOARD,
      ...LIST_DEFAULTS,
    };
  }

  getCardSize() { return this.config?.height ? Math.ceil(this.config.height / 50) : 4; }

  getGridOptions() { return { columns: 12, min_columns: 6, max_columns: 12, rows: "auto", min_rows: 3 }; }

  setConfig(config) {
    const height = config.height === "auto" || config.height === "" ? undefined : config.height;
    if (height != null && (!Number.isFinite(height) || height < MIN_HEIGHT)) {
      throw new Error(`Card height must be auto or at least ${MIN_HEIGHT} px.`);
    }
    const options = { entity: DASHBOARD, ...LIST_DEFAULTS, ...config, height };
    if (this.rows && ["entity", "filter", "tag", "date_filter", "date_from", "date_to"].some(
      (key) => options[key] !== this.config[key],
    )) this.rows.scrollTop = 0;
    this.config = options;
    this.render();
  }

  set hass(value) {
    this.context = value;
    const state = this.state;
    if (state === this.lastState) return;
    this.lastState = state;
    this.render();
  }

  get state() { return this.context?.states[this.config?.entity]; }
  get attributes() { return this.state?.attributes || {}; }

  connectedCallback() {
    this.render();
    this.timer = setInterval(() => {
      if (this.relativeFilterDay() !== this.filterDay) this.render();
      else this.updateArrivalTimes();
    }, 60_000);
  }

  disconnectedCallback() {
    clearInterval(this.timer);
  }

  relativeFilterDay() {
    if (!Object.hasOwn(DATE_WINDOWS, this.config?.date_filter)) return undefined;
    const date = new Intl.DateTimeFormat("en", {
      timeZone: this.attributes.time_zone, year: "numeric", month: "numeric", day: "numeric",
    });
    const parts = Object.fromEntries(date.formatToParts(new Date()).map(({ type, value }) => [type, value]));
    return Date.UTC(parts.year, parts.month - 1, parts.day);
  }

  mount() {
    const root = this.attachShadow({ mode: "open" });
    const style = element("style", `
      :host { display: block; min-width: 0; min-height: 0; }
      :host([section-height]) { height: 100%; }
      ha-card { display: flex; flex-direction: column; box-sizing: border-box; padding: 16px; overflow-wrap: anywhere; }
      h2, h3, p { margin: 0; }
      h2 { font-size: 1.25rem; font-weight: 600; }
      h3 { font-size: 1rem; }
      header, .actions, .header-actions {
        display: flex; flex-wrap: wrap; align-items: center; gap: 8px;
      }
      header { justify-content: space-between; }
      .rows { margin-top: 12px; container: flight-rows / inline-size; }
      .fixed-height .rows { min-height: 0; overflow: auto; overscroll-behavior: contain; }
      .rows:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
      article { display: grid; gap: 6px; padding: 12px 0; border-top: 1px solid var(--divider-color); }
      .summary { display: grid; grid-template-columns: minmax(0, 1fr) auto; align-items: center; gap: 12px; }
      .flight-status { display: flex; flex-wrap: wrap; align-items: center; gap: 4px 8px; margin-top: 4px; }
      .status-pill {
        border-radius: 999px; padding: 2px 8px; font-size: .875rem; font-weight: 600;
        color: #244268; background: #dfecff;
      }
      .status-pill[data-phase="delayed"] { color: #653a00; background: #ffdfa6; }
      .status-pill[data-phase="landed"] { color: #1b5232; background: #d4f2df; }
      .flight-details { display: grid; gap: 6px; }
      .flight-details[hidden] { display: none; }
      .details { color: var(--secondary-text-color); }
      .notice { margin-top: 8px; }
      .notice:empty { display: none; }
      button, input, textarea { font: inherit; }
      button {
        border: 1px solid var(--divider-color); border-radius: 8px; min-height: 44px;
        background: transparent; color: var(--primary-text-color); padding: 6px 12px; cursor: pointer;
      }
      button.primary { background: var(--primary-color); color: var(--text-primary-color); }
      .flight-actions { display: flex; gap: 8px; }
      .flight-actions .action-delete { margin-inline-end: auto; }
      .flight-actions button {
        display: inline-flex; align-items: center; gap: 6px;
        background: color-mix(in srgb, var(--action-color) var(--action-tint, 12%), transparent);
        border-color: color-mix(in srgb, var(--action-color) 40%, var(--divider-color, transparent));
      }
      .flight-actions ha-icon {
        --mdc-icon-size: 18px; flex-shrink: 0;
        color: color-mix(in srgb, var(--action-color) 70%, var(--primary-text-color, currentColor));
      }
      @container flight-rows (width < 28em) {
        .flight-actions { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); }
        .flight-actions button { min-width: 0; justify-content: center; }
        .flight-actions .action-delete { margin-inline-end: 0; }
        .flight-actions .action-info:nth-child(3) { grid-column: 1 / -1; }
      }
      @container flight-rows (width < 15em) {
        .flight-actions { grid-template-columns: minmax(0, 1fr); }
      }
      .action-info { --action-color: var(--info-color, #039be5); --action-tint: 22%; }
      .action-edit { --action-color: var(--secondary-text-color, #727272); }
      .action-delete { --action-color: var(--error-color, #db4437); }
      .action-track { --action-color: var(--success-color, #43a047); }
      .action-stop { --action-color: var(--warning-color, #ffa600); }
      button[hidden], .header-actions[hidden] { display: none; }
      button:disabled { opacity: .65; cursor: default; }
      button:focus-visible, input:focus-visible, textarea:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
      dialog {
        color: var(--primary-text-color); background: var(--card-background-color);
        border: 1px solid var(--divider-color); border-radius: 12px; width: min(360px, 82vw);
        box-sizing: border-box; padding: 18px;
      }
      dialog::backdrop { background: #0008; }
      form { display: grid; gap: 12px; }
      label { display: grid; gap: 4px; }
      input, textarea {
        color: var(--primary-text-color); background: var(--card-background-color);
        border: 1px solid var(--divider-color); border-radius: 6px; padding: 8px;
        min-height: 44px; box-sizing: border-box; width: 100%;
      }
    `);
    const card = this.card = element("ha-card");
    const header = element("header");
    this.heading = element("h2");
    this.headerActions = element("div", "", "header-actions");
    this.addButton = button("Add flight", () => this.openEditor(), "primary");
    this.refreshButton = button("Refresh data", () => this.refresh(), "primary");
    this.headerActions.append(this.addButton, this.refreshButton);
    header.append(this.heading, this.headerActions);
    this.notice = element("p", "", "notice");
    this.notice.setAttribute("role", "status");
    this.rows = element("div", "", "rows");
    this.rows.setAttribute("role", "region");
    this.rows.setAttribute("aria-label", "Flights");
    this.dialog = element("dialog");
    this.dialog.setAttribute("aria-labelledby", "dialog-heading");
    card.append(header, this.notice, this.rows);
    root.append(style, card, this.dialog);
  }

  render() {
    if (!this.config || !this.context) return;
    if (!this.shadowRoot) this.mount();
    const values = this.attributes.saved;
    const { filter, tag, date_filter, date_from, date_to, height, grid_options, show_add_flight, show_refresh_data } = this.config;
    this.filterDay = this.relativeFilterDay();
    let from, through;
    if (this.filterDay !== undefined) {
      [from, through] = DATE_WINDOWS[date_filter].map((days) => new Date(this.filterDay + days * DAY_MS).toISOString().slice(0, 10));
    } else if (date_filter === "custom") {
      from = date_from;
      through = date_to;
    }
    const matchTag = tag?.trim().toLowerCase();
    const rows = Array.isArray(values) ? values.filter((flight) => (
      (filter === "all" || flight.period === filter)
      && (!matchTag || flight.tags?.some((value) => value.toLowerCase() === matchTag))
      && (!from || flight.departure_date >= from) && (!through || flight.departure_date <= through)
    )) : null;
    const sectionHeight = Number.isFinite(grid_options?.rows) && grid_options.rows > 0;
    this.toggleAttribute("section-height", sectionHeight);
    this.card.style.height = sectionHeight ? "100%" : height ? `${height}px` : "";
    this.card.classList.toggle("fixed-height", sectionHeight || Boolean(height));
    this.rows.tabIndex = sectionHeight || height ? 0 : -1;
    this.heading.textContent = this.config.title || "Flight List";
    this.addButton.hidden = !show_add_flight;
    this.refreshButton.hidden = !show_refresh_data;
    this.headerActions.hidden = this.addButton.hidden && this.refreshButton.hidden;
    this.addButton.disabled = this.refreshButton.disabled = this.busy || !this.attributes.config_entry_id;
    const focus = this.shadowRoot.activeElement?.dataset.focus;
    const content = Array.isArray(rows) && rows.length
      ? rows.map((flight) => this.row(flight))
      : [element("p", !Array.isArray(rows) ? "Select the Flight Watch dashboard sensor."
        : matchTag || from || through ? "No flights match these filters."
        : filter === "current" ? "No active flights. Use Track now on a saved flight."
          : filter === "all" ? "No saved flights yet." : `No ${filter} flights.`)];
    const scrollTop = this.rows.scrollTop;
    this.rows.replaceChildren(...content);
    this.rows.scrollTop = scrollTop;
    this.updateArrivalTimes();
    if (focus) {
      Array.from(this.rows.querySelectorAll("button")).find((node) => node.dataset.focus === focus)?.focus({ preventScroll: true });
    }
  }

  row(flight) {
    const article = element("article");
    const title = flight.title ? `${flight.title} · ${flight.flight_number}` : flight.flight_number;
    const origin = flight.resolved_origin?.iata || flight.resolved_origin?.icao || flight.origin;
    const destination = flight.resolved_destination?.iata || flight.resolved_destination?.icao || flight.destination;
    const current = flight.period === "current";
    const status = PHASES[flight.phase] || flight.phase;
    const summary = element("div");
    summary.append(element("h3", title), element("p", [
      flight.departure_date,
      origin || destination ? `${origin || "?"} → ${destination || "?"}` : "",
      current ? "" : status,
      flight.resume_at_lead_time ? "Tracking paused until lead time" : flight.tracking_paused ? "Tracking paused" : "",
    ].filter(Boolean).join(" · "), "details"));
    if (current) {
      const pill = element("span", status, "status-pill");
      pill.dataset.phase = flight.phase;
      const statusLine = element("div", "", "flight-status");
      const arrival = flight.actual_arrival || flight.estimated_arrival || flight.scheduled_arrival;
      const label = flight.actual_arrival ? "Landed" : flight.estimated_arrival ? "ETA" : "Scheduled arrival";
      const timing = element("span", arrival ? `${label} ` : "ETA unavailable", "details");
      if (arrival) {
        const time = element("time");
        time.dateTime = arrival;
        timing.append(time);
      }
      statusLine.append(pill, timing);
      summary.append(statusLine);
    }
    const details = element("div", "", "flight-details");
    const expanded = this.expandedFlightId === flight.id;
    const toggle = button(expanded ? "Hide details" : "Details", () => {
      this.expandedFlightId = expanded ? null : flight.id;
      this.render();
    });
    toggle.dataset.focus = `${flight.id}:disclosure`;
    toggle.setAttribute("aria-expanded", String(expanded));
    toggle.setAttribute("aria-label", `${expanded ? "Hide details for" : "Details for"} ${title}`);
    details.id = `flight-details-${flight.id}`;
    toggle.setAttribute("aria-controls", details.id);
    const row = element("div", "", "summary");
    row.append(summary, toggle);
    article.append(row, details);
    if (!expanded) {
      details.hidden = true;
      return article;
    }
    if (flight.lookup === "ambiguous") {
      details.append(element("p", "Multiple legs matched. Edit this flight and enter its departure airport."));
    }
    for (const [leg, labels] of [
      ["departure", ["Departed", "ETD", "Scheduled departure"]],
      ["arrival", ["Landed", "ETA", "Scheduled arrival"]],
    ]) {
      const kinds = ["actual", "estimated", "scheduled"];
      const kind = kinds.find((value) => flight[`${value}_${leg}`]);
      if (kind) details.append(element("p", `${labels[kinds.indexOf(kind)]} ${this.dateTime(flight[`${kind}_${leg}`])}`));
    }
    if (flight.delay_minutes > 0) details.append(element("p", `${flight.delay_minutes} min late`));
    if (flight.tags?.length) details.append(element("p", `Tags · ${flight.tags.join(", ")}`, "details"));
    const problems = Object.entries(flight.source_health || {})
      .filter(([, value]) => value.error)
      .map(([source, value]) => `${source}: ${value.error}`);
    const freshness = flight.last_successful_update ? `Updated ${this.dateTime(flight.last_successful_update)}` : "Waiting for provider data";
    details.append(element("p", [freshness, ...problems].join(" · "), "details"));
    if (current && flight.position_availability !== "available") {
      details.append(element("p", flight.position_availability === "stale"
        ? `Position stale since last fix at ${this.dateTime(flight.position_observed_at)}.`
        : "Waiting for a confirmed aircraft position.", "details"));
    }
    if (!flight.entity_id) return article;
    const actions = element("div", "", "flight-actions");
    const action = (text, kind, iconName, handler) => {
      const control = button(text, handler, `action-${kind}`);
      const icon = element("ha-icon");
      icon.setAttribute("icon", `mdi:${iconName}`);
      icon.setAttribute("aria-hidden", "true");
      control.prepend(icon);
      control.dataset.focus = `${flight.id}:${text}`;
      control.setAttribute("aria-label", `${text} ${title}`);
      control.disabled = Boolean(this.busy) && text !== "Entity info";
      return control;
    };
    actions.append(
      action("Edit", "edit", "pencil-outline", () => this.openEditor(flight)),
      action("Delete", "delete", "trash-can-outline", () => this.confirmDeletion(flight)),
    );
    if (current) {
      actions.append(action("Stop tracking", "stop", "pause-circle-outline", () => this.stopTracking(flight)));
    } else if (flight.tracking_paused || !["landed", "at_gate", "canceled", "completed"].includes(flight.phase)) {
      actions.append(action("Track now", "track", "play-circle-outline", () => this.track(flight)));
    }
    actions.append(action("Entity info", "info", "information-outline", () => this.dispatchEvent(new CustomEvent("hass-more-info", {
      bubbles: true, composed: true, detail: { entityId: flight.entity_id },
    }))));
    details.append(actions);
    return article;
  }

  updateArrivalTimes() {
    const times = this.rows?.querySelectorAll("time");
    if (!times?.length) return;
    const now = Date.now();
    const format = new Intl.RelativeTimeFormat(this.context.locale?.language, { numeric: "auto" });
    for (const time of times) {
      const minutes = (Date.parse(time.dateTime) - now) / 60_000;
      const relative = Math.abs(minutes) < 60
        ? format.format(Math.round(minutes), "minute")
        : format.format(Math.round(minutes / 60), "hour");
      time.textContent = `${this.dateTime(time.dateTime)} (${relative})`;
    }
  }

  dateTime(value) {
    return new Intl.DateTimeFormat(this.context.locale?.language, {
      month: "short", day: "numeric", hour: "numeric", minute: "2-digit",
      timeZone: this.attributes.time_zone, timeZoneName: "short",
    }).format(new Date(value));
  }

  target(flight) { return { entity_id: flight.entity_id }; }

  call(action, data = {}, target, response = false) {
    if (response) {
      return this.context.callWS({
        type: "call_service", domain: DOMAIN, service: action, service_data: data, target,
        return_response: true,
      });
    }
    return this.context.callService(DOMAIN, action, data, target);
  }

  async run(operation, errorNode = this.notice) {
    if (this.busy) return;
    this.busy = true;
    this.render();
    errorNode.textContent = "Working…";
    try {
      errorNode.textContent = (await operation()) || "";
    } catch (error) {
      errorNode.textContent = error.message || String(error);
    } finally {
      this.busy = false;
      this.render();
    }
  }

  refresh() {
    return this.run(async () => {
      const { response } = await this.call("refresh_data", { config_entry_id: this.attributes.config_entry_id }, undefined, true);
      const outcomes = Object.values(response.flights);
      const cooling = outcomes.filter((status) => status === "cooldown").length;
      const errors = outcomes.filter((status) => status === "provider_error").length;
      const paused = outcomes.filter((status) => status === "paused").length;
      if (!outcomes.length) return "No saved flights to refresh.";
      const parts = [];
      if (outcomes.includes("refreshed")) parts.push("Data refreshed.");
      if (cooling) parts.push(`${cooling} cooling down.`);
      if (errors) parts.push(`${errors} provider errors.`);
      if (paused) parts.push(`${paused} with tracking paused.`);
      if (outcomes.includes("provider_disabled")) parts.push("Provider polling is disabled.");
      return parts.join(" ") || "No flights due for a provider request.";
    });
  }

  track(flight) {
    return this.run(async () => {
      const { response } = await this.call("track_now", {}, this.target(flight), true);
      return {
        refreshed: "Tracking requested.", cooldown: "Tracking requested. Provider refresh is cooling down.",
        provider_error: "Tracking requested. The provider is temporarily unavailable.",
        provider_disabled: "Tracking requested. Provider polling is disabled.",
        outside_window: "Tracking requested. This flight is outside the schedule lookup window.",
        already_tracking: "This flight is already being tracked.",
        awaiting_flight_data: "Tracking can start when near-term departure or live data is available.",
        unavailable: "The flight changed before tracking could start.",
        landed: "This flight has already landed.", complete: "This flight is complete.",
        paused: "Tracking is paused.",
      }[response.status];
    });
  }

  stopTracking(flight) {
    return this.run(async () => {
      await this.call("stop_tracking", {}, this.target(flight));
      return "Tracking paused. Use Track now to resume.";
    });
  }

  form(title, submitText, submit) {
    const form = element("form");
    const heading = element("h2", title);
    heading.id = "dialog-heading";
    const error = element("p", "", "notice");
    error.setAttribute("role", "status");
    const actions = element("div", "", "actions");
    const confirm = button(submitText, null, "primary");
    confirm.type = "submit";
    actions.append(button("Cancel", () => this.dialog.close()), confirm);
    form.append(heading, error, actions);
    form.onsubmit = (event) => {
      event.preventDefault();
      confirm.disabled = true;
      void this.run(async () => {
        await submit(new FormData(form));
        this.dialog.close();
      }, error).finally(() => { confirm.disabled = false; });
    };
    this.dialog.replaceChildren(form);
    return { form, error };
  }

  openEditor(flight) {
    const { form, error } = this.form(flight ? "Edit flight" : "Add flight", "Save", (data) => {
      const values = Object.fromEntries(data);
      values.tags = values.tags.split("\n");
      if (flight) return this.call("update_flight", values, this.target(flight));
      return this.call("add_flight", { ...values, config_entry_id: this.attributes.config_entry_id });
    });
    for (const [name, label, type, required, max] of FIELDS) {
      const wrapper = element("label", label);
      const input = element(type === "textarea" ? "textarea" : "input");
      if (type !== "textarea") input.type = type;
      input.name = name;
      input.required = required;
      input.value = name === "tags" ? (flight?.tags || []).join("\n") : flight?.[name] || "";
      if (max) input.maxLength = max;
      if (name === "flight_number" || max === 4) input.autocapitalize = "characters";
      wrapper.append(input);
      form.insertBefore(wrapper, error);
    }
    this.dialog.showModal();
  }

  confirmDeletion(flight) {
    const { form, error } = this.form("Delete flight?", "Delete", () => this.call("remove_flight", {}, this.target(flight)));
    form.insertBefore(element("p", `${flight.title || flight.flight_number} · ${flight.departure_date}`), error);
    this.dialog.showModal();
  }
}

if (!customElements.get(LIST_TYPE)) {
  customElements.define(LIST_TYPE, FlightWatchList);
  window.customCards ??= [];
  window.customCards.push({
    type: LIST_TYPE, name: "Flight List", description: "Choose which flights and header buttons to show.", preview: true,
  });
}
