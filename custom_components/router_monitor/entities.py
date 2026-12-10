"""Wspolne elementy encji integracji Router Monitor.

Kazde urzadzenie widoczne w routerze ma w Home Assistant wlasna karte
urzadzenia (rejestr device_registry). Encje sensora i przelacznika musza
wskazywac na ta sama karte, wiec buduja device_info ta sama funkcja.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo

from .const import CONF_HOST, DEFAULT_HOST, DOMAIN


def build_device_info(entry: ConfigEntry, mac: str, data: dict | None) -> DeviceInfo:
    """Karta urzadzenia w HA: nazwa, producent MikroTik, sieci, link do routera.

    Pelne dane urzadzenia (IP, MAC, komentarz, interfejs, ostatni kontakt)
    sa atrybutami encji sensora - karta urzadzenia pokazuje tylko podsumowanie.
    """
    host = (entry.data or {}).get(CONF_HOST, DEFAULT_HOST)
    data = data or {}
    return DeviceInfo(
        identifiers={(DOMAIN, mac)},
        name=data.get("name") or mac,
        manufacturer="MikroTik",
        model=data.get("network") or "",
        configuration_url=f"http://{host}",
    )