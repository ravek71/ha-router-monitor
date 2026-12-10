"""Sensor statusu integracji Router Monitor (licznik + szczegoly w atrybutach)."""
from __future__ import annotations

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    async_add_entities([RouterMonitorStatusSensor(entry)], update_before_add=False)


class RouterMonitorStatusSensor(SensorEntity):
    """Pokazuje ile urzadzen jest znanych / widocznych i ostatnie zdarzenia."""

    _attr_name = "Status monitorowania"
    _attr_icon = "mdi:router-wireless-settings"
    _attr_should_poll = False
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "urz."

    def __init__(self, entry: ConfigEntry) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_status"

    def _runtime(self) -> dict:
        return self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id, {})

    @property
    def native_value(self):
        return self._runtime().get("summary", {}).get("current_count")

    @property
    def extra_state_attributes(self) -> dict:
        s = self._runtime().get("summary", {})
        if not s:
            return {}
        attrs = {
            "znane_urzadzenia": s.get("known_count"),
            "aktualnie_widoczne": s.get("current_count"),
            "ostatnie_polowanie": s.get("last_poll"),
            "prog_offline_min": s.get("offline_after_min"),
            "lista_obserwacji": s.get("watched", []),
            "czarna_lista": s.get("excluded", []),
            "blad": s.get("last_error"),
        }
        last_new = s.get("last_new")
        if last_new:
            attrs["ostatnie_nowe_urzadzenie"] = (
                f"{last_new.get('name') or '?'} ({last_new.get('mac')}, {last_new.get('network')})"
            )
        last_off = s.get("last_offline")
        if last_off:
            attrs["ostatnie_rozlaczone"] = (
                f"{last_off.get('name') or '?'} ({last_off.get('mac')})"
            )
        return attrs

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        runtime = self._runtime()
        if runtime:
            runtime["sensor_cb"] = self.async_write_ha_state
            self.async_on_remove(self._clear_callback)
        self.async_write_ha_state()

    def _clear_callback(self) -> None:
        runtime = self._runtime()
        if runtime:
            runtime["sensor_cb"] = None
