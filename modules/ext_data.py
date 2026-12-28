"""
HomeOS extended_dashboard — modules/ext_data.py
Couche de lecture de données pour l'ensemble des onglets : extended_dashboard
n'a aucune connexion externe, il lit exclusivement data/cache.db (alimentée
par le processus indépendant data_broker).

Deux familles de fonctions :
  - Agrégation pure (aggregate_daily_ohlc, rollup_monthly, rollup_yearly) —
    aucune I/O, testables avec des données synthétiques.
  - Lecture DB (room_series, weather_series, plant_series, enedis_rows,
    network_series, list_rooms, list_plants) — fines enveloppes autour de
    data_cache.read_history() / .read().
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from datetime import date, datetime, timedelta
from time import time

import config as CFG
from modules.data_cache import data_cache

# ── Résolution pièces / plantes depuis config.py ──────────────────────────────

# Une pièce dont l'id commence par un de ces préfixes est un emplacement
# extérieur (terrasse, entrée, parking…) et non une pièce du logement.
# Même convention que home_model/config.py::OUTDOOR_KEY_PREFIXES.
OUTDOOR_ROOM_PREFIXES = ("ext-", "ext_")


def is_outdoor_room(room_id: str) -> bool:
    """True si room_id désigne un emplacement extérieur (cf. OUTDOOR_ROOM_PREFIXES)."""
    return room_id.startswith(OUTDOOR_ROOM_PREFIXES)


def list_rooms(scope: str = "all") -> list[tuple[str, str, str]]:
    """
    [(room_id, room_name, accent_color), …] depuis CFG.ROOMS, dans l'ordre de
    config.py. scope : "all" (défaut), "indoor" (hors préfixes extérieurs) ou
    "outdoor" (uniquement les emplacements extérieurs).
    """
    if scope not in ("all", "indoor", "outdoor"):
        raise ValueError(f"scope inconnu : {scope!r} (attendu all/indoor/outdoor)")
    rooms = [(room_id, room_name, accent) for room_id, room_name, accent, _ in CFG.ROOMS]
    if scope == "all":
        return rooms
    want_outdoor = scope == "outdoor"
    return [r for r in rooms if is_outdoor_room(r[0]) is want_outdoor]


def _sensor_type(sensor: tuple) -> str:
    """
    sensor_type d'un capteur de CFG.ROOMS ("room" par défaut). Les champs
    optionnels landing_pos (int) et sensor_type (str) suivent l'unité et sont
    reconnus par leur type, pas par leur position — même règle que
    main_dashboard/modules/dashboard_layout.py::_resolve_sensor.
    """
    for opt in sensor[5:]:
        if isinstance(opt, str):
            return opt
    return "room"


def list_appliances() -> list[tuple[str, str, str]]:
    """
    [(appliance_id, label, room_name), …] — capteurs d'électroménager (frigo,
    congélateur…), c.-à-d. les capteurs de CFG.ROOMS dont le sensor_type n'est
    pas "room", dans l'ordre de config.py.

    appliance_id est le sensor_id privé de son suffixe de champ ("frigo-temp" →
    "frigo") : un appareil a ses propres séries sensor_<appliance_id>_<champ>,
    distinctes de celles de la pièce qui l'héberge (cf. ZIGBEE_DEVICES
    {"room": "frigo"} côté data_broker). Même convention que main_dashboard.
    """
    return [
        (sensor[0].rsplit("-", 1)[0], sensor[1], room_name)
        for _, room_name, _, sensors in CFG.ROOMS
        for sensor in sensors
        if _sensor_type(sensor) != "room"
    ]


def list_plants() -> list[tuple[str, str]]:
    """
    [(plant_id, label), …] — plant_id vient de CFG.ZIGBEE_DEVICES (clé "plant"),
    label est le libellé du capteur correspondant dans CFG.ROOMS s'il existe,
    sinon le plant_id tel quel.
    """
    plant_ids = {cfg["plant"] for cfg in CFG.ZIGBEE_DEVICES.values() if "plant" in cfg}
    labels: dict[str, str] = {}
    for _, _, _, sensors in CFG.ROOMS:
        for sid, label, *_ in sensors:
            if sid in plant_ids:
                labels[sid] = label
    return [(pid, labels.get(pid, pid)) for pid in sorted(plant_ids)]


# ── Lecture des séries history ─────────────────────────────────────────────────


def _read_series(name: str, since_ts: float | None = None,
                 until_ts: float | None = None) -> list[tuple[float, float]]:
    """
    [(ts, value_float), …] triés ASC pour une série history donnée.
    Les deux bornes sont poussées dans le SQL (since incluse, until exclue) et la
    conversion numérique est faite par SQLite : sur un RPi 3, filtrer et
    convertir en Python une série de 100 000 points coûte plusieurs centaines de
    millisecondes par graphe.
    """
    return data_cache.read_series(name, since_ts=since_ts, until_ts=until_ts)


def room_series(room_id: str, field: str, since_ts: float | None = None,
                until_ts: float | None = None) -> list[tuple[float, float]]:
    """Série capteur (temperature/humidity) pour une pièce, ex. sensor_salon_temperature.
    Sert aussi aux appareils (appliance_id de list_appliances), qui suivent le même
    nommage : sensor_frigo_temperature."""
    return _read_series(f"sensor_{room_id}_{field}", since_ts, until_ts)


# Agrégats des jours clos, par série : {série: {jour: agrégat, ou None sans point}}.
# Un jour passé ne change plus ; sans ce cache, l'onglet Capteurs relisait et
# réagrégeait un mois de mesures de toutes les pièces à chaque tick de 30 s.
_closed_days: dict[str, dict[date, tuple | None]] = defaultdict(dict)
# Marge après minuit : data_broker peut déplacer le dernier point de la veille
# (valeur stable, cf. sensor_store._buf_step) tant qu'il n'en a pas reçu d'autre.
_DAY_CLOSED_AFTER_S = 6 * 3600


def _series_daily_stats(name: str, start: date, end: date) -> dict[date, tuple]:
    """_daily_stats de la série, du jour `start` au jour `end` inclus : ne lit en base
    que depuis le premier jour encore absent du cache."""
    cache = _closed_days[name]
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    missing = next((i for i, d in enumerate(days) if d not in cache), None)
    fresh: dict[date, tuple] = {}
    if missing is not None:
        nxt = end + timedelta(days=1)
        fresh = _daily_stats(_read_series(
            name, _day_start_ts(days[missing]), _day_start_ts(nxt)))
        limit = time() - _DAY_CLOSED_AFTER_S
        for d in days[missing:]:
            if _day_start_ts(d + timedelta(days=1)) > limit:
                break
            cache[d] = fresh.get(d)
    stats = {d: fresh.get(d) or cache.get(d) for d in days}
    return {d: s for d, s in stats.items() if s}


def daily_ohlc(source_ids: list[str], field: str, start: date, end: date) -> dict[date, dict]:
    """Bougies quotidiennes, du jour `start` au jour `end` inclus, d'une ou de plusieurs
    pièces ou appareils confondus. Même format qu'aggregate_daily_ohlc()."""
    return _merge_ohlc([_series_daily_stats(f"sensor_{sid}_{field}", start, end)
                        for sid in source_ids])


