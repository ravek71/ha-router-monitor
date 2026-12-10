"""Czysta logika: pobieranie urzadzen z routera i wykrywanie zmian.

Bez zaleznosci od Home Assistant - cala logika jest tu, wiec mozna ja
protokolowac lokalnie (patrz test_scanner.py). Home Assistant tylko
wywoluja fetch_current() i detect_changes() oraz emituja zdarzenia.
"""
from __future__ import annotations

import re
import time
from typing import Any

from .const import (
    EVENT_DEVICE_OFFLINE,
    EVENT_DEVICE_ONLINE,
    EVENT_NEW_DEVICE,
    LAN_PREFIXES,
    PRUNE_DAYS,
)


# ---------------------------
#   Pomocnicze
# ---------------------------
def parse_last_seen(text: Any) -> int | None:
    """Zamienia 'last-seen' z routera (np. '14w22h9m39s') na sekundy.

    Zwraca None gdy wartosc jest pusta / 'unknown'.
    """
    if text is None:
        return None
    s = str(text).strip().lower()
    if not s or s in ("unknown", "none", "-"):
        return None
    m = re.fullmatch(r"(?:(\d+)w)?(?:(\d+)d)?(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?", s)
    if not m or not any(m.groups()):
        return None
    w, d, h, mi, sec = (int(x) if x else 0 for x in m.groups())
    return (((w * 7 + d) * 24 + h) * 60 + mi) * 60 + sec


def is_lan_ip(ip: Any) -> bool:
    """Czy adres nalezy do jednej z monitorowanych sieci (LAN/IoT/GUEST)."""
    return bool(ip) and str(ip).startswith(LAN_PREFIXES)


def network_label(ip: Any, interface: Any = "") -> str:
    """Etykieta sieci na podstawie adresu IP (fallback: nazwa interfejsu)."""
    ip = str(ip or "")
    if ip.startswith("192.168.88."):
        return "LAN"
    if ip.startswith("192.168.10."):
        return "IoT"
    if ip.startswith("192.168.20."):
        return "GUEST"
    iface = str(interface or "").lower()
    if "guest" in iface or "vlan20" in iface:
        return "GUEST"
    if "iot" in iface or "vlan10" in iface:
        return "IoT"
    if "bridge" in iface:
        return "LAN"
    return "INNA"


def _valid_mac(mac: Any) -> bool:
    mac = str(mac or "").strip()
    if not mac or "?" in mac or mac.lower() in ("unknown", ""):
        return False
    if mac.lower() == "00:00:00:00:00:00":
        return False
    return True


def _lease_name(lease: dict) -> str:
    """Nazwa dzierawy: host-name, a jak pusty/'?' to comment (czesc przed '#')."""
    hn = str(lease.get("host-name") or "").strip()
    if hn and hn not in ("?", "unknown", "*"):
        return hn
    comment = str(lease.get("comment") or "").strip()
    if comment:
        return comment.split("#", 1)[0].strip() or hn or "?"
    return hn or "?"


def offline_summary(snapshot: dict[str, dict]) -> list[str]:
    """Opisy urzadzen offline z migawki ("nazwa (IP, siec)") - do podsumowan.

    Czysta logika prezentacji - testowalna lokalnie bez Home Assistant.
    """
    out: list[str] = []
    for dev in snapshot.values():
        if not dev.get("online"):
            name = dev.get("name") or dev.get("mac")
            ip = dev.get("ip") or "brak IP"
            net = dev.get("network") or "?"
            out.append(f"{name} ({ip}, {net})")
    return out


def format_age_s(seconds: Any) -> str:
    """Ludzki format wieku rekordu (np. '45s', '14 min', '3h 12min', '2d 5h').

    Czysta logika prezentacji - testowalna lokalnie bez Home Assistant.
    """
    if seconds is None:
        return "brak danych"
    seconds = int(seconds)
    if seconds < 0:
        seconds = 0
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60} min"
    if seconds < 86400:
        return f"{seconds // 3600}h {(seconds % 3600) // 60}min"
    return f"{seconds // 86400}d {(seconds % 86400) // 3600}h"


