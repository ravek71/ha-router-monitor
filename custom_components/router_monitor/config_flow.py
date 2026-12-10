"""Config flow (lacze z routerem) + opcje (listy i progi) integracji Router Monitor."""
from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigFlow, OptionsFlow
from homeassistant.core import callback
from homeassistant.helpers import selector as sel

from .const import (
    CONF_EXCLUDE_NEW,
    CONF_HOST,
    CONF_OFFLINE_AFTER_MIN,
    CONF_PASSWORD,
    CONF_POLL_INTERVAL,
    CONF_PORT,
    CONF_USERNAME,
    CONF_WATCH_OFFLINE,
    DEFAULT_HOST,
    DEFAULT_OFFLINE_AFTER_MIN,
    DEFAULT_POLL_INTERVAL,
    DEFAULT_PORT,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)


def _number_schema(min_val: int, max_val: int, step: int, unit: str):
    return sel.NumberSelector(
        sel.NumberSelectorConfig(
            min=min_val, max=max_val, step=step,
            unit_of_measurement=unit, mode=sel.NumberSelectorMode.BOX,
        )
    )


USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_HOST, default=DEFAULT_HOST): sel.TextSelector(),
        vol.Required(CONF_PORT, default=DEFAULT_PORT): _number_schema(1, 65535, 1, "port"),
        vol.Required(CONF_USERNAME): sel.TextSelector(),
        vol.Required(CONF_PASSWORD): sel.TextSelector(
            sel.TextSelectorConfig(type=sel.TextSelectorType.PASSWORD)
        ),
    }
)


def _test_connection(user_input: dict[str, Any]) -> tuple[bool, str]:
    """Probuje polaczyc sie z routerem i odczytac /system/resource."""
    import librouteros

    api = None
    try:
        api = librouteros.connect(
            user_input[CONF_HOST],
            user_input[CONF_USERNAME],
            user_input[CONF_PASSWORD],
            port=int(user_input[CONF_PORT]),
            timeout=10,
            encoding="utf-8",
        )
        rows = list(api("/system/resource/print"))
        return True, (str(rows[0].get("board", "")) if rows else "")
    except Exception as err:  # noqa: BLE001
        return False, str(err)
    finally:
        if api is not None:
            try:
                api.close()
            except Exception:  # noqa: BLE001
                pass


class RouterMonitorFlowHandler(ConfigFlow, domain=DOMAIN):
    """Konfiguracja polaczenia z routerem MikroTik."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> dict:
        errors: dict[str, str] = {}
        if user_input is not None:
            ok, detail = await self.hass.async_add_executor_job(_test_connection, user_input)
            if ok:
                await self.async_set_unique_id(
                    f"{user_input[CONF_HOST]}:{user_input[CONF_PORT]}"
                )
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=f"Mikrotik {user_input[CONF_HOST]}",
                    data=dict(user_input),
                )
            _LOGGER.error("Polaczenie nie powiodlo sie: %s", detail)
            errors["base"] = "cannot_connect"

        return self.async_show_form(step_id="user", data_schema=USER_SCHEMA, errors=errors)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return RouterMonitorOptionsFlow()


class RouterMonitorOptionsFlow(OptionsFlow):
    """Listy (czarna lista / obserwacja) oraz progi i interwal."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> dict:
        if user_input is not None:
            return self.async_create_entry(data=dict(user_input))

        opts = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_EXCLUDE_NEW, default=opts.get(CONF_EXCLUDE_NEW, "")
                ): sel.TextSelector(),
                vol.Optional(
                    CONF_WATCH_OFFLINE, default=opts.get(CONF_WATCH_OFFLINE, "")
                ): sel.TextSelector(),
                vol.Optional(
                    CONF_OFFLINE_AFTER_MIN,
                    default=opts.get(CONF_OFFLINE_AFTER_MIN, DEFAULT_OFFLINE_AFTER_MIN),
                ): _number_schema(5, 240, 1, "min"),
                vol.Optional(
                    CONF_POLL_INTERVAL,
                    default=opts.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL),
                ): _number_schema(15, 600, 5, "s"),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)