def room_mean(room_ids: list[str], field: str, since_ts: float, until_ts: float) -> float | None:
    """Moyenne de toutes les mesures des pièces sur la fenêtre, None sans mesure."""
    parts = [data_cache.series_sum(f"sensor_{rid}_{field}", since_ts, until_ts)
             for rid in room_ids]
    count = sum(n for _, n in parts)
    return sum(total for total, _ in parts) / count if count else None


# {série: (date du calcul complet, date du dernier point vu, extrema)}. Le calcul
# complet revient chaque heure pour oublier les records purgés par data_broker.
_extremes_cache: dict[str, tuple[float, float, dict | None]] = {}
_EXTREMES_FULL_S = 3600


def room_extremes(room_id: str, field: str) -> dict | None:
    """
    {"min", "min_ts", "max", "max_ts"} pour une pièce — records de l'accueil.
    Calculé par SQLite, sur toute la série une fois par heure ; entre deux, seules
    les mesures arrivées depuis sont comparées aux records déjà connus.
    """
    name = f"sensor_{room_id}_{field}"
    now = time()
    full_ts, seen_ts, ext = _extremes_cache.get(name, (0.0, 0.0, None))
    if ext is None or now - full_ts > _EXTREMES_FULL_S:
        ext = data_cache.series_extremes(name)
        _extremes_cache[name] = (now, now, ext)
        return ext
    new = data_cache.series_extremes(name, since_ts=seen_ts - 60)
    if new:
        if new["min"] < ext["min"]:
            ext = {**ext, "min": new["min"], "min_ts": new["min_ts"]}
        if new["max"] > ext["max"]:
            ext = {**ext, "max": new["max"], "max_ts": new["max_ts"]}
    _extremes_cache[name] = (full_ts, now, ext)
    return ext