def parse_list(text: Any) -> list[str]:
    """'a, b; c' -> ['a', 'b', 'c'] (lowercase, pomija puste)."""
    if not text:
        return []
    return [x.strip().lower() for x in re.split(r"[,\n;]+", str(text)) if x.strip()]


def matches(specs: list[str], dev: dict) -> bool:
    """Dopasowanie urzadzenia do listy.

    - wpis zawierajacy ':' traktowany jako MAC (dokladny, bez wzgledu na wielkosc),
    - pozostale wpisy jako substring w (name, ip, comment, interface).
    """
    if not specs:
        return False
    mac = str(dev.get("mac", "")).lower()
    hay = " ".join(
        str(dev.get(k, "") or "").lower() for k in ("name", "ip", "comment", "interface")
    )
    for spec in specs:
        spec = str(spec).strip().lower()
        if not spec:
            continue
        if ":" in spec:
            if spec == mac:
                return True
        elif spec in hay:
            return True
    return False


# ---------------------------
#   Pobieranie stanu z routera
# ---------------------------
def fetch_current(api) -> dict[str, dict]:
    """Zwraca {mac: device} zebrane z dzieraw DHCP + tabeli ARP.

    Tylko urzadzenia z sieci LAN/IoT/GUEST (odfiltrowany WAN i obce sieci).
    Dzierzawe DHCP sa zrodlem AUTHORITY (mac, ip, nazwa, interfejs);
    ARP uzupelnia urzadzenia ze statycznym IP, ktorych nie ma w dzierawach.
    """
    leases = list(api("/ip/dhcp-server/lease/print"))
    arp = list(api("/ip/arp/print"))
    try:
        servers = list(api("/ip/dhcp-server/print"))
    except Exception:
        servers = []
    server_iface = {str(s.get("name", "")): str(s.get("interface", "")) for s in servers}

    devices: dict[str, dict] = {}

    # --- dzierawy DHCP ---
    for lease in leases:
        if str(lease.get("disabled", "")).lower() in ("true", "yes"):
            continue
        # active-mac-address wygrywa, gdy klient ma inny MAC niz rezerwacja
        mac = str(lease.get("active-mac-address") or "").strip()
        if not _valid_mac(mac):
            mac = str(lease.get("mac-address") or "").strip()
        if not _valid_mac(mac):
            continue
        mac = mac.upper()

        ip = str(lease.get("address") or "").strip()
        if ip.lower() == "unknown":
            ip = ""
        if not ip:
            active = str(lease.get("active-address") or "").strip()
            if active.lower() != "unknown":
                ip = active

        iface = server_iface.get(str(lease.get("server", "")), "")
        devices[mac] = {
            "mac": mac,
            "ip": ip,
            "name": _lease_name(lease),
            "comment": str(lease.get("comment") or ""),
            "interface": iface,
            "source": "dhcp",
            "status": str(lease.get("status") or ""),
            "last_seen_s": parse_last_seen(lease.get("last-seen")),
            "dynamic": str(lease.get("dynamic", "")).lower() not in ("false", "no", ""),
        }

    # --- ARP (uzupelnienie: statyczne IP bez dzierawy) ---
    for entry in arp:
        if str(entry.get("invalid", "")).lower() in ("true", "yes"):
            continue
        if str(entry.get("disabled", "")).lower() in ("true", "yes"):
            continue
        mac = str(entry.get("mac-address") or "").strip().upper()
        if not _valid_mac(mac):
            continue
        ip = str(entry.get("address") or "").strip()
        if not is_lan_ip(ip):
            continue  # pomijamy WAN / obce sieci
        if mac in devices:
            continue  # mamy juz pelne dane z DHCP
        devices[mac] = {
            "mac": mac,
            "ip": ip,
            "name": "",
            "comment": "",
            "interface": str(entry.get("interface") or ""),
            "source": "arp",
            "status": "",
            "last_seen_s": None,
            "dynamic": None,
        }

    return devices


