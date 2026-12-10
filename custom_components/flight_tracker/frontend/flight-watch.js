import "./flight-watch-tracking-card.js?v=0.1.0";

const DOMAIN = "flight_tracker";
const DASHBOARD = "sensor.flight_watch_dashboard";
const FIELDS = [
  ["flight_number", "Flight number", "text", true],
  ["departure_date", "Departure date", "date", true],
  ["origin", "Origin airport", "text", false, 4],
  ["destination", "Destination airport", "text", false, 4],
  ["title", "Title", "text", false, 100],
];
const PHASES = {
  unknown: "Awaiting flight data", scheduled: "Scheduled", delayed: "Delayed",
  taxiing: "Taxiing", in_flight: "In flight", landed: "Landed", at_gate: "At gate",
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
  static getStubConfig(hass) {
    return {
      entity: Object.keys(hass?.states || {}).find(
        (id) => id.startsWith("sensor.") && Array.isArray(hass.states[id].attributes.saved)
          && hass.states[id].attributes.config_entry_id,
      ) || DASHBOARD,
    };
  }

  getCardSize() { return 4; }

  setConfig(config) {
    this.config = { entity: DASHBOARD, ...config };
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
  }

  mount() {
    const root = this.attachShadow({ mode: "open" });
    const style = element("style", `
      :host { display: block; }
      ha-card { display: block; padding: 16px; overflow-wrap: anywhere; }
      h2, h3, p { margin: 0; }
      h2 { font-size: 1.25rem; font-weight: 600; }
      h3 { font-size: 1rem; }
      header, .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
      header { justify-content: space-between; }
      .rows { margin-top: 12px; }
      article { display: grid; gap: 6px; padding: 12px 0; border-top: 1px solid var(--divider-color); }
      .details { color: var(--secondary-text-color); }
      .notice { margin-top: 8px; }
      .notice:empty { display: none; }
      button, input { font: inherit; }
      button {
        border: 1px solid var(--divider-color); border-radius: 8px; min-height: 44px;
        background: transparent; color: var(--primary-text-color); padding: 6px 12px; cursor: pointer;
      }
      button.primary { background: var(--primary-color); color: var(--text-primary-color); }
      button:disabled { opacity: .65; cursor: default; }
      button:focus-visible, input:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
      dialog {
        color: var(--primary-text-color); background: var(--card-background-color);
        border: 1px solid var(--divider-color); border-radius: 12px; width: min(360px, 82vw);
        box-sizing: border-box; padding: 18px;
      }
      dialog::backdrop { background: #0008; }
      form { display: grid; gap: 12px; }
      label { display: grid; gap: 4px; }
      input {
        color: var(--primary-text-color); background: var(--card-background-color);
        border: 1px solid var(--divider-color); border-radius: 6px; padding: 8px;
        min-height: 44px; box-sizing: border-box; width: 100%;
      }
    `);
    const card = element("ha-card");
    this.header = element("header");
    this.heading = element("h2", this.headingText);
    this.headerButton = this.isActive
      ? button("Refresh data", () => this.refresh(), "primary")
      : button("Add flight", () => this.openEditor(), "primary");
    this.header.append(this.heading, this.headerButton);
    this.notice = element("p", "", "notice");
    this.notice.setAttribute("role", "status");
    this.rows = element("div", "", "rows");
    this.dialog = element("dialog");
    this.dialog.setAttribute("aria-labelledby", "dialog-heading");
    card.append(this.header, this.notice, this.rows);
    root.append(style, card, this.dialog);
  }

  render() {
    if (!this.config || !this.context) return;
    if (!this.shadowRoot) this.mount();
    const key = this.isActive ? "active" : "saved";
    const values = this.attributes[key];
    this.heading.textContent = this.config.title || this.headingText;
    this.headerButton.disabled = this.busy || !this.attributes.config_entry_id;
    const focus = this.shadowRoot.activeElement?.dataset.focus;
    const content = Array.isArray(values) && values.length
      ? values.map((flight) => this.row(flight))
      : [element("p", !Array.isArray(values) ? "Select the Flight Watch dashboard sensor."
        : this.isActive ? "No active flights. Use Track now on a saved flight." : "No saved flights yet.")];
    this.rows.replaceChildren(...content);
    if (focus) {
      Array.from(this.rows.querySelectorAll("button")).find((node) => node.dataset.focus === focus)?.focus();
    }
  }

  row(flight) {
    const article = element("article");
    const title = flight.title ? `${flight.title} · ${flight.flight_number}` : flight.flight_number;
    const origin = flight.resolved_origin?.iata || flight.resolved_origin?.icao || flight.origin;
    const destination = flight.resolved_destination?.iata || flight.resolved_destination?.icao || flight.destination;
    article.append(element("h3", title), element("p", [
      flight.departure_date,
      origin || destination ? `${origin || "?"} → ${destination || "?"}` : "",
      PHASES[flight.phase] || flight.phase,
    ].filter(Boolean).join(" · "), "details"));
    if (flight.lookup === "ambiguous") {
      article.append(element("p", "Multiple legs matched. Edit this flight and enter its departure airport."));
    }
    if (this.isActive) {
      for (const [leg, labels] of [
        ["departure", ["Departed", "ETD", "Scheduled departure"]],
        ["arrival", ["Landed", "ETA", "Scheduled arrival"]],
      ]) {
        const kinds = ["actual", "estimated", "scheduled"];
        const kind = kinds.find((value) => flight[`${value}_${leg}`]);
        if (kind) article.append(element("p", `${labels[kinds.indexOf(kind)]} ${this.dateTime(flight[`${kind}_${leg}`])}`));
      }
      if (flight.delay_minutes > 0) article.append(element("p", `${flight.delay_minutes} min late`));
      const problems = Object.entries(flight.source_health || {})
        .filter(([, value]) => value.error)
        .map(([source, value]) => `${source}: ${value.error}`);
      const freshness = flight.last_successful_update ? `Updated ${this.dateTime(flight.last_successful_update)}` : "Waiting for provider data";
      article.append(element("p", [freshness, ...problems].join(" · "), "details"));
      if (flight.position_availability !== "available") {
        article.append(element("p", flight.position_availability === "stale"
          ? `Position stale since last fix at ${this.dateTime(flight.position_observed_at)}.`
          : "Waiting for a confirmed aircraft position.", "details"));
      }
    }
    if (!flight.entity_id) return article;
    const actions = element("div", "", "actions");
    const addAction = (text, handler) => {
      const control = button(text, handler);
      control.dataset.focus = `${flight.id}:${text}`;
      control.setAttribute("aria-label", `${text} ${title}`);
      control.disabled = Boolean(this.busy) && text !== "Details";
      actions.append(control);
    };
    addAction("Details", () => this.dispatchEvent(new CustomEvent("hass-more-info", {
      bubbles: true, composed: true, detail: { entityId: flight.entity_id },
    })));
    if (!this.isActive) {
      if (!["at_gate", "canceled", "completed"].includes(flight.phase)) {
        addAction("Track now", () => this.track(flight));
      }
      addAction("Edit", () => this.openEditor(flight));
      addAction("Remove", () => this.confirmRemoval(flight));
    }
    article.append(actions);
    return article;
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
      if (!outcomes.length) return "No saved flights to refresh.";
      const parts = [];
      if (outcomes.includes("refreshed")) parts.push("Data refreshed.");
      if (cooling) parts.push(`${cooling} cooling down.`);
      if (errors) parts.push(`${errors} provider errors.`);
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
        landed: "This flight has already landed.", complete: "This flight is complete.",
      }[response.status];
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
      if (flight) return this.call("update_flight", values, this.target(flight));
      return this.call("add_flight", { ...values, config_entry_id: this.attributes.config_entry_id });
    });
    for (const [name, label, type, required, max] of FIELDS) {
      const wrapper = element("label", label);
      const input = element("input");
      input.type = type;
      input.name = name;
      input.required = required;
      input.value = flight?.[name] || "";
      if (max) input.maxLength = max;
      if (name === "flight_number" || max === 4) input.autocapitalize = "characters";
      wrapper.append(input);
      form.insertBefore(wrapper, error);
    }
    this.dialog.showModal();
  }

  confirmRemoval(flight) {
    const { form, error } = this.form("Remove flight?", "Remove", () => this.call("remove_flight", {}, this.target(flight)));
    form.insertBefore(element("p", `${flight.title || flight.flight_number} · ${flight.departure_date}`), error);
    this.dialog.showModal();
  }
}

class SavedFlights extends FlightWatchList {
  headingText = "Saved Flights";
  isActive = false;
}

class ActiveFlights extends FlightWatchList {
  headingText = "Active Flights";
  isActive = true;
}

for (const [type, name, card, description] of [
  ["flight-watch-saved", "Saved Flights", SavedFlights, "View and edit your saved flight occurrences."],
  ["flight-watch-active", "Active Flights", ActiveFlights, "View current times, delays, and position availability."],
]) {
  if (!customElements.get(type)) {
    customElements.define(type, card);
    window.customCards ??= [];
    window.customCards.push({ type, name, description, preview: true });
  }
}
