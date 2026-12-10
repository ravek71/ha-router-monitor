"""Sensory integracji Router Monitor.

Dwa typy encji:
  - RouterMonitorStatusSensor - licznik urzadzen + podsumowanie integracji;
  - RouterMonitorDeviceSensor - po jednej encji na kazde urzadzenie widoczne
    w routerze (stan online/offline; atrybuty: IP, MAC, nazwa, siec, zrodlo,
    komentarz, interfejs, ostatni kontakt).

Encje urzadzen sa synchronizowane z kazda udana migawka pollingu
(`runtime["devices"]` ustawiane w `__init__.py`): nowy MAC -> nowa encja,
znikly MAC -> encja usuwana z platformy i z rejestru encji (czyste, bez
osieroczonych wpisow). Encji wylaczonej przez usera w UI nie przywracamy -
szanujemy ta decyzje (dokladnie tak dzialaja natywne integracje HA).
"""
from __future__ import annotations

import logging

from homeassistant.components.sensor import SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN
from .entities import build_device_info

LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Setup platformy sensor: sensor statusu + encje urzadzen."""
    # Sensor statusu integracji - zawsze (dziala takze gdy router jest niedostepny)
    async_add_entities([RouterMonitorStatusSensor(entry)], update_before_add=False)

    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if runtime is None:
        return

    # Encje urzadzen. Pierwsze polowanie odbylo sie przed setupem platformy,
    # wiec runtime["devices"] ma juz dane - robimy synchronizacje startowa.
    runtime["add_entities"] = async_add_entities

    @callback
    def _sync() -> None:
        _sync_device_entities(hass, entry)

    runtime["devices_cb"] = _sync
    _sync_device_entities(hass, entry)


@callback
def _sync_device_entities(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Utrzymuje zestaw encji urzadzen zgodny z migawka runtime["devices"]."""
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if not runtime:
        return
    devices: dict = runtime.get("devices") or {}
    entities: dict = runtime.setdefault("device_entities", {})
    registry = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    # 1) encje urzadzen, ktorych juz nie ma w migawce -> usun.
    #    Usuniecie z rejestru encji wyzwala zdarzenie remove, a encja samousuwa
    #    sie cala (state machine + slownik platformy + rejestr) - bez "duchow".
    for mac in [m for m in entities if m not in devices]:
        ent = entities.pop(mac)
        if ent.entity_id is not None:
            registry.async_remove(ent.entity_id)

    # 2) encje dla nowo widzianych urzadzen (pomijamy wylaczone przez usera)
    add_cb = runtime.get("add_entities")
    new_macs: list[str] = []
    for mac in devices:
        if mac in entities:
            continue
        if _registry_entry_disabled(registry, entry, mac):
            continue
        new_macs.append(mac)
    if add_cb is not None and new_macs:
        new_ents = [RouterMonitorDeviceSensor(entry, m) for m in new_macs]
        for m, ent in zip(new_macs, new_ents):
            entities[m] = ent
        add_cb(new_ents)

    # 3) odswiez istniejace encje (ich dane sa czytane na zycwo z migawki).
    #    Nowo dodane w tej synchronizacji pomijamy - dostana stan przy dodawaniu,
    #    a ich wpisy w rejestrze moga jeszcze nie istniec.
    fresh = set(new_macs)
    for mac, ent in list(entities.items()):
        if mac in fresh:
            continue
        if ent.registry_entry is None or ent.registry_entry.disabled:
            # Encja zniknela z rejestru (user usunal ja w UI) albo zostala
            # wylaczona - wycinamy ja ze slownika i nie odswiezamy stanu
            # (nie "wskrzeszamy" encji, z ktora user poprosil).
            # Kolejna synchronizacja decyduje, czy dodac ja ponownie.
            entities.pop(mac)
            continue
        _sync_device_name(dev_reg, mac, devices.get(mac))
        ent.async_write_ha_state()