# ---------------------------
#   Migawka urzadzen dla encji HA
# ---------------------------
def device_snapshot(current: dict[str, dict], offline_after_s: int) -> dict[str, dict]:
    """Migawka biezaco widocznych urzadzen do encji HA (klucz: MAC).

    Kazdy wpis: mac, ip, name (wyswietlana: host-name lub comment, fallback MAC),
    network, source, comment, interface, status, online (bool), last_seen_s.
    Czysta funkcja - bez zaleznosci od Home Assistant (testowalna lokalnie).
    """
    snap: dict[str, dict] = {}
    for mac, dev in current.items():
        name = str(dev.get("name") or "").strip()
        if name in ("", "?"):
            name = mac
        snap[mac] = {
            "mac": mac,
            "ip": dev.get("ip", ""),
            "name": name,
            "network": network_label(dev.get("ip"), dev.get("interface")),
            "source": dev.get("source", ""),
            "comment": dev.get("comment", ""),
            "interface": dev.get("interface", ""),
            "status": dev.get("status", ""),
            "online": _is_fresh(dev, offline_after_s),
            "last_seen_s": dev.get("last_seen_s"),
        }
    return snap


# ---------------------------
#   Wykrywanie zmian
# ---------------------------
def _is_fresh(dev: dict, offline_after_s: int) -> bool:
    """Czy urzadzenie uznajemy za 'zywe' (swiezo widziane)."""
    if dev.get("source") == "arp":
        return True  # swiezy wpis ARP = urzadzenie przy sieci
    ls = dev.get("last_seen_s")
    return ls is not None and ls <= offline_after_s


