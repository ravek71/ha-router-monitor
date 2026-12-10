"""Przelaczniki integracji Router Monitor - monitoring urzadzen.

Kazde urzadzenie widoczne w routerze ma na swojej karcie urzadzenia rowniez
przelacznik "Monitorowanie". Wylaczenie go wycisza alerty tego urzadzenia
(nowe urzadzenie + offline); encja sensora i jej status zostaja widoczne.
Stan wyciszenia jest persystowany w Store i przetrwa restart HA.

Encje przelacznikow sa synchronizowane z kazda udana migawka pollingu
(runtime["devices"]), dokladnie tak jak encje sensorow (patrz sensor.py).
"""
from __future__ import annotations

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er

from . import _save_store
from .const import DOMAIN
from .entities import build_device_info


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Setup platformy switch: po jednym przelaczniku na urzadzenie."""
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if runtime is None:
        return

    # Pierwsze polowanie odbylo sie przed setupem platformy, wiec
    # runtime["devices"] ma juz dane - robimy synchronizacje startowa.
    runtime["add_switches"] = async_add_entities

    @callback
    def _sync() -> None:
        _sync_switch_entities(hass, entry)

    runtime["switches_cb"] = _sync
    _sync_switch_entities(hass, entry)


@callback
def _sync_switch_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Utrzymuje zestaw encji przelacznikow zgodny z migawka runtime["devices"]."""
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if not runtime:
        return
    devices: dict = runtime.get("devices") or {}
    entities: dict = runtime.setdefault("switch_entities", {})
    registry = er.async_get(hass)

    # 1) przelaczniki urzadzen, ktorych juz nie ma w migawce -> usun.
    for mac in [m for m in entities if m not in devices]:
        ent = entities.pop(mac)
        if ent.entity_id is not None:
            registry.async_remove(ent.entity_id)

    # 2) przelaczniki dla nowo widzianych urzadzen (pomijamy wylaczone przez usera)
    add_cb = runtime.get("add_switches")
    new_macs: list[str] = []
    for mac in devices:
        if mac in entities:
            continue
        if _registry_entry_disabled(registry, entry, mac):
            continue
        new_macs.append(mac)
    if add_cb is not None and new_macs:
        new_ents = [RouterMonitorSwitch(entry, m) for m in new_macs]
        for m, ent in zip(new_macs, new_ents):
            entities[m] = ent
        add_cb(new_ents)

    # 3) odswiez istniejace przelaczniki.
    fresh = set(new_macs)
    for mac, ent in list(entities.items()):
        if mac in fresh:
            continue
        if ent.registry_entry is None or ent.registry_entry.disabled:
            # Encja usunieta/wylaczona w UI - wycinamy ja i nie odswiezamy stanu
            # (nie "wskrzeszamy" encji, z ktora user poprosil).
            entities.pop(mac)
            continue
        ent.async_write_ha_state()


def _registry_entry_disabled(
    registry: er.EntityRegistry, entry: ConfigEntry, mac: str
) -> bool:
    """Czy przelacznik tego urzadzenia zostal wylaczony w UI (szanujemy te decyzje)."""
    entity_id = registry.async_get_entity_id(
        DOMAIN, "switch", f"{entry.entry_id}_{mac}_monitor"
    )
    if entity_id is None:
        return False
    reg = registry.async_get(entity_id)
    return bool(reg is not None and reg.disabled)


class RouterMonitorSwitch(SwitchEntity):
    """Przelacznik monitorowania urzadzenia (wyciszanie alarmow).

    on  = urzadzenie monitorowane (alerty 'nowe urzadzenie' i 'offline' sa aktywne);
    off = urzadzenie wyciszone (brak alarmow; encja sensora i jej status zostaja).
    """

    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, mac: str) -> None:
        self._entry = entry
        self._mac = mac
        self._attr_unique_id = f"{entry.entry_id}_{mac}_monitor"

    def _runtime(self) -> dict:
        return self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id, {})

    def _data(self) -> dict | None:
        """Najswiezsza migawka urzadzenia (None, gdy znika z widza routera)."""
        return (self._runtime().get("devices") or {}).get(self._mac)

    @property
    def device_info(self):
        """Ta sama karta urzadzenia co encji sensora (wspolne identyfikatory)."""
        return build_device_info(self._entry, self._mac, self._data())

    @property
    def name(self) -> str:
        """Nazwa na zywo: <urzadzenie> Monitorowanie."""
        data = self._data()
        return f"{(data or {}).get('name') or self._mac} Monitorowanie"

    @property
    def icon(self) -> str:
        return "mdi:bell" if self.is_on else "mdi:bell-off"

    @property
    def is_on(self) -> bool:
        return self._mac not in self._runtime().get("muted", frozenset())

    async def async_turn_on(self, **kwargs) -> None:
        """Wylacza wyciszenie urzadzenia (wlacza alerty)."""
        runtime = self._runtime()
        runtime.setdefault("muted", set()).discard(self._mac)
        await _save_store(runtime)
        self.async_write_ha_state()
        self._refresh_device_sensor(runtime)

    async def async_turn_off(self, **kwargs) -> None:
        """Wycisza urzadzenie (wylacza alerty)."""
        runtime = self._runtime()
        runtime.setdefault("muted", set()).add(self._mac)
        await _save_store(runtime)
        self.async_write_ha_state()
        self._refresh_device_sensor(runtime)

    def _refresh_device_sensor(self, runtime: dict) -> None:
        """Natychmiast odswieza atrybut 'monitorowane' sensora po przelaczeniu."""
        ent = runtime.get("device_entities", {}).get(self._mac)
        if ent is not None:
            ent.async_write_ha_state()

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        runtime = self._runtime()
        if runtime.get("switch_entities", {}).get(self._mac) is not self:
            # Encje wycieto z migawki zanim zdazyla sie dodac (race z usunieciem).
            self.hass.async_create_task(self._async_remove_self())
            return
        self.async_write_ha_state()

    async def _async_remove_self(self) -> None:
        """Samousuniecie encji, ktorej dodanie wrocilo po usunieciu z migawki."""
        if self.hass is None or self.entity_id is None:
            return
        er.async_get(self.hass).async_remove(self.entity_id)