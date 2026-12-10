"""Router Monitor - wykrywanie nowych i rozlaczonych urzadzen w sieciach.

Integracja odpytuje MikroTik po API (read-only), porownuje stan z persistentna
pamiecia MAC-ow i emituje zdarzenia:
  - router_monitor_new_device      (nowe urzadzenie w sieci)
  - router_monitor_device_offline  (urzadzenie z listy observation przestalo odpowiadac)
  - router_monitor_device_online   (urzadzenie po alarmie offline znow zywje)

Kazde urzadzenie widoczne w routerze ma wlasna karte urzadzenia w HA:
encje sensor (stan online/offline + atrybuty IP/MAC/nazwa) oraz przelacznik
wyciszajacy alerty tego urzadzenia - patrz sensor.py i switch.py.

Listy (czarna lista nowych / lista observation) konfigurowane sa w opcjach
integracji (UI). Autoryzacja: istniejacy read-only user routera.
"""
from __future__ import annotations

import logging
from datetime import timedelta

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from . import scanner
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
    EVENT_DEVICE_OFFLINE,
    EVENT_NEW_DEVICE,
    STORE_VERSION,
)

LOGGER = logging.getLogger(__package__)

PLATFORMS = ["sensor", "switch"]


# ---------------------------
#   Setup / unload
# ---------------------------
async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Wlacza domene (config flow obsluguje reszte)."""
    hass.data.setdefault(DOMAIN, {})
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Uruchamia monitoring dla jednego routera (jednego config entry)."""
    hass.data.setdefault(DOMAIN, {})

    store = Store(hass, key=f"{DOMAIN}_{entry.entry_id}", version=STORE_VERSION)
    stored = await store.async_load() or {}
    known: dict = stored.get("known", {})
    muted: set = set(stored.get("muted", []))

    runtime: dict = {
        "known": known,
        "store": store,
        "summary": {},
        "sensor_cb": [],
        # migawka urzadzen dla encji HA + mechanizm ich synchronizacji
        "devices": {},
        "device_entities": {},
        "detail_entities": {},
        "devices_cb": None,
        "add_entities": None,
        # przelaczniki wyciszajace alerty urzadzen (persystencja w Store)
        "muted": muted,
        "switch_entities": {},
        "switches_cb": None,
        "add_switches": None,
        "consecutive_failures": 0,
    }
    hass.data[DOMAIN][entry.entry_id] = runtime

    async def _poll(*_args) -> None:
        await _run_poll(hass, entry, runtime)

    # Pierwsze polowanie (nie blokujemy setupu przy niedostepnym routerze)
    try:
        await _run_poll(hass, entry, runtime)
    except Exception as err:  # noqa: BLE001
        LOGGER.warning("Pierwsze polowanie nie powiodlo sie: %s", err)

    interval = _poll_interval(entry)
    entry.async_on_unload(async_track_time_interval(hass, _poll, timedelta(seconds=interval)))
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Zwalnia platformy i czysci runtime."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return unloaded


