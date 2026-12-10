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
from .scanner import format_age_s, offline_summary

LOGGER = logging.getLogger(__name__)

# Sensory-detale: (suffix unique_id, nazwa, ikona, pole migawki).
# Kazdy pokazuje na karcie urzadzenia jeden wiersz "nazwa + wartosc", wiec
# pelne dane sa widoczne bez klikania w encje.
DETAIL_SPECS = (
    ("_ip", "Adres IP", "mdi:network", "ip"),
    ("_mac", "Adres MAC", "mdi:fingerprint", "mac"),
    ("_comment", "Komentarz", "mdi:text", "comment"),
    ("_interface", "Interfejs", "mdi:ethernet", "interface"),
    ("_contact", "Ostatni kontakt", "mdi:clock-outline", "last_seen_s"),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
) -> None:
    """Setup platformy sensor: podsumowanie + encje urzadzen."""
    # Sensory podsumowania integracji - zawsze (dzialaja takze gdy router
    # jest niedostepny). Sa widoczne na karcie urzadzenia "Router Monitor"
    # od razu po instalacji - zero dodatkowej konfiguracji.
    async_add_entities(
        [
            RouterMonitorStatusSensor(entry),
            RouterMonitorSummarySensor(entry, "online"),
            RouterMonitorSummarySensor(entry, "offline"),
        ],
        update_before_add=False,
    )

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
    """Utrzymuje zestaw encji urzadzen zgodny z migawka runtime["devices"].

    Dla kazdego urzadzenia zarzadza glownym sensorem (status) oraz zestawem
    sensory-detali (IP, MAC, komentarz, interfejs, ostatni kontakt), dzieki
    ktorym karta urzadzenia pokazuje pelne dane bez klikania w encje.
    """
    runtime = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if not runtime:
        return
    devices: dict = runtime.get("devices") or {}
    entities: dict = runtime.setdefault("device_entities", {})
    details: dict = runtime.setdefault("detail_entities", {})
    registry = er.async_get(hass)
    dev_reg = dr.async_get(hass)

    # 1) encje urzadzen, ktorych juz nie ma w migawce -> usun.
    #    Usuniecie z rejestru encji wyzwala zdarzenie remove, a encja samousuwa
    #    sie cala (state machine + slownik platformy + rejestr) - bez "duchow".
    for mac in [m for m in entities if m not in devices]:
        ent = entities.pop(mac)
        if ent.entity_id is not None:
            registry.async_remove(ent.entity_id)
    for mac in [m for m in details if m not in devices]:
        for ent in details.pop(mac):
            if ent.entity_id is not None:
                registry.async_remove(ent.entity_id)

    # 2) encje dla nowo widzianych urzadzen. Szanujemy wylaczenia z UI, ale
    #    kazda encje osobno - wylaczenie jednego detalu nie blokuje reszty.
    add_cb = runtime.get("add_entities")
    new_ents: list = []
    fresh: set[str] = set()
    for mac in devices:
        if mac not in entities:
            main = RouterMonitorDeviceSensor(entry, mac)
            if not _is_disabled(registry, "sensor", main._attr_unique_id):
                entities[mac] = main
                new_ents.append(main)
                fresh.add(mac)
        have = {e._attr_unique_id for e in details.get(mac, [])}
        det: list = []
        for suffix, name, icon, field in DETAIL_SPECS:
            d = RouterMonitorDetailSensor(entry, mac, suffix, name, icon, field)
            if d._attr_unique_id in have:
                continue
            if _is_disabled(registry, "sensor", d._attr_unique_id):
                continue
            det.append(d)
            new_ents.append(d)
            fresh.add(mac)
        if det:
            details[mac] = details.get(mac, []) + det
    if add_cb is not None and new_ents:
        add_cb(new_ents)

    # 3) odswiez istniejace encje (ich dane sa czytane na zycwo z migawki).
    #    Nowo dodane w tej synchronizacji pomijamy - dostana stan przy dodawaniu,
    #    a ich wpisy w rejestrze moga jeszcze nie istniec.
    for mac in devices:
        _sync_device_name(dev_reg, mac, devices.get(mac))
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
        ent.async_write_ha_state()
    for mac, ents in list(details.items()):
        if mac in fresh:
            continue
        alive: list = []
        for e in ents:
            if e.registry_entry is None or e.registry_entry.disabled:
                continue  # wycieta/wylaczona encja: nie odswiezamy stanu
            e.async_write_ha_state()
            alive.append(e)
        if alive:
            details[mac] = alive
        else:
            details.pop(mac)