def weather_series(field: str, since_ts: float | None = None,
                   until_ts: float | None = None) -> list[tuple[float, float]]:
    """Série météo extérieure (temperature/humidity), ex. weather_temperature."""
    return _read_series(f"weather_{field}", since_ts, until_ts)


# Série des moyennes journalières extérieures : un point par jour, remontant
# aussi loin que la conso Enedis grâce au backfill OpenMeteo archive
# (extended_dashboard/tools/fetch_weather_history.py).
WEATHER_DAILY_MEAN_SERIES = "weather_temperature_daily_mean"


def weather_daily_means() -> dict[date, float]:
    """
    {jour: température moyenne extérieure} sur tout l'historique disponible.

    Deux sources complémentaires, la plus fine gagnant :
      1. WEATHER_DAILY_MEAN_SERIES — backfill archive (1 point/jour, plusieurs
         années, mais publié avec ~5 jours de retard) ;
      2. weather_temperature — série temps réel du data_broker (10 min), agrégée
         par jour ; elle seule couvre les jours récents.
    Les jours mesurés en direct écrasent l'archive : mêmes conditions, mais
    mesures locales plutôt que réanalyse à la maille.
    """
    means: dict[date, float] = {}
    for ts, value in _read_series(WEATHER_DAILY_MEAN_SERIES):
        means[datetime.fromtimestamp(ts).date()] = value
    for day, ohlc in aggregate_daily_ohlc(_read_series("weather_temperature")).items():
        means[day] = ohlc["mean"]
    return means


def plant_series(plant_id: str, since_ts: float | None = None,
                 until_ts: float | None = None) -> list[tuple[float, float]]:
    """Série humidité sol pour une plante, ex. plant_ficus_soil_moisture."""
    return _read_series(f"plant_{plant_id}_soil_moisture", since_ts, until_ts)


def network_series(name: str, since_ts: float | None = None,
                   until_ts: float | None = None) -> list[tuple[float, float]]:
    """Série réseau (network_devices_count / network_dns_blocked / network_dns_rate)."""
    return _read_series(name, since_ts, until_ts)


# ── DNS : portée globale ou par appareil ──────────────────────────────────────
# L'API NextDNS expose les mêmes métriques globalement et filtrées par appareil
# (paramètre `device`). data_broker persiste donc, en plus des séries globales,
# une déclinaison par appareil suffixée _dev_<id>, et la liste des appareils dans
# la clé cache network.dns.devices.

DNS_SCOPE_GLOBAL = "__global__"


def dns_devices() -> list[dict]:
    """
    [{id, name, queries, total, blocked, rate}, …] — appareils vus par NextDNS sur
    les dernières 24 h, triés par volume décroissant. [] si data_broker n'a pas
    encore collecté cette clé (version antérieure du broker, ou NextDNS non configuré).
    """
    entry = data_cache.read("network.dns.devices")
    if not entry or not isinstance(entry["value"], list):
        return []
    return [d for d in entry["value"] if isinstance(d, dict) and d.get("id")]


def dns_series_name(metric: str, device_id: str | None = None) -> str:
    """
    Nom de série history pour une métrique DNS (total/blocked/rate) : globale, ou
    déclinée pour un appareil. device_id à None ou DNS_SCOPE_GLOBAL → série globale.
    """
    base = f"network_dns_{metric}"
    if not device_id or device_id == DNS_SCOPE_GLOBAL:
        return base
    return f"{base}_dev_{device_id}"


