# router_monitor

Custom integracja Home Assistant do monitorowania urzadzen w sieciach
MikroTik (LAN / IoT / GUEST): alarmy push o NOWYCH urzadzeniach oraz o
urzadzeniach z listy obserwacji, ktore sie rozlaczily.

Wykrywanie dzieje sie bezposrednio po API routera (wylycznie odczyt, na
koncie tylko-do-odczytu typu `check_api`). Zero zmian w konfiguracji
routera, zero processow zewnetrznych - cala logika zyje w Home Assistant.

## Funkcje

- Zdarzenia integracji (kazde mozna podlaczyc pod wlasna automatyzacje):
  - `router_monitor_new_device` - nowe urzadzenie w sieci,
  - `router_monitor_device_offline` - urzadzenie z listy obserwacji
    rozlaczyl sie,
  - `router_monitor_device_online` - urzadzenie po alarce offline znow zyje.
- NOWE urzadzenia: alarmuja wszystkie poza czarna lista (`exclude_new`).
- OFFLINE: alarm domyslnie po 18 minutach bez kontaktu. Pusta lista
  obserwacji = alarm dla WSZYSTKICH urzadzen; pojedyncze urzadzenia
  wyciszasz przelacznikiem `Monitorowanie` na karcie urzadzenia.
- Pierwsze polowanie po instalacji jest calkowicie ciche (baseline), wiec
  po restarcie HA nie ma burzy powiadomien.
- Pamiec znanych MAC-ow trwala (`.storage/router_monitor_<entry_id>`);
  powrot znanego urzadzenia nie jest traktowany jako nowe.
- Urzadzenia widoczne tylko w tabeli ARP sa potwierdzane w dwoch pollach
  (ochrona przed "duchami" ARP).
- Kazde urzadzenie widoczne w routerze ma wlasna **karte urzadzenia** w HA:
  encje sensor (stan `online`/`offline` + atrybuty IP, MAC, nazwa, siec,
  zrodlo, komentarz, interfejs, czas ostatniego kontaktu), sensory-detale
  (IP, MAC, komentarz, interfejs, ostatni kontakt widoczne od razu na
  karcie) oraz przelacznik `Monitorowanie` wyciszajacy alerty tego
  urzadzenia (patrz: Karta urzadzenia i przelacznik monitorowania).
- Encja diagnostyczna "Status monitorowania" (liczba urzadzen, ostatnie
  zdarzenia, blad polaczenia).

## Instalacja (HACS / Marketplace)

W Home Assistant 2026.11+ integracje instaluje sie rowniez przez wbudowany
**Marketplace** (Ustawienia -> Marketplace -> trzy kropki -> Custom
repositories) - repozytorium jest zgodne z obu sciezkami.

1. HACS (lub Marketplace) -> trzy kropki w prawym gornym rogu -> **Custom repositories**.
2. URL: `https://github.com/ravek71/ha-router-monitor`,
   kategoria: **Integration**, przycisk ADD.
3. Na liscie integracji wyszukaj **Router Monitor** -> Download -> Install.
4. **Restart Home Assistant** (Ustawienia -> System -> Restart).
5. Ustawienia -> Urzadzenia i uslugi -> Dodaj integracje -> "Router Monitor":
   host i port API routera, login i haslo konta tylko-do-odczytu.
   Integracja weryfikuje polaczenie przed zapisem.
6. Odczekaj ~1 min (pierwsze, ciche polowanie).

## Instalacja reczna (bez HACS)

Skopiuj folder `custom_components/router_monitor` do
`/config/custom_components/router_monitor` na serwerze HA (np. przez
Studio Code Server) i zrestartuj HA. Struktura docelowa:

```
/config/custom_components/router_monitor/
    __init__.py
    config_flow.py
    const.py
    entities.py
    manifest.json
    scanner.py
    sensor.py
    switch.py
    translations/
        pl.json
        en.json
```

## Opcje integracji (UI)

- `exclude_new` - czarna lista: te urzadzenia NIE beda alertowane jako nowe.
- `watch_offline` - lista obserwacji; PUSTA lista = alarm OFFLINE dla
  wszystkich urzadzen (domyslnie). Wpis na liscie zaweza alerty offline
  tylko do pasujacych urzadzen.