def _is_disabled(registry: er.EntityRegistry, platform: str, unique_id: str) -> bool:
    """Czy encja o tym unique_id zostala wylaczona w UI (szanujemy te decyzje)."""
    entity_id = registry.async_get_entity_id(DOMAIN, platform, unique_id)
    if entity_id is None:
        return False
    reg = registry.async_get(entity_id)
    return bool(reg is not None and reg.disabled)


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
            "urzadzenia_offline": s.get("urzadzenia_offline"),
            "lista_offline": s.get("lista_offline", []),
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
            runtime.setdefault("sensor_cb", []).append(self.async_write_ha_state)
            self.async_on_remove(self._clear_callback)
        self.async_write_ha_state()

    def _clear_callback(self) -> None:
        runtime = self._runtime()
        if runtime:
            cbs = runtime.get("sensor_cb") or []
            if self.async_write_ha_state in cbs:
                cbs.remove(self.async_write_ha_state)


class RouterMonitorSummarySensor(SensorEntity):
    """Podsumowanie integracji na karcie urzadzenia (od razu po instalacji).

    "Urzadzenia online" / "Urzadzenia offline" - liczba urzadzen w
    najswiezszej migawce pollingu; sensor offline ma rowniez atrybut
    `lista_offline` z opisami urzadzen ("nazwa (IP, sieci)").
    """

    _attr_should_poll = False
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "urz."

    def __init__(self, entry: ConfigEntry, kind: str) -> None:
        self._entry = entry
        self._kind = kind
        self._attr_name = "Urzadzenia online" if kind == "online" else "Urzadzenia offline"
        self._attr_icon = "mdi:lan-connect" if kind == "online" else "mdi:lan-disconnect"
        self._attr_unique_id = f"{entry.entry_id}_{kind}"

    def _runtime(self) -> dict:
        return self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id, {})

    def _devices(self) -> dict:
        return self._runtime().get("devices") or {}

    @property
    def native_value(self) -> int:
        devices = self._devices()
        if self._kind == "online":
            return sum(1 for d in devices.values() if d.get("online"))
        return sum(1 for d in devices.values() if not d.get("online"))

    @property
    def extra_state_attributes(self) -> dict:
        if self._kind != "offline":
            return {}
        return {"lista_offline": offline_summary(self._devices())}

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        runtime = self._runtime()
        if runtime:
            runtime.setdefault("sensor_cb", []).append(self.async_write_ha_state)
            self.async_on_remove(self._clear_callback)
        self.async_write_ha_state()

    def _clear_callback(self) -> None:
        runtime = self._runtime()
        if runtime:
            cbs = runtime.get("sensor_cb") or []
            if self.async_write_ha_state in cbs:
                cbs.remove(self.async_write_ha_state)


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


class RouterMonitorDetailSensor(SensorEntity):
    """Pojedynczy detal urzadzenia (IP / MAC / komentarz / interfejs / kontakt).

    Stan encji to wartosc danego pola z migawki pollingu, wiec na karcie
    urzadzenia jest od razu widoczny jako wiersz "nazwa + wartosc" (bez
    klikania w encje). Encja jest podpieta do tej samej karty co sensor
    statusu.
    """

    _attr_should_poll = False

    def __init__(
        self,
        entry: ConfigEntry,
        mac: str,
        suffix: str,
        name: str,
        icon: str,
        field: str,
    ) -> None:
        self._entry = entry
        self._mac = mac
        self._field = field
        self._attr_name = name
        self._attr_icon = icon
        self._attr_unique_id = f"{entry.entry_id}_{mac}{suffix}"

    def _runtime(self) -> dict:
        return self.hass.data.get(DOMAIN, {}).get(self._entry.entry_id, {})

    def _data(self) -> dict | None:
        """Najswiezsza migawka urzadzenia (None, gdy znika z widza routera)."""
        return (self._runtime().get("devices") or {}).get(self._mac)

    @property
    def device_info(self) -> dr.DeviceInfo:
        return build_device_info(self._entry, self._mac, self._data())

    @property
    def native_value(self) -> str:
        data = self._data() or {}
        if self._field == "last_seen_s":
            return format_age_s(data.get("last_seen_s"))
        value = data.get(self._field)
        if value is None or value == "":
            return "brak"
        return str(value)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        runtime = self._runtime()
        if self not in (runtime.get("detail_entities", {}).get(self._mac) or []):
            # Encje wycieto z migawki zanim zdazyla sie dodac (race z usunieciem).
            self.hass.async_create_task(self._async_remove_self())
            return
        self.async_write_ha_state()

    async def _async_remove_self(self) -> None:
        """Samousuniecie encji, ktorej dodanie wrocilo po usunieciu z migawki."""
        if self.hass is None or self.entity_id is None:
            return
        er.async_get(self.hass).async_remove(self.entity_id)
