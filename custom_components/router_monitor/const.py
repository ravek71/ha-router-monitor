"""Router Monitor - stale i nazwy zdarow."""
from __future__ import annotations

DOMAIN = "router_monitor"

# Zdarzenia emittedowane przez integracje
EVENT_NEW_DEVICE = "router_monitor_new_device"
EVENT_DEVICE_OFFLINE = "router_monitor_device_offline"
EVENT_DEVICE_ONLINE = "router_monitor_device_online"

# Klucze config entry (data)
CONF_HOST = "host"
CONF_PORT = "port"
CONF_USERNAME = "username"
CONF_PASSWORD = "password"

# Klucze opcji (options)
CONF_EXCLUDE_NEW = "exclude_new"
CONF_WATCH_OFFLINE = "watch_offline"
CONF_OFFLINE_AFTER_MIN = "offline_after_min"
CONF_POLL_INTERVAL = "poll_interval"

# Wartosci domyslne
DEFAULT_HOST = "192.168.88.1"
DEFAULT_PORT = 8728
DEFAULT_OFFLINE_AFTER_MIN = 18
DEFAULT_POLL_INTERVAL = 60

# Prefiksy adresacji trzech sieci (do odfiltrowania WAN / obcych sieci)
LAN_PREFIXES = ("192.168.88.", "192.168.10.", "192.168.20.")

# Ile dni trzymamy w pamieci MAC-e widzianych urzadzen (zeby "powrot" nie byl "nowy")
PRUNE_DAYS = 90

# Store (persistencja miedzy restartami)
STORE_VERSION = 1