- `offline_after_min` - prog braku kontaktu (domyslnie 18).
- `poll_interval` - interwal odpytywania routera (domyslnie 60 s).

Format list: przecinki lub Enter jako separator.

- wpis z dwukropkiem (np. `AA:BB:CC:DD:EE:FF`) = dokladny MAC,
- pozostale wpisy = dopasowanie czesciowe po nazwie / IP / komentarzu /
  interfejsie (bez wzgledu na wielkosc liter).

Przyklad watchlisty: `serwer, drukarka, camera`
Przyklad czarnej listy: `telefon-goscia` (urzadzenia z randomizowanym MAC).

Uwaga o progu 18 min: gdy lease-time DHCP rowny jest 30 min, zdrowy klient
odnawia dzierawe co ~15 min, wiec `last-seen` nie przekracza ~15 min i
prog 18 min jest najnizszym rzetelnym progiem. Jesli skrocisz lease-time
na routerze (np. do 10 min), mozna ustalic prog 8 min.

## Encje urzadzen

Kazde urzadzenie widoczne w routerze (dzierawy DHCP + tabela ARP) dostaje
wlasna encje sensor `sensor.<nazwa>`:

- **stan**: `online` / `offline` - offline oznacza dzierawe DHCP, ktorej
  `last-seen` przekrocyla prog `offline_after_min`; urzadzenia widoczne
  tylko w tabeli ARP sa `online`, dopuki sa w tabeli ARP;
- **atrybuty**: `mac`, `ip`, `nazwa`, `siec` (LAN/IoT/GUEST), `zrodlo`
  (`dhcp`/`arp`), `komentarz`, `interfejs`, `monitorowane` (czy przelacznik
  nie wyciszyl alarmow) oraz `ostatni_kontakt_s` (tylko dla dzieraw DHCP -
  liczba sekund od ostatniego kontaktu).
- **sensory-detale**: obok sensora statusu kazde urzadzenie dostaje rowniez
  5 encji (`Adres IP`, `Adres MAC`, `Komentarz`, `Interfejs`, `Ostatni
  kontakt`), ktorych stanem jest wartosc danego pola - dzieki temu pelne
  dane sa widoczne od razu na karcie urzadzenia (patrz: Karta urzadzenia
  i przelacznik monitorowania).

Encje sa synchronizowane z kazdym pollingu: urzadzenie, ktore zniknie z
widza routera, traci encje (czyste usuniecie z platformy i rejestru, bez
osieroczonych sladow), a nowe urzadzenie dostaje encje natychmiast.
`entity_id` jest wyprowadzane z nazwy urzadzenia (bez nazwy - z MAC-a)
i po zalozeniu encji pozostaje stale, nawet gdy nazwa sie zmieni.

**Wyciszanie encji**: jesli wylaczysz encje urzadzenia w UI (Ustawienia ->
Urzadzenia i uslugi -> encja -> Wylacz), integracja nie przywroci jej
automatycznie - szanujemy ta decyzje. Same *usuniecie* encji z UI nie jest
trwale (kolejne polowanie ja odtworzy, bo zakladamy, ze kazde urzadzenie
ma byc widoczne), wiec do wyciszania uzywaj wylaczenia, nie usuniecia.

## Karta urzadzenia i przelacznik monitorowania

Kazde urzadzenie ma w Home Assistant wlasna **karte urzadzenia**
(Urzadzenia -> lista urzadzen), wyposazona w:

- **Informacje o urzadzeniu**: nazwa odswiezana na zywo (z host-name
  routera), producent `MikroTik`, model = siec (LAN/IoT/GUEST) oraz link
  `configuration_url` do routera;
- **encje sensor** - status `online`/`offline` z pelnymi atrybutami
  (patrz: Encje urzadzen);
- **sensory-detale** - `Adres IP`, `Adres MAC`, `Komentarz`, `Interfejs`
  oraz `Ostatni kontakt`: kazdy jako osobny wiersz na karcie (nazwa +
  wartosc), wiec pelne dane sa widoczne bez klikania w encje. Puste pola
  pokazuja `brak`, a `Ostatni kontakt` w formacie `45s` / `14 min` /
  `3h 12min` / `2d 5h` (dla wpism tylko z tabeli ARP: `brak danych`);