def detect_changes(
    known: dict[str, dict],
    current: dict[str, dict],
    *,
    exclude_new: Any,
    watch_offline: Any,
    offline_after_s: int,
    baseline: bool,
    muted: Any = frozenset(),
) -> tuple[list[tuple[str, dict]], bool]:
    """Porownuje persistentzny 'known' z biezacym 'current'.

    MUTUJE 'known' in-place (aktualizuje last_seen, dodaje/usuwa wpisy).
    Zwraca (events, changed):
      events  - lista krotek (event_type, payload) do wydania przez HA,
      changed - True gdy 'known' zmienil strukture (zapis do Store).

    exclude_new / watch_offline moga byc lista lub surowym tekstem (parse_list).
    watch_offline: PUSTA lista = alarm offline dla wszystkich urzadzen;
    niepusta = tylko dla pasujacych wpisow.
    baseline=True => pierwsze uruchomienie: tylko zapisujemy stan, bez alarmow.
    muted - zbior MAC-ow wyciszonych przelacznikiem w UI: dla nich nie generujemy
    alarmow 'nowe urzadzenie' ani 'offline' (i nie ustawiamy flagi offline_alerted,
    wiec po odkyciszeniu urzadzenie znow regularnie alarmuje). Powrot 'online' nie
    jest wyciszany (zamyka pete po wczesniejszym alaromie offline).
    """
    now = int(time.time())
    exclude_specs = exclude_new if isinstance(exclude_new, list) else parse_list(exclude_new)
    watch_specs = watch_offline if isinstance(watch_offline, list) else parse_list(watch_offline)
    muted = set(muted) if muted else set()

    events: list[tuple[str, dict]] = []
    changed = False

    # --- urzadzenia obecne (nowe lub znane) ---
    for mac, dev in current.items():
        net = network_label(dev["ip"], dev["interface"])
        fresh = _is_fresh(dev, offline_after_s)

        if mac not in known:
            known[mac] = {
                "first_seen": now,
                "last_seen": now,
                "last_ip": dev["ip"],
                "last_name": dev["name"],
                "network": net,
                "source": dev["source"],
                "offline_alerted": False,
                # debounce ARP tylko poza baseline - baseline ma byc calkowicie cichy
                "pending_arp": dev["source"] == "arp" and not baseline,
            }
            changed = True
            # Nowe urzadzenie -> alarm (poza baseline / czarna lista / wyciszenie / ARP do potwierdzenia)
            if not baseline and not matches(exclude_specs, dev) and mac not in muted:
                if dev["source"] == "dhcp":
                    events.append((EVENT_NEW_DEVICE, {
                        "mac": mac, "ip": dev["ip"], "name": dev["name"],
                        "interface": dev["interface"], "source": dev["source"], "network": net,
                    }))
                # source == arp: alarm do kolejnego polla (debounce przeciw "duchom" ARP)
        else:
            k = known[mac]
            k["last_seen"] = now
            k["last_ip"] = dev["ip"]
            k["last_name"] = dev["name"]
            k["network"] = net

            # ARP potwierdzony w kolejnym pollu -> alert 'nowe'
            if k.get("pending_arp"):
                k["pending_arp"] = False
                changed = True
                if not baseline and not matches(exclude_specs, dev) and mac not in muted:
                    events.append((EVENT_NEW_DEVICE, {
                        "mac": mac, "ip": dev["ip"], "name": dev["name"],
                        "interface": dev["interface"], "source": dev["source"], "network": net,
                    }))

            # Powrot po alarce o rozlaczeniu (tylko gdy urzadzenie naprawde zywje)
            if k.get("offline_alerted") and fresh:
                k["offline_alerted"] = False
                changed = True
                events.append((EVENT_DEVICE_ONLINE, {
                    "mac": mac, "ip": dev["ip"], "name": dev["name"], "network": net,
                }))

    # --- urzadzenia rozlaczone ---
    for mac, k in list(known.items()):
        if k.get("offline_alerted"):
            continue  # juz alertowalismy - nie dublujemy

        if mac in current:
            dev = current[mac]
            ls = dev.get("last_seen_s")
            # dzierawa jest, ale router dawno jej nie widzial -> offline
            if ls is not None and ls > offline_after_s and not _is_fresh(dev, offline_after_s):
                # pusta watchlista = alarm dla wszystkich urzadzen
                if not baseline and (not watch_specs or matches(watch_specs, dev)) and mac not in muted:
                    k["offline_alerted"] = True
                    changed = True
                    events.append((EVENT_DEVICE_OFFLINE, {
                        "mac": mac, "ip": dev["ip"], "name": dev["name"],
                        "interface": dev["interface"],
                        "network": network_label(dev["ip"], dev["interface"]),
                        "last_seen_s": ls, "last_seen_h": round(ls / 3600, 1),
                        "note": "stale_lease",
                    }))
        else:
            # zniknal z tablic - jesli to "duch" ARP, usuwamy bez alarmu
            if k.get("pending_arp"):
                del known[mac]
                changed = True
                continue
            # realnie zniknal (wygasla dzierawa / brak ARP) -> offline (backstop)
            pseudo = {"mac": mac, "ip": k.get("last_ip", ""), "name": k.get("last_name", ""),
                      "comment": "", "interface": ""}
            # pusta watchlista = alarm dla wszystkich urzadzen
            if not baseline and (not watch_specs or matches(watch_specs, pseudo)) and mac not in muted:
                k["offline_alerted"] = True
                changed = True
                events.append((EVENT_DEVICE_OFFLINE, {
                    "mac": mac, "ip": k.get("last_ip", ""), "name": k.get("last_name", ""),
                    "interface": "", "network": k.get("network", "INNA"),
                    "last_seen_s": None, "last_seen_h": None, "note": "no_lease_no_arp",
                }))

    # --- czyszczenie bardzo starych rekordow (ochrona przed rosnieciem pamieci) ---
    cutoff = now - PRUNE_DAYS * 86400
    for mac in list(known.keys()):
        if known[mac].get("last_seen", 0) < cutoff:
            del known[mac]
            changed = True

    return events, changed
