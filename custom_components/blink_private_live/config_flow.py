"""Credential-free setup, camera layout, groups and optional White relay approval."""

from collections import Counter
from uuid import uuid4

import voluptuous as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

from .const import DOMAIN, SHOW_DASHBOARD, WHITE_WEBRTC
from .groups import GROUPS, PREFERRED, group_name, inventory, member_ids, saved_groups, valid_members
from .layout import FAVOURITES, ORDER, arrange, camera_row, saved_ids, updated_layout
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
        if user_input is None:
            self._opened_options = options.copy()
        elif user_input.get("manage_layout") and getattr(self, "_opened_options", options) != options:
            return self.async_abort(reason="options_changed")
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
            groups = user_input.get("manage_groups") is True
            layout = user_input.get("manage_layout") is True
            if groups and layout:
                errors["manage_layout"] = "choose_editor"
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
                if groups or layout:
                    # Save all settings together, only at the last step.
                    self._original = dict(entry.options)
                    self._pending = options
                    if layout:
                        return await self.async_step_layout()
                    return await self.async_step_groups()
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
                vol.Optional("manage_groups", default=False): bool,
                vol.Optional("manage_layout", default=False): bool,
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

    def _available(self):
        context = self.hass.data.get(DOMAIN, {}).get(self.config_entry.entry_id)
        return inventory(getattr(context, "dashboard_cameras", ()))

    async def async_step_layout(self, user_input=None):
        """Order existing cameras without mutating entities, groups or live settings."""
        available = self._available()
        if not available:
            return self.async_abort(reason="no_layout_cameras")
        keys = {camera.entity_id: key for key, camera in available.items()}
        options = self._pending
        errors = {}
        if user_input is None:
            self._layout_keys = keys
            rows, _ = arrange([camera_row(self.hass, c) for c in available.values()],
                              available, options, pin=False)
            self._base_order = [entity for _, _, entity in rows]
            self._layout_names = {keys[entity]: name for _, name, entity in rows}
        elif self.config_entry.options != self._original:
            return self.async_abort(reason="options_changed")
        elif keys != self._layout_keys:
            # An entity ID can be reassigned while the dialog is open.
            return self.async_abort(reason="cameras_changed")
        elif user_input.get("reset_layout") is True:
            data = options.copy()
            data.pop(ORDER, None)
            data.pop(FAVOURITES, None)
            return self.async_create_entry(title="", data=data)

        favs = [key for key in saved_ids(options, FAVOURITES) if key in available]
        values = {ORDER: self._base_order, FAVOURITES: favs}
        if user_input is not None:
            for field, allowed in ((ORDER, keys), (FAVOURITES, available)):
                chosen = user_input.get(field, values[field])
                if (not isinstance(chosen, list)
                        or any(not isinstance(k, str) or k not in allowed for k in chosen)
                        or len(chosen) != len(set(chosen))):
                    errors[field] = "invalid_layout"
                else:
                    values[field] = chosen
            if not errors:
                order = values[ORDER]
                selected = values[FAVOURITES]
                data = updated_layout(
                    options, available,
                    [keys[e] for e in order] if order != self._base_order else None,
                    selected if set(selected) != set(favs) else None,
                )
                return self.async_create_entry(title="", data=data)

        schema = vol.Schema({
            vol.Optional(ORDER): selector.EntitySelector(selector.EntitySelectorConfig(
                include_entities=self._base_order, multiple=True, reorder=True,
            )),
            vol.Optional(FAVOURITES): selector.SelectSelector(selector.SelectSelectorConfig(
                options=_camera_choices(available, self._layout_names), multiple=True,
                mode=selector.SelectSelectorMode.LIST,
            )),
            vol.Optional("reset_layout", default=False): bool,
        })
        return self.async_show_form(
            step_id="layout", last_step=True, errors=errors,
            data_schema=self.add_suggested_values_to_schema(schema, values),
        )

    def _save_group(self, replacement=None, preferred=False):
        if self.config_entry.options != self._original:
            return self.async_abort(reason="options_changed")
        options = self._pending.copy()
        rows = saved_groups(options)
        if self._selected == "new":
            rows["new"] = replacement
        elif replacement is None:
            del rows[self._selected]
        else:
            rows[self._selected] = replacement
        if rows:
            options[GROUPS] = list(rows.values())
        else:
            options.pop(GROUPS, None)
        if preferred:
            options[PREFERRED] = replacement["id"]
        elif options.get(PREFERRED) == self._selected:
            options.pop(PREFERRED)
        return self.async_create_entry(title="", data=options)

    async def async_step_groups(self, user_input=None):
        """Select a saved group or explicitly choose to remove it."""
        options = self._pending
        rows = saved_groups(options)
        raw = options.get(GROUPS, ())
        if not isinstance(raw, (list, tuple)) or len(rows) != len(raw):
            return self.async_abort(reason="invalid_groups")
        errors = {}
        if user_input is not None:
            key = user_input.get("group")
            delete = user_input.get("delete_group") is True
            if not isinstance(key, str) or (key not in rows and (key != "new" or delete)):
                errors["group"] = "select_group"
            else:
                self._selected = key
                if delete:
                    return self._save_group()
                return await self.async_step_group()
        choices = [{"value": "new", "label": "Create a group"}]
        for key, row in rows.items():
            suffix = " · Watch two" if options.get(PREFERRED) == key else ""
            choices.append({"value": key, "label": f'Edit {row["name"]}{suffix}'})
        fields = {vol.Required("group", default="new"): _picker(choices)}
        if rows:
            fields[vol.Optional("delete_group", default=False)] = bool
        return self.async_show_form(step_id="groups", errors=errors,
                                    data_schema=vol.Schema(fields), last_step=False)

    async def async_step_group(self, user_input=None):
        """Recheck every registry ID on submit and never save a partial group."""
        available = self._available()
        if len(available) < 2:
            return self.async_abort(reason="too_few_cameras")
        rows = saved_groups(self._pending)
        current = rows.get(self._selected, {})
        if current and not member_ids(current.get("members")):
            return self.async_abort(reason="invalid_groups")
        errors = {}
        defaults = {"name": current.get("name", ""), "members": current.get("members", []),
                    "preferred": self._selected == self._pending.get(PREFERRED)}
        if user_input is not None:
            name = group_name(user_input.get("name"))
            members = user_input.get("members", [])
            preferred = user_input.get("preferred", defaults["preferred"]) is True
            if not name:
                errors["name"] = "invalid_group_name"
            elif any(key != self._selected and group_name(row["name"]).casefold() == name.casefold()
                     for key, row in rows.items()):
                errors["name"] = "duplicate_group"
            if not valid_members(members, available):
                errors["members"] = "invalid_members"
            elif preferred and len(members) != 2:
                errors["preferred"] = "invalid_pair"
            if not errors:
                # Edits invalidate old dashboard links instead of retargeting them.
                same = current.get("name") == name and current.get("members") == members
                key = self._selected if same else uuid4().hex
                return self._save_group(
                    {"id": key, "name": name, "members": list(members)}, preferred)
            defaults.update(user_input)
            if not member_ids(members):
                defaults["members"] = []

        choices = _camera_choices(available)
        # Do not quietly drop a hidden or missing member when editing the name.
        for index, member in enumerate(defaults["members"], 1):
            if member not in available:
                choices.append({"value": member, "label": f"Unavailable camera {index} · remove"})
        schema = vol.Schema({
            vol.Required("name"): str,
            vol.Required("members"): _picker(choices, multiple=True),
            vol.Optional("preferred", default=defaults["preferred"]): bool,
        })
        return self.async_show_form(
            step_id="group", errors=errors, last_step=True,
            data_schema=self.add_suggested_values_to_schema(schema, defaults),
        )


def _picker(choices, multiple=False):
    return selector.SelectSelector(selector.SelectSelectorConfig(
        options=choices, multiple=multiple, mode=selector.SelectSelectorMode.DROPDOWN,
    ))


def _camera_choices(available, titles=None):
    labels = dict(titles or {})
    for key, camera in available.items():
        if key in labels:
            continue
        record = camera.registry_entry
        label = (getattr(record, "name", None) or getattr(camera, "name", None)
                 or camera.entity_id)
        labels[key] = label.removesuffix(" Private Live") or camera.entity_id
    counts = Counter(label.casefold() for label in labels.values())
    choices = []
    for key, label in labels.items():
        if counts[label.casefold()] > 1:
            label += f" · {available[key].entity_id}"
        choices.append({"value": key, "label": label})
    return sorted(choices, key=lambda item: item["label"].casefold())
