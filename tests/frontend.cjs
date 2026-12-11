const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("playwright-core");

const frontend = path.resolve(__dirname, "../custom_components/flight_tracker/frontend");
const entry = "sensor.flight_watch_dashboard";

async function render(browser, upstreamPath) {
  const page = await browser.newPage({ viewport: { width: 390, height: 844 } });
  const errors = [];
  page.on("pageerror", (error) => errors.push(error.message));
  try {
    await page.clock.install({ time: new Date("2026-12-17T09:45:00Z") });
    await page.route("http://flight-watch.test/**", async (route) => {
      const pathname = new URL(route.request().url()).pathname;
      const files = {
        "/flight-watch.js": path.join(frontend, "flight-watch.js"),
        "/flight-watch-tracking-card.js": path.join(frontend, "flight-watch-tracking-card.js"),
        "/upstream.js": upstreamPath,
      };
      if (files[pathname]) {
        await route.fulfill({ path: files[pathname], contentType: "text/javascript" });
      } else {
        const upstream = upstreamPath ? '<script type="module" src="/upstream.js"></script>' : "";
        await route.fulfill({
          contentType: "text/html",
          body: `<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
          ${upstream}<script type="module" src="/flight-watch.js"></script>`,
        });
      }
    });
    await page.route("https://unpkg.com/leaflet@1.9.4/dist/*", async (route) => {
      const filename = new URL(route.request().url()).pathname.split("/").pop();
      await route.fulfill({
        path: require.resolve(`leaflet/dist/${filename}`),
        contentType: filename.endsWith(".js") ? "text/javascript" : "text/css",
      });
    });
    await page.route("https://tile.openstreetmap.org/**", (route) => route.fulfill({
      contentType: "image/png",
      body: Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l1EAAAAASUVORK5CYII=", "base64"),
    }));
    await page.goto("http://flight-watch.test/");
    await page.evaluate(async ({ entry, coexist }) => {
      const tags = ["flight-watch-saved", "flight-watch-tracking-card"];
      await Promise.all(tags.map((tag) => customElements.whenDefined(tag)));
      if (coexist && !customElements.get("flightradar24-tracking-card")) throw Error("Upstream card failed to load");
      window.calls = [];
      const row = {
        flight_number: "UA735", phase: "delayed", id: "saved-1", entity_id: "sensor.flight_ua735",
        title: "<img src=x onerror=alert(1)>", departure_date: "2026-12-16",
        origin: "EWR", destination: "PMO", position_availability: "pending",
        estimated_departure: "2026-12-17T02:55:00+00:00", estimated_arrival: "2026-12-17T10:15:00+00:00",
        delay_minutes: 10, period: "current",
      };
      window.attributes = {
        config_entry_id: "test-entry", time_zone: "America/Denver",
        saved: [row], active: [row], flights: [],
      };
      window.updateCards = () => {
        for (const tag of tags) {
          const card = document.querySelector(tag) || document.createElement(tag);
          if (!card.isConnected) {
            card.setConfig({ entity: entry, zoom_mode: "fit_route" });
            document.body.append(card);
          }
          card.hass = {
            states: { [entry]: { attributes: { ...window.attributes } } },
            locale: { language: "en" },
            callService: (...args) => { window.calls.push(args); },
            callWS: (arg) => {
              window.calls.push(arg);
              return { response: { status: "cooldown", flights: { "saved-1": "cooldown" } } };
            },
          };
        }
      };
      window.updateCards();
    }, { entry, coexist: Boolean(upstreamPath) });

    const saved = page.locator("flight-watch-saved");
    const header = saved.locator("header");
    const map = page.locator("flight-watch-tracking-card");
    assert.deepEqual(await header.getByRole("button").allTextContents(), ["Add flight"]);
    const savedRow = saved.locator("article").first();
    assert.equal(await savedRow.getByRole("button").count(), 1);
    const aligned = await savedRow.evaluate((row) => {
      const text = row.querySelector(".summary > div").getBoundingClientRect();
      const details = row.querySelector("button").getBoundingClientRect();
      return details.left >= text.right && details.top < text.bottom && details.bottom > text.top;
    });
    assert.ok(aligned);
    const status = savedRow.locator(".status-pill");
    assert.equal(await status.textContent(), "Delayed");
    assert.equal(await status.evaluate((pill) => getComputedStyle(pill).backgroundColor), "rgb(255, 223, 166)");
    await savedRow.getByText(/ETA.*3:15 AM MST.*in 30 minutes/).waitFor();
    assert.equal(await savedRow.getByText("ETD", { exact: false }).count(), 0);
    await savedRow.getByRole("button", { name: /^Details for/ }).click();
    const actions = savedRow.locator(".flight-actions");
    assert.deepEqual(await actions.getByRole("button").allTextContents(), ["Edit", "Delete", "Stop tracking", "Entity info"]);
    const actionStyles = await actions.evaluateAll((bars) => Array.from(bars[0].querySelectorAll("button"), (button) => [
      button.querySelector("ha-icon").getAttribute("icon"), getComputedStyle(button).getPropertyValue("--action-color").trim(),
    ]));
    assert.deepEqual(actionStyles, [
      ["mdi:pencil-outline", "#727272"], ["mdi:trash-can-outline", "#db4437"],
      ["mdi:pause-circle-outline", "#ffa600"], ["mdi:information-outline", "#039be5"],
    ]);
    await saved.evaluate((card) => card.style.setProperty("--info-color", "#64b5f6"));
    assert.equal(await actions.getByRole("button", { name: /Entity info/ }).evaluate(
      (button) => getComputedStyle(button).getPropertyValue("--action-color").trim(),
    ), "#64b5f6");
    for (const width of [390, 700]) {
      await page.setViewportSize({ width, height: 844 });
      assert.ok(await actions.evaluate((bar) => {
        const bounds = bar.getBoundingClientRect();
        const [edit, remove, tracking, info] = Array.from(bar.querySelectorAll("button"), (button) => button.getBoundingClientRect());
        return edit.left === bounds.left && remove.left >= edit.right
          && tracking.right <= info.left && info.right === bounds.right;
      }));
    }
    await page.setViewportSize({ width: 390, height: 844 });
    await saved.getByText("Waiting for a confirmed aircraft position.", { exact: true }).waitFor();
    await map.getByText("Waiting for a confirmed aircraft position.", { exact: true }).waitFor();
    await saved.getByText("ETD", { exact: false }).waitFor();
    await saved.evaluate((card) => card.setConfig({ ...card.config, filter: "current", show_refresh_data: true }));
    assert.deepEqual(await header.getByRole("button").allTextContents(), ["Add flight", "Refresh data"]);
    await header.getByRole("button", { name: "Refresh data" }).click();
    await saved.getByText("1 cooling down.").waitFor();
    await page.clock.fastForward(60_000);
    await saved.locator(".summary").getByText(/ETA.*3:15 AM MST.*in 29 minutes/).waitFor();

    await savedRow.getByRole("button", { name: /Stop tracking/ }).click();
    await saved.getByText("Tracking paused. Use Track now to resume.").waitFor();
    assert.deepEqual(await page.evaluate(() => window.calls.at(-1)), [
      "flight_tracker", "stop_tracking", {}, { entity_id: "sensor.flight_ua735" },
    ]);
    await page.evaluate(() => {
      const row = window.attributes.saved[0];
      Object.assign(row, { tracking_paused: true, period: "past" });
      window.attributes.active = [];
      window.updateCards();
    });
    assert.equal(await saved.locator("article").count(), 0);
    await saved.evaluate((card) => card.setConfig({ ...card.config, filter: "all" }));
    await savedRow.getByText(/Tracking paused/).waitFor();
    assert.deepEqual(await actions.getByRole("button").allTextContents(), ["Edit", "Delete", "Track now", "Entity info"]);
    const track = actions.getByRole("button", { name: /Track now/ });
    assert.equal(await track.locator("ha-icon").getAttribute("icon"), "mdi:play-circle-outline");
    assert.equal(await track.evaluate((button) => getComputedStyle(button).getPropertyValue("--action-color").trim()), "#43a047");
    await savedRow.getByRole("button", { name: /Track now/ }).click();
    await saved.getByText("Tracking requested. Provider refresh is cooling down.").waitFor();
    await saved.getByRole("button", { name: /Edit/ }).click();
    await saved.getByLabel("Name", { exact: true }).fill("Palermo");
    await saved.getByLabel("Tags (one per line)").fill("Family\nWork trip");
    await saved.getByRole("button", { name: "Save", exact: true }).click();
    const edit = await page.evaluate(() => window.calls.at(-1));
    assert.equal(edit[1], "update_flight");
    assert.equal(edit[2].title, "Palermo");
    assert.deepEqual(edit[2].tags, ["Family", "Work trip"]);

    await saved.getByRole("button", { name: "Add flight" }).click();
    await saved.getByLabel("Flight number").fill("UA123");
    await saved.getByLabel("Departure date").fill("2026-12-17");
    await saved.getByRole("button", { name: "Save", exact: true }).click();
    assert.equal((await page.evaluate(() => window.calls.at(-1)))[2].config_entry_id, "test-entry");

    const editorFields = await page.evaluate(() => {
      const card = customElements.get("flight-watch-saved");
      const schema = card.getConfigForm().schema;
      return {
        picker: window.customCards.filter(({ type }) => type.startsWith("flight-watch-")
          && type !== "flight-watch-tracking-card").map(({ name }) => name),
        filters: schema.find(({ name }) => name === "filter").selector.select.options.map((o) => o.value),
        toggles: schema.filter(({ selector }) => selector.boolean).map(({ name }) => name),
        defaults: card.getStubConfig(),
      };
    });
    assert.deepEqual(editorFields, {
      picker: ["Flight List"], filters: ["all", "current", "future", "past"],
      toggles: ["show_add_flight", "show_refresh_data"],
      defaults: { entity: entry, filter: "all", date_filter: "all", show_add_flight: true, show_refresh_data: false },
    });
    await page.evaluate(() => {
      const current = window.attributes.saved[0];
      Object.assign(current, { tracking_paused: false, period: "current" });
      window.attributes.active = [current];
      window.attributes.saved.push(
        { ...current, id: "later", flight_number: "UA790", title: "Future example", period: "future",
          departure_date: "2026-12-23", tags: ["Family"] },
        { ...current, id: "earlier", entity_id: "sensor.flight_ua791", flight_number: "UA791",
          title: "Past example", period: "past", phase: "at_gate", departure_date: "2026-12-10", tags: ["Work trip"] },
      );
      window.updateCards();
    });
    await page.evaluate(() => {
      const row = window.attributes.saved[0];
      Object.assign(row, { phase: "landed", actual_arrival: "2026-12-17T09:31:00+00:00" });
      window.updateCards();
    });
    await saved.locator(".status-pill").getByText("Landed", { exact: true }).waitFor();
    await saved.locator(".summary").getByText(/Landed.*2:31 AM MST.*15 minutes ago/).waitFor();
    await saved.evaluate((card) => card.setConfig({ ...card.config, show_add_flight: false }));
    assert.deepEqual(await header.getByRole("button").allTextContents(), ["Refresh data"]);
    for (const [filter, numbers] of [
      ["all", ["UA735", "UA790", "UA791"]],
      ["current", ["UA735"]],
      ["future", ["UA790"]],
      ["past", ["UA791"]],
    ]) {
      await saved.evaluate((card, filter) => card.setConfig({ ...card.config, filter }), filter);
      assert.deepEqual((await saved.locator("article h3").allTextContents()).map((title) => title.split(" · ").pop()), numbers);
      assert.deepEqual(await header.getByRole("button").allTextContents(), ["Refresh data"]);
    }
    await saved.evaluate((card) => card.setConfig({ ...card.config, show_refresh_data: false }));
    assert.equal(await header.getByRole("button").count(), 0);
    assert.equal(await saved.getByRole("button", { name: /Edit Past example/ }).count(), 0);
    await saved.getByRole("button", { name: /Details for Past example/ }).click();
    assert.deepEqual(await saved.locator(".flight-actions").getByRole("button").allTextContents(), ["Edit", "Delete", "Entity info"]);
    await saved.getByRole("button", { name: /Edit Past example/ }).click();
    assert.equal(await saved.getByLabel("Name", { exact: true }).inputValue(), "Past example");
    await saved.getByRole("button", { name: "Cancel" }).click();
    await saved.getByRole("button", { name: /Hide details for Past example/ }).click();
    assert.equal(await saved.getByRole("button", { name: /Delete Past example/ }).count(), 0);
    await saved.getByRole("button", { name: /Details for Past example/ }).click();
    await saved.getByRole("button", { name: /Delete Past example/ }).click();
    await saved.getByRole("button", { name: "Cancel" }).click();
    await saved.getByRole("button", { name: /Delete Past example/ }).click();
    await saved.getByRole("dialog").getByRole("button", { name: "Delete", exact: true }).click();
    const remove = await page.evaluate(() => window.calls.at(-1));
    assert.equal(remove[1], "remove_flight");
    assert.deepEqual(remove[3], { entity_id: "sensor.flight_ua791" });

    const flightNumbers = async (options) => {
      await saved.evaluate((card, options) => card.setConfig({ ...card.config, filter: "all", tag: "", ...options }), options);
      return (await saved.locator("article h3").allTextContents()).map((title) => title.split(" · ").pop());
    };
    assert.deepEqual(await flightNumbers({ filter: "future", tag: "family", date_filter: "next_7_days" }), ["UA790"]);
    assert.deepEqual(await flightNumbers({ tag: "Family", date_filter: "past_7_days" }), []);
    assert.deepEqual(await flightNumbers({ date_filter: "custom", date_from: "2026-12-10", date_to: "2026-12-16" }), ["UA735", "UA791"]);
    assert.deepEqual(await flightNumbers({ date_filter: "past_7_days" }), ["UA735"]);
    await page.clock.fastForward(6 * 24 * 60 * 60_000);
    assert.deepEqual(await saved.locator("article h3").allTextContents(), ["Future example · UA790"]);
    await saved.evaluate((card) => {
      const row = window.attributes.saved[2];
      window.attributes.saved = Array.from({ length: 16 }, (_, index) => ({ ...row, id: String(index) }));
      card.style.width = "180px";
      card.setConfig({ ...card.config, filter: "past", date_filter: "all", height: 220 });
      window.updateCards();
    });
    const sizing = await saved.evaluate((card) => {
      const rows = card.shadowRoot.querySelector(".rows");
      rows.scrollTop = 70;
      window.updateCards();
      return {
        grid: card.getGridOptions(), height: card.shadowRoot.querySelector("ha-card").offsetHeight,
        scrolls: rows.scrollHeight > rows.clientHeight, scrollTop: rows.scrollTop,
        fits: rows.scrollWidth === rows.clientWidth,
      };
    });
    assert.deepEqual(sizing, {
      grid: { columns: 12, min_columns: 6, max_columns: 12, rows: "auto", min_rows: 3 },
      height: 220, scrolls: true, scrollTop: 70, fits: true,
    });
    await saved.evaluate((card) => card.setConfig({ ...card.config, height: "auto" }));
    assert.ok((await saved.locator("ha-card").boundingBox()).height > 220);

    await page.evaluate(() => {
      const position = {
        tracked_type: "live", flight_number: "UA735", id: "abcd", saved_id: "saved-1",
        latitude: 42.1, longitude: -73.8, heading: 90, on_ground: true,
        airport_origin_code_iata: "EWR", airport_origin_latitude: 40.69, airport_origin_longitude: -74.17,
        airport_destination_code_iata: "PMO", airport_destination_latitude: 38.18,
        airport_destination_longitude: 13.09, coordinates: [[41.2, -74], [42.1, -73.8]],
      };
      window.attributes.flights = [position, { ...position, saved_id: "saved-2", id: "def", flight_number: "UA736" }];
      window.updateCards();
    });
    await map.locator(".ac-marker").waitFor();
    await map.locator("path.leaflet-interactive").first().waitFor();
    await map.evaluate((card) => card.setConfig({ ...card._config, zoom_mode: "follow" }));
    const mapView = map.locator("#map");
    await mapView.scrollIntoViewIfNeeded();
    const box = await mapView.boundingBox();
    const center = () => map.evaluate((card) => card._map.getCenter().lng);
    const originalCenter = await center();
    await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width * 0.75, box.y + box.height / 2, { steps: 8 });
    await page.mouse.up();
    const follow = map.getByRole("button", { name: "Follow aircraft" });
    await follow.waitFor();
    await page.waitForFunction((original) => {
      const map = document.querySelector("flight-watch-tracking-card")._map;
      return !map._panAnim?._inProgress && Math.abs(map.getCenter().lng - original) > 0.1;
    }, originalCenter);
    const draggedCenter = await center();
    await page.evaluate(() => {
      window.attributes.flights[0].longitude = -73.6;
      window.updateCards();
    });
    await page.waitForFunction(() => document.querySelector("flight-watch-tracking-card")._lastFollowKey.includes("-73.6"));
    assert.ok(Math.abs(await center() - draggedCenter) < 0.01);
    await follow.click();
    await follow.waitFor({ state: "hidden" });
    assert.ok(Math.abs(await center() - draggedCenter) > 0.1);
    await map.locator('[data-flight-id="saved-2"] .status-badge').click();
    const remembered = await page.evaluate(() => {
      document.querySelector("flight-watch-tracking-card").remove();
      window.updateCards();
      return document.querySelector("flight-watch-tracking-card")._selectedFlightId;
    });
    assert.equal(remembered, "saved-2");
    assert.deepEqual(errors, []);
    assert.equal(await page.evaluate(() => document.documentElement.scrollWidth), 390);
  } finally {
    await page.close();
  }
}

(async () => {
  const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH });
  try {
    await render(browser);
    if (process.env.UPSTREAM_CARD_PATH) await render(browser, process.env.UPSTREAM_CARD_PATH);
    console.log("Flight Watch mobile card and map checks passed.");
  } finally {
    await browser.close();
  }
})().catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