def _sync_device_name(dev_reg: dr.DeviceRegistry, mac: str, data: dict | None) -> None:
    """Zwiera nazwe karty urzadzenia, gdy hostname zmienil sie w routerze.

    Urzadzen przemianowanych wlasnie przez usera (name_by_user) nie tkniemy.
    """
    if not data:
        return
    try:
        dev = dev_reg.async_get_device(identifiers={(DOMAIN, mac)})
        name = data.get("name") or mac
        if dev is not None and dev.name_by_user is None and dev.name != name:
            dev_reg.async_update_device(dev.id, name=name)
    except Exception:  # noqa: BLE001
        LOGGER.debug("Nie udalo sie zaktualizowac nazwy urzadzenia (%s)", mac, exc_info=True)


def _registry_entry_disabled(
    registry: er.EntityRegistry, entry: ConfigEntry, mac: str
) -> bool:
    """Czy encja dla tego MAC-a zostala wylaczona w UI (szanujemy te decyzje)."""
    entity_id = registry.async_get_entity_id(
        DOMAIN, "sensor", f"{entry.entry_id}_{mac}"
    )
    if entity_id is None:
        return False
    reg = registry.async_get(entity_id)
    return bool(reg is not None and reg.disabled)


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


class RouterMonitorDeviceSensor(SensorEntity):
    """Pojedyncze urzadzenie widoczne w routerze (jedna encja na MAC).

    Encja jest podpieta do wlasnej karty urzadzenia w HA (device_info).
    Stan: "online" / "offline". Pozostale dane (IP, MAC, nazwa, siec, zrodlo,
    komentarz, interfejs, ostatni kontakt, monitorowane) sa atrybutami encji,
    czytanymi na zycwo z runtime["devices"], wiec encja zawsze pokazuje
    najswiezsza migawke pollingu.
    """

    _attr_should_poll = False

    def __init__(self, entry: ConfigEntry, mac: str) -> None:
        self._entry = entry
        self._mac = mac
        self._attr_unique_id = f"{entry.entry_id}_{mac}"

    def _runtime(self) -> dict:
        return self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id, {})

    def _data(self) -> dict | None:
        """Najswiezsza migawka urzadzenia (None, gdy znika z widza routera)."""
        return (self._runtime().get("devices") or {}).get(self._mac)

    @property
    def native_value(self) -> str | None:
        data = self._data()
        if data is None:
            return None
        return "online" if data.get("online") else "offline"

    @property
    def icon(self) -> str:
        data = self._data()
        if data is None:
            return "mdi:help-network"
        return "mdi:lan-connect" if data.get("online") else "mdi:lan-disconnect"

    @property
    def name(self) -> str:
        """Nazwa urzadzenia na zywo (host-name / comment / MAC jako fallback)."""
        data = self._data()
        return (data or {}).get("name") or self._mac

    @property
    def device_info(self) -> dr.DeviceInfo:
        """Karta urzadzenia: nazwa, producent MikroTik, sieci, link do routera."""
        return build_device_info(self._entry, self._mac, self._data())

    @property
    def extra_state_attributes(self) -> dict:
        data = self._data()
        if not data:
            return {}
        attrs = {
            "mac": data.get("mac"),
            "ip": data.get("ip"),
            "nazwa": data.get("name"),
            "siec": data.get("network"),
            "zrodlo": data.get("source"),
            "komentarz": data.get("comment"),
            "interfejs": data.get("interface"),
            "monitorowane": self._mac not in self._runtime().get("muted", frozenset()),
        }
        if data.get("last_seen_s") is not None:
            attrs["ostatni_kontakt_s"] = data["last_seen_s"]
        return attrs

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        runtime = self._runtime()
        if runtime.get("device_entities", {}).get(self._mac) is not self:
            # Encje wycieto z migawki zanim zdazyla sie dodac (race z usunieciem).
            # Usuwamy ja po zakonczeniu dodawania - nie przerywamy trwajacego flow.
            self.hass.async_create_task(self._async_remove_self())
            return
        self.async_write_ha_state()

    async def _async_remove_self(self) -> None:
        """Samousuniecie encji, ktorej dodanie wrocilo po usunieciu z migawki."""
        if self.hass is None or self.entity_id is None:
            return
        er.async_get(self.hass).async_remove(self.entity_id)
