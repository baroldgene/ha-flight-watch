"""Configure one Flight Watch instance."""
from math import isfinite
from urllib.parse import urlsplit

import probatio

from homeassistant.config_entries import ConfigFlow
from homeassistant.helpers import selector

from .model import DEFAULT_ACTIVITY_LEAD_MINUTES, DOMAIN


class FlightWatchConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        return await self._form("user", user_input)

    async def async_step_reconfigure(self, user_input=None):
        return await self._form("reconfigure", user_input)

    async def _form(self, step_id, user_input):
        entry = self._get_reconfigure_entry() if step_id == "reconfigure" else None
        poll_provider = entry.data["poll_provider"] if entry else True
        lead_minutes = entry.data.get("activity_lead_minutes", DEFAULT_ACTIVITY_LEAD_MINUTES) if entry else DEFAULT_ACTIVITY_LEAD_MINUTES
        errors = {}
        if user_input is not None:
            url = user_input.get("activity_url", "").strip()
            selected_lead = user_input.get("activity_lead_minutes", lead_minutes)
            try:
                parsed = urlsplit(url)
                valid = not url or (
                    not any(ch.isspace() for ch in url) and "\\" not in url and (
                        url.startswith("/") and not url.startswith("//")
                        or parsed.scheme == "https" and parsed.hostname and parsed.username is None
                    )
                )
            except ValueError:
                valid = False
            if not valid:
                errors["activity_url"] = "invalid_url"
            if not isfinite(selected_lead):
                errors["activity_lead_minutes"] = "invalid_activity_lead_minutes"
            if not errors:
                data = {
                    "activity_url": url,
                    "activity_lead_minutes": selected_lead,
                    "poll_provider": user_input.get("poll_provider", poll_provider),
                }
                if entry:
                    return self.async_update_reload_and_abort(entry, data=data)
                return self.async_create_entry(title="Flight Watch", data=data)
        return self.async_show_form(
            step_id=step_id,
            data_schema=probatio.Schema({
                probatio.Optional("activity_url", default=entry.data.get("activity_url", "") if entry else ""):
                    selector.TextSelector(),
                probatio.Optional("activity_lead_minutes", default=lead_minutes):
                    selector.NumberSelector({"min": 0, "mode": "box", "unit_of_measurement": "min"}),
                probatio.Optional("poll_provider", default=poll_provider):
                    selector.BooleanSelector(),
            }),
            errors=errors,
        )