async def _async_options_updated(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Przeladowanie przy kazdej zmianie opcji (lista, progi, interwal)."""
    await hass.config_entries.async_reload(entry.entry_id)


# ---------------------------
#   Petla pollingu
# ---------------------------
def _poll_interval(entry: ConfigEntry) -> int:
    try:
        return max(15, int(entry.options.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)))
    except (TypeError, ValueError):
        return DEFAULT_POLL_INTERVAL


def _offline_after_s(entry: ConfigEntry) -> int:
    try:
        minutes = max(5, int(entry.options.get(CONF_OFFLINE_AFTER_MIN, DEFAULT_OFFLINE_AFTER_MIN)))
    except (TypeError, ValueError):
        minutes = DEFAULT_OFFLINE_AFTER_MIN
    return minutes * 60


async def _run_poll(hass: HomeAssistant, entry: ConfigEntry, runtime: dict) -> None:
    """Jeden cykl: pobranie -> detekcja -> zdarzenia -> zapis -> aktualizacja sensora."""
    import librouteros

    baseline = not runtime["known"]

    def _blocking() -> tuple[list, bool, int, dict]:
        cfg = entry.data
        api = None
        try:
            api = librouteros.connect(
                cfg.get(CONF_HOST, DEFAULT_HOST),
                cfg.get(CONF_USERNAME, ""),
                cfg.get(CONF_PASSWORD, ""),
                port=int(cfg.get(CONF_PORT, DEFAULT_PORT)),
                timeout=10,
                encoding="utf-8",
            )
            current = scanner.fetch_current(api)
        finally:
            if api is not None:
                try:
                    api.close()
                except Exception:  # noqa: BLE001
                    pass

        events, changed = scanner.detect_changes(
            runtime["known"],
            current,
            exclude_new=entry.options.get(CONF_EXCLUDE_NEW, ""),
            watch_offline=entry.options.get(CONF_WATCH_OFFLINE, ""),
            offline_after_s=_offline_after_s(entry),
            baseline=baseline,
            muted=set(runtime["muted"]),
        )
        snap = scanner.device_snapshot(current, _offline_after_s(entry))
        return events, changed, len(current), snap

    try:
        events, changed, current_count, snap = await hass.async_add_executor_job(_blocking)
    except Exception as err:  # noqa: BLE001
        runtime["consecutive_failures"] = int(runtime.get("consecutive_failures", 0)) + 1
        if runtime["consecutive_failures"] in (1, 6, 30):  # ogranicz spam logow
            LOGGER.warning("Router nieosiagalny (probe %s): %s", runtime["consecutive_failures"], err)
        summary = dict(runtime.get("summary", {}))
        summary.update({"last_error": str(err), "last_poll": dt_util.utcnow().isoformat()})
        runtime["summary"] = summary
        _refresh_views(runtime)
        return

    runtime["consecutive_failures"] = 0
    runtime["devices"] = snap

    # Emisja zdarzen na petli HA
    last_new = runtime.get("summary", {}).get("last_new")
    last_offline = runtime.get("summary", {}).get("last_offline")
    for ev_type, payload in events:
        hass.bus.async_fire(ev_type, payload)
        if ev_type == EVENT_NEW_DEVICE:
            last_new = payload
        elif ev_type == EVENT_DEVICE_OFFLINE:
            last_offline = payload

    # Przytnij liste wyciszonych o MAC-e, ktorych juz nie ma w pamieci (>90 dni)
    runtime["muted"] &= set(runtime["known"])

    if changed:
        await _save_store(runtime)

    offline_list = scanner.offline_summary(snap)
    runtime["summary"] = {
        "known_count": len(runtime["known"]),
        "current_count": current_count,
        "last_poll": dt_util.utcnow().isoformat(),
        "last_new": last_new,
        "last_offline": last_offline,
        "watched": scanner.parse_list(entry.options.get(CONF_WATCH_OFFLINE, "")),
        "excluded": scanner.parse_list(entry.options.get(CONF_EXCLUDE_NEW, "")),
        "offline_after_min": _offline_after_s(entry) // 60,
        # podsumowanie dla karty dashboard (patrz dashboard/podsumowanie.yaml)
        "urzadzenia_offline": len(offline_list),
        "lista_offline": offline_list,
        "last_error": None,
    }
    _refresh_views(runtime, devices=True)


async def _save_store(runtime: dict) -> None:
    """Zapisuje znane MAC-i oraz liste wyciszonych do Store (persystencja)."""
    await runtime["store"].async_save(
        {
            "version": STORE_VERSION,
            "known": runtime["known"],
            "muted": sorted(runtime["muted"]),
        }
    )


@callback
def _refresh_views(runtime: dict, *, devices: bool = False) -> None:
    """Po pollingu odswieza widoki integracji.

    Sensor statusu odswieza sie zawsze; encje urzadzen i przelaczniki
    (devices=True) tylko po udanym pollingu, gdy runtime["devices"] jest juz
    zaktualizowana.
    """
    callbacks = list(runtime.get("sensor_cb") or [])
    if devices:
        callbacks.append(runtime.get("devices_cb"))
        callbacks.append(runtime.get("switches_cb"))
    for cb in callbacks:
        if cb is None:
            continue
        try:
            cb()
        except Exception:  # noqa: BLE001
            LOGGER.exception("Nie udalo sie odswierzyc widoku integracji")
