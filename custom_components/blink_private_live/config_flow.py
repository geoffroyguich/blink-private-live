"""Credential-free setup and optional White relay approval."""

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import DOMAIN, SHOW_DASHBOARD, WHITE_WEBRTC
from .slots import MAX_CAMERAS, OPTION, configured_limit, valid_limit
from .white_relay import host_digest, normalize_host

WHITE_HOST_HASH = "white_host_hash"


def _board_problem(hass):
    try:
        from .dashboard import installation_problem
        return installation_problem(hass)
    except Exception:
        return "dashboard_unavailable"


def _number():
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=1, max=MAX_CAMERAS, step=1, mode=selector.NumberSelectorMode.BOX
        )
    )


class PrivateLiveConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return PrivateLiveOptionsFlow()

    async def async_step_user(self, user_input=None):
        await self.async_set_unique_id(DOMAIN)
        self._abort_if_unique_id_configured()
        errors = {}
        show = (user_input or {}).get(SHOW_DASHBOARD) is True
        cap = (user_input or {}).get(OPTION, 1)
        if not valid_limit(cap):
            errors[OPTION] = "invalid_limit"
        if show and (problem := _board_problem(self.hass)):
            errors[SHOW_DASHBOARD] = problem
        if user_input is None or errors:
            return self.async_show_form(
                step_id="user", errors=errors, data_schema=vol.Schema({
                    vol.Optional(SHOW_DASHBOARD, default=False): bool,
                    vol.Optional(OPTION, default=cap if valid_limit(cap) else 1): _number(),
                })
            )
        options = {}
        if show:
            options[SHOW_DASHBOARD] = True
        if cap > 1:
            options[OPTION] = int(cap)
        return self.async_create_entry(title="Blink Private Live", data={}, options=options)


class PrivateLiveOptionsFlow(config_entries.OptionsFlow):
    """Only a manually entered, independently verified name may be approved."""

    async def async_step_init(self, user_input=None):
        entry = self.config_entry
        options = dict(entry.options)
        limit = configured_limit(options)
        context = self.hass.data.get(DOMAIN, {}).get(entry.entry_id)
        show = options.get(SHOW_DASHBOARD) is True
        errors = {}
        if user_input is not None:
            show = user_input.get(SHOW_DASHBOARD, show) is True
            if show and getattr(context, "dashboard", None) is None:
                if problem := _board_problem(self.hass):
                    errors[SHOW_DASHBOARD] = problem
            requested = user_input.get(OPTION, limit)
            if not valid_limit(requested):
                errors[OPTION] = "invalid_limit"
            raw = user_input.get("white_host", "").strip()
            direct = user_input.get(WHITE_WEBRTC, options.get(WHITE_WEBRTC)) is True
            if direct and (raw or user_input.get("verified")):
                errors["base"] = "choose_route"
            elif user_input.get("clear") and raw:
                errors["base"] = "conflict"
            elif user_input.get("clear"):
                options.pop(WHITE_HOST_HASH, None)
            elif raw:
                host = normalize_host(raw)
                if not host:
                    errors["white_host"] = "invalid_host"
                elif user_input.get("verified") is not True:
                    errors["verified"] = "verification_required"
                else:
                    options[WHITE_HOST_HASH] = host_digest(host)
            if not errors:
                if show:
                    options[SHOW_DASHBOARD] = True
                else:
                    options.pop(SHOW_DASHBOARD, None)
                if requested > 1:
                    options[OPTION] = int(requested)
                else:
                    options.pop(OPTION, None)
                if direct:
                    options[WHITE_WEBRTC] = True
                else:
                    options.pop(WHITE_WEBRTC, None)
                return self.async_create_entry(title="", data=options)

        # These untrusted names are displayed only in HA's restricted options
        # form. Never use them to populate the input or approve a server.
        pending = {
            host for memory in getattr(context, "server_memories", ())
            if (host := normalize_host(memory.get("pending_white_host", "")))
        }
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema({
                vol.Optional(SHOW_DASHBOARD, default=show): bool,
                vol.Optional(OPTION, default=limit): _number(),
                vol.Optional(WHITE_WEBRTC, default=options.get(WHITE_WEBRTC) is True): bool,
                vol.Optional("white_host"): str,
                vol.Optional("verified", default=False): bool,
                vol.Optional("clear", default=False): bool,
            }),
            description_placeholders={
                "pending": ", ".join(sorted(pending)) or "None reported",
                "saved": "Yes" if options.get(WHITE_HOST_HASH) else "No",
            },
            errors=errors,
        )
