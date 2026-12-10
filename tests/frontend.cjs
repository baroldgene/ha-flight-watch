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
      const tags = ["flight-watch-saved", "flight-watch-active", "flight-watch-tracking-card"];
      await Promise.all(tags.map((tag) => customElements.whenDefined(tag)));
      if (coexist && !customElements.get("flightradar24-tracking-card")) throw Error("Upstream card failed to load");
      window.calls = [];
      const row = {
        flight_number: "UA735", phase: "delayed", id: "saved-1", entity_id: "sensor.flight_ua735",
        title: "<img src=x onerror=alert(1)>", departure_date: "2026-12-16",
        origin: "EWR", destination: "PMO", position_availability: "pending",
        estimated_departure: "2026-12-17T02:55:00+00:00", delay_minutes: 10,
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
    const active = page.locator("flight-watch-active");
    const map = page.locator("flight-watch-tracking-card");
    await active.getByText("Waiting for a confirmed aircraft position.", { exact: true }).waitFor();
    await map.getByText("Waiting for a confirmed aircraft position.", { exact: true }).waitFor();
    await active.getByText("ETD", { exact: false }).waitFor();
    await active.getByRole("button", { name: "Refresh data" }).click();
    await active.getByText("1 cooling down.").waitFor();

    await saved.getByRole("button", { name: /Track now/ }).click();
    await saved.getByText("Tracking requested. Provider refresh is cooling down.").waitFor();
    await saved.getByRole("button", { name: /Edit/ }).click();
    await saved.getByLabel("Title", { exact: true }).fill("Palermo");
    await saved.getByRole("button", { name: "Save", exact: true }).click();
    assert.equal((await page.evaluate(() => window.calls.at(-1)))[1], "update_flight");

    await saved.getByRole("button", { name: "Add flight" }).click();
    await saved.getByLabel("Flight number").fill("UA123");
    await saved.getByLabel("Departure date").fill("2026-12-17");
    await saved.getByRole("button", { name: "Save", exact: true }).click();
    assert.equal((await page.evaluate(() => window.calls.at(-1)))[2].config_entry_id, "test-entry");

    await saved.getByRole("button", { name: /Remove/ }).click();
    await saved.getByRole("button", { name: "Cancel" }).click();
    await saved.getByRole("button", { name: /Remove/ }).click();
    await saved.getByRole("dialog").getByRole("button", { name: "Remove", exact: true }).click();
    assert.equal((await page.evaluate(() => window.calls.at(-1)))[1], "remove_flight");

    await page.evaluate(() => {
      const position = {
        tracked_type: "live", flight_number: "UA735", id: "abcd", saved_id: "saved-1",
        latitude: 42.1, longitude: -73.8, heading: 90,
        airport_origin_code_iata: "EWR", airport_origin_latitude: 40.69, airport_origin_longitude: -74.17,
        airport_destination_code_iata: "PMO", airport_destination_latitude: 38.18,
        airport_destination_longitude: 13.09, coordinates: [[41.2, -74], [42.1, -73.8]],
      };
      window.attributes.flights = [position, { ...position, saved_id: "saved-2", id: "def", flight_number: "UA736" }];
      window.updateCards();
    });
    await map.locator(".ac-marker").waitFor();
    await map.locator("path.leaflet-interactive").first().waitFor();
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