- **przelacznik `Monitorowanie`** - wylaczenie go wycisza alerty tego
  urzadzenia (`router_monitor_new_device` i `router_monitor_device_offline`);
  encja sensor i jej status zostaja widoczne. Stan przelacznika jest
  persystowany i przetrwa restart HA.

Przelacznik dziala niezaleznie od list `exclude_new` / `watch_offline` -
to najprostszy sposob na wyciszenie pojedynczego urzadzenia (np. goscia
z randomizowanym MAC). Wyciszenie nie wplywa na detekcje - urzadzenie
dalej jest ewidencjonowane w pamieci MAC-ow, wiec po wlaczeniu przelacznika
znow beda alerty zgodnie z listami. Urzadzenia przemianowane wlasnie w UI
(name_by_user) zachowuja wlasna nazwe karty.

## Podsumowanie (wbudowane w integracje)

Od razu po instalacji karta urzadzenia "Router Monitor" zawiera
sensory podsumowania - zero dodatkowej konfiguracji:

- **Urzadzenia online** / **Urzadzenia offline** - liczba urzadzen
  w najswiezszej migawce pollingu;
- sensor offline ma atrybut `lista_offline` - opisy urzadzen
  "nazwa (IP, sieci)";
- **Status monitorowania** - liczba widocznych urzadzen, ostatnie
  nowe / rozlaczone urzadzenie, blad polaczenia.

### Opcjonalne karty na pulpicie

- **Jeden kafelek** (liczby): [`dashboard/podsumowanie_kafelek.yaml`](dashboard/podsumowanie_kafelek.yaml)
  - karta `entities` z trzema sensormi podsumowania; wklej:
    Dashboard -> Edytuj -> Dodaj karte -> Reczna / Manual -> YAML.
- **Karta markdown** (lista offline + zdarzenia):
  [`dashboard/podsumowanie.yaml`](dashboard/podsumowanie.yaml) - pokazuje
  te same dane rozszerzone o liste urzadzen offline i ostatnie zdarzenia.

## Automacje

Jedna automatyzacja z 3 wyzwalaczami zdarzen, gotowa do wklejenia w UI
(Ustawienia -> Automatyzacje -> Edytuj w YAML):
[`automations/router_monitor_alerty.yaml`](automations/router_monitor_alerty.yaml):

1. nowe urzadzenie -> push na telefon,
2. urzadzenie monitorowane stalo sie OFFLINE -> push,
3. urzadzenie monitorowanie wrocilo ONLINE -> push.

Wyciszanie dziala w integracji: urzadzenie z wlaczonym przelacznikiem
`Monitorowanie` nie generuje zdarzen `new_device` / `device_offline`,
wiec automatyzacje nie potrzebuja zadnych warunkow. Wymagaja podmiany
`notify.mobile_app_TWOJEJ_TELEFON` na wlasna encje powiadomien.

## Jak to dziala

- Zrodlo glowne: dzierawy DHCP (MAC, IP, nazwa, `last-seen`, interfejs
  serwera DHCP -> etykieta sieci LAN/IoT/GUEST). Tabela ARP uzupelnia
  urzadzenia ze statycznym IP.
- Offline sygnal 1 (`stale_lease`): dzierawa istnieje, ale `last-seen`
  przekracza prog.
- Offline sygnal 2 (`no_lease_no_arp`): urzadzenie zniknelo z obu tablic.
- Powrot kasuje flage alarmu i wysyila `device_online`; alarm offline
  nigdy sie nie dubluje.
- Cala logika jest w `scanner.py`, bez zaleznosci od Home Assistant
  (mozna ja testowac lokalnie).

## Wersjonowanie i aktualizacje

Integracja wersjonowana tagami git (`vX.Y.Z`) i kluczem `version` w
`manifest.json`. Przy aktualizacji: oba podbic i wypchnac tag - HACS /
Marketplace pozniej zaproponuja aktualizacje.

## Bezpieczenstwo

Integracja wykonuje wylcznie komendy odczytu:

```
/ip/dhcp-server/lease/print
/ip/arp/print
/ip/dhcp-server/print
/system/resource/print
```

Nie zmienia absolutnie niczego na routerze. Dane logowania trzymane sa
w config entry Home Assistant (nigdy w repozytorium).