def dns_countries(device_id: str | None = None) -> list[dict]:
    """
    [{country, queries}, …] pour la carte mondiale : pays de destination du trafic
    DNS sur 24 h, tout le profil ou un seul appareil.
    """
    key = ("network.dns.countries" if not device_id or device_id == DNS_SCOPE_GLOBAL
           else f"network.dns.countries.{device_id}")
    entry = data_cache.read(key)
    if not entry or not isinstance(entry["value"], list):
        return []
    return [c for c in entry["value"] if isinstance(c, dict) and c.get("country")]


def dns_total_series(device_id: str | None = None, since_ts: float | None = None,
                     until_ts: float | None = None) -> list[tuple[float, float]]:
    """
    Série du nombre TOTAL de requêtes DNS.

    La série network_dns_total n'est journalisée que depuis l'ajout du graphe
    "Total des requêtes DNS" ; avant cela, seules blocked et rate étaient
    historisées. Pour la période antérieure au premier point journalisé, le total
    est donc RECONSTRUIT : total = blocked / (rate / 100), rate étant lu par
    escalier (dernière valeur connue à cette date) puisque les deux séries sont
    échantillonnées indépendamment (write-on-change). Les points dont le taux est
    nul sont ignorés : le total y est indéterminé.
    """
    logged = _read_series(dns_series_name("total", device_id), since_ts, until_ts)
    cutoff = logged[0][0] if logged else None

    blocked = _read_series(dns_series_name("blocked", device_id), since_ts, until_ts)
    rates   = _read_series(dns_series_name("rate", device_id), since_ts, until_ts)
    if not blocked or not rates:
        return logged

    rate_ts = [ts for ts, _ in rates]
    derived: list[tuple[float, float]] = []
    for ts, b in blocked:
        if cutoff is not None and ts >= cutoff:
            break
        i = bisect_right(rate_ts, ts) - 1
        if i < 0:
            continue
        rate = rates[i][1]
        if rate > 0:
            derived.append((ts, round(b * 100 / rate)))
    return derived + logged


def latest_value(name_or_key: str, is_history: bool = True) -> dict | None:
    """
    Retourne {"value", "ts"} pour la dernière mesure connue :
      is_history=True  → dernière ligne de la série history <name_or_key>
      is_history=False → clé cache (table cache) <name_or_key>
    None si aucune donnée.
    """
    if is_history:
        # read_history_latest() plutôt que read_history()[-1] : la seconde forme
        # rapatriait toute la série (jusqu'à 100 000 lignes) pour un seul point.
        last = data_cache.read_history_latest(name_or_key)
        if not last:
            return None
        try:
            return {"value": float(last["value"]), "ts": last["ts"]}
        except (TypeError, ValueError):
            return None
    entry = data_cache.read(name_or_key)
    if not entry:
        return None
    return {"value": entry["value"], "ts": entry["updated_at"]}


def enedis_rows() -> list[dict]:
    """[{date, kwh}, …] triés ASC, lus depuis la série history enedis_daily."""
    rows = data_cache.read_history("enedis_daily")
    result, seen = [], set()
    for r in rows:
        try:
            d = datetime.fromtimestamp(r["ts"]).date()
            kwh = float(r["value"])
            if d not in seen:
                seen.add(d)
                result.append({"date": d, "kwh": kwh})
        except (ValueError, TypeError):
            continue
    result.sort(key=lambda x: x["date"])
    return result


# ── Agrégation pure (aucune I/O — testable avec des données synthétiques) ────


def _day_start_ts(d: date) -> float:
    """Timestamp de minuit, heure locale."""
    return datetime(d.year, d.month, d.day).timestamp()


def _local_day_span(ts: float) -> tuple[date, float, float]:
    """
    (jour local de ts, début du jour, début du jour suivant) en timestamps.
    Les bornes sont calculées avec datetime, donc justes les jours de changement
    d'heure — un jour d'été/hiver fait 23 h ou 25 h, pas 86 400 s.
    """
    d = datetime.fromtimestamp(ts).date()
    return d, _day_start_ts(d), _day_start_ts(d + timedelta(days=1))


def _daily_stats(points: list[tuple[float, float]]) -> dict[date, tuple]:
    """
    {jour local: (premier (ts, valeur), dernier (ts, valeur), max, min, somme, nombre)}
    pour des points (ts, valeur) triés ou non.

    Un seul tri global, puis un balayage chronologique qui n'appelle
    datetime.fromtimestamp() qu'au FRANCHISSEMENT d'un jour, et non pour chaque
    point (~400 000 appels de moins pour un mois de chandeliers). Passer par les
    bornes de jour calculées avec datetime conserve la justesse vis-à-vis des
    changements d'heure (contrairement à un ts // 86400).
    """
    result: dict[date, tuple] = {}
    day: date | None = None
    day_start = day_end = 0.0
    first = last = (0.0, 0.0)
    high = low = total = 0.0
    count = 0

    for point in sorted(points):
        ts, val = point
        if day is None or not (day_start <= ts < day_end):
            if count:
                result[day] = (first, last, high, low, total, count)
            day, day_start, day_end = _local_day_span(ts)
            first = point
            high = low = val
            total, count = 0.0, 0
        elif val > high:
            high = val
        elif val < low:
            low = val
        last = point
        total += val
        count += 1

    if count:
        result[day] = (first, last, high, low, total, count)
    return result


def _merge_ohlc(parts: list[dict[date, tuple]]) -> dict[date, dict]:
    """
    Fusionne les agrégats quotidiens de plusieurs séries (cf. _daily_stats) en
    {date: {"open", "high", "low", "close", "mean"}} : même résultat que si les
    points de toutes les séries avaient été mélangés avant d'être regroupés.
    """
    by_day: dict[date, list[tuple]] = defaultdict(list)
    for part in parts:
        for day, stats in part.items():
            by_day[day].append(stats)
    return {
        day: {
            "open":  min(s[0] for s in group)[1],
            "close": max(s[1] for s in group)[1],
            "high":  max(s[2] for s in group),
            "low":   min(s[3] for s in group),
            "mean":  sum(s[4] for s in group) / sum(s[5] for s in group),
        }
        for day, group in by_day.items()
    }


def aggregate_daily_ohlc(points: list[tuple[float, float]]) -> dict[date, dict]:
    """
    Regroupe des points (ts, valeur) triés ou non par jour local et retourne
    {date: {"open", "high", "low", "close", "mean"}} — open/close = première/
    dernière valeur du jour (par ordre chronologique), high/low = max/min du
    jour, mean = moyenne arithmétique des valeurs du jour.
    Utilisé pour les chandeliers température/humidité (extérieur ET par pièce) ;
    "mean" alimente le hover Min/Moyenne/Max, il n'est pas tracé.
    """
    return _merge_ohlc([_daily_stats(points)])


def rollup_monthly(rows: list[dict]) -> dict[tuple[int, int], float]:
    """{(année, mois): somme_kwh} à partir de lignes [{date, kwh}, …]."""
    out: dict[tuple[int, int], float] = defaultdict(float)
    for r in rows:
        d = r["date"]
        out[(d.year, d.month)] += r["kwh"]
    return dict(out)


def rollup_yearly(rows: list[dict]) -> dict[int, float]:
    """{année: somme_kwh} à partir de lignes [{date, kwh}, …]."""
    out: dict[int, float] = defaultdict(float)
    for r in rows:
        out[r["date"].year] += r["kwh"]
    return dict(out)


def _mean_by(daily: dict[date, float], key) -> dict:
    """{clé: moyenne} — moyenne NON pondérée des jours regroupés par key(jour)."""
    buckets: dict = defaultdict(list)
    for day, value in daily.items():
        buckets[key(day)].append(value)
    return {k: sum(v) / len(v) for k, v in buckets.items()}


def mean_monthly(daily: dict[date, float]) -> dict[tuple[int, int], float]:
    """
    {(année, mois): moyenne} à partir de {jour: valeur}.
    Contrairement à rollup_monthly (une somme de kWh), une température se moyenne :
    un mois partiellement couvert reste comparable aux autres.
    """
    return _mean_by(daily, lambda d: (d.year, d.month))


def mean_yearly(daily: dict[date, float]) -> dict[int, float]:
    """{année: moyenne} à partir de {jour: valeur}."""
    return _mean_by(daily, lambda d: d.year)
