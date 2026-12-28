"""
HomeOS — modules/data_cache.py
Cache persistant SQLite3 — source unique de vérité pour HomeOS.

Deux tables :
  cache   — dernière valeur connue par clé (key/value/unit/source/updated_at)
  history — séries temporelles (name/ts/source/value/unit) avec write-on-change

Clés cache :
  weather.snapshot           — données météo complètes (sérialisées)
  sensor.<pièce>.<mesure>   — capteurs (temperature, humidity, luminosity)
  network.devices            — liste des appareils LAN [{ip, name}, …]
  network.dns.blocked/rate/total/countries
  log.last.<name>            — dernière signature (source,value,unit,bucket) pour write-on-change
                               le bucket change toutes les LOG_HEARTBEAT_INTERVAL secondes,
                               forçant un enregistrement périodique même si la valeur est stable

Séries history (name) :
  sensor_<room>_temperature / humidity / luminosity
  plant_<id>_soil_moisture
  window_<id>_contact
  weather_temperature / humidity / wind_speed / pressure / sky
  weather_temperature_daily_mean — moyennes journalières extérieures
                                   (backfill OpenMeteo archive, cf.
                                   extended_dashboard/tools/fetch_weather_history.py)
  network_devices_count / dns_blocked / dns_rate
  enedis_daily
"""

import json
import logging
import sqlite3
import threading
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_DB_PATH = Path(__file__).parent.parent / "data" / "cache.db"

class DataCache:
    """
    Cache persistant basé sur SQLite3 — mémoire à court terme du système.

    Stocke des valeurs JSON horodatées sous des clés hiérarchiques
    (ex. "sensor.salon.temperature"). extended_dashboard ne fait que LIRE la base :
    les écritures (write, log_raw…) ne servent qu'aux tests et aux outils.
    Thread-safe via un verrou interne.
    """

    def __init__(self, path: Path = _DB_PATH):
        self._path = path
        self._lock = threading.Lock()
        self._cx: sqlite3.Connection | None = None
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        # Connexion SQLite persistante, réutilisée pour tous les appels (round 4) :
        # ouvrir une connexion par requête est coûteux sur la microSD d'un RPi 3
        # (~24 ouvertures/5 s rien que pour update_sensors). Tous les accès passent
        # par self._lock, donc une connexion unique partagée est sûre ;
        # check_same_thread=False autorise son usage depuis le thread MQTT et Dash.
        # _connect() est toujours appelé sous self._lock → création paresseuse sûre.
        if self._cx is None:
            self._cx = sqlite3.connect(str(self._path), check_same_thread=False)
            # PRAGMA non fatals : journal_mode=WAL écrit dans l'en-tête du
            # fichier, donc échoue sur une base montée en lecture seule (les
            # dashboards peuvent la monter :ro). Le mode WAL est de toute façon
            # persistant — la base créée par data_broker l'est déjà. Sans ce
            # garde-fou, l'exception du PRAGMA faisait échouer TOUTES les
            # lectures suivantes de la connexion.
            for pragma in ("PRAGMA journal_mode=WAL", "PRAGMA synchronous=NORMAL"):
                try:
                    self._cx.execute(pragma)
                except sqlite3.Error as e:
                    logger.warning("DataCache: %s ignoré — %s", pragma, e)
        return self._cx

    def _init_db(self) -> None:
        """
        Crée le schéma si besoin. Tolérant à l'échec : les dashboards (main et
        extended) ne sont que des LECTEURS de la base créée par data_broker, et
        peuvent la monter en lecture seule (docker run -v …/data:/app/data:ro).
        Dans ce cas les CREATE … IF NOT EXISTS échouent, sans que ce soit une
        erreur : le schéma est déjà là. On journalise et on continue — planter à
        l'import rendrait le dashboard inutilisable sur un montage :ro.
        """
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            logger.warning("DataCache: création de %s impossible — %s", self._path.parent, e)
        try:
            self._create_schema()
        except Exception as e:
            logger.warning("DataCache: schéma non créé (base en lecture seule ?) — %s", e)

    def _create_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS cache (
                    key        TEXT PRIMARY KEY,
                    value      TEXT NOT NULL,
                    unit       TEXT DEFAULT '',
                    source     TEXT DEFAULT '',
                    updated_at REAL NOT NULL
                )
            """)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS history (
                    name   TEXT NOT NULL,
                    ts     REAL NOT NULL,
                    source TEXT DEFAULT '',
                    value  TEXT NOT NULL,
                    unit   TEXT DEFAULT '',
                    PRIMARY KEY (name, ts)
                )
            """)
            # Index COUVRANT (name, ts, value) : les lectures de graphes sont
            # toutes de la forme « valeurs d'une série sur une fenêtre de temps ».
            # Avec le seul index de la clé (name, ts), SQLite trouve les ts par l'index
            # puis va chercher `value` ligne par ligne dans la table — autant
            # d'accès aléatoires, ce qui domine le coût sur la microSD d'un
            # RPi 3. Le triplet permet de répondre depuis l'index seul.
            # Mesuré sur une base de 41 Mo, cache chaud : 206 ms → 140 ms pour
            # 79 000 points ; le gain est plus net à froid. Coût : ~25 % de
            # taille de base en plus, et un index à maintenir en écriture
            # (quelques centaines de lignes/minute côté data_broker).
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_history_name_ts_value "
                "ON history(name, ts, value)"
            )

    def write(self, key: str, value, unit: str = "", source: str = "") -> None:
        """Insère ou met à jour une entrée dans le cache."""
        payload = json.dumps(value, ensure_ascii=False)
        with self._lock:
            try:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO cache (key, value, unit, source, updated_at)
                        VALUES (?, ?, ?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                            value      = excluded.value,
                            unit       = excluded.unit,
                            source     = excluded.source,
                            updated_at = excluded.updated_at
                        """,
                        (key, payload, unit, source, time.time()),
                    )
            except Exception as e:
                logger.error("DataCache.write(%s): %s", key, e)

    def read(self, key: str) -> dict | None:
        """
        Retourne {"value": …, "unit": …, "source": …, "updated_at": float}
        ou None si la clé est absente du cache.
        La valeur est désérialisée depuis JSON.
        """
        try:
            with self._lock, self._connect() as conn:
                row = conn.execute(
                    "SELECT value, unit, source, updated_at FROM cache WHERE key = ?",
                    (key,),
                ).fetchone()
            if row is None:
                return None
            return {
                "value":      json.loads(row[0]),
                "unit":       row[1],
                "source":     row[2],
                "updated_at": row[3],
            }
        except Exception as e:
            logger.error("DataCache.read(%s): %s", key, e)
            return None

    # ── Séries temporelles ────────────────────────────────────────────────────

    def log_raw(self, name: str, ts: float, value, unit: str, source: str) -> None:
        """Insère une ligne dans history à un timestamp précis, sans déduplication."""
        with self._lock:
            try:
                with self._connect() as conn:
                    conn.execute(
                        "INSERT OR IGNORE INTO history (name,ts,source,value,unit) VALUES (?,?,?,?,?)",
                        (name, ts, source, str(value), unit),
                    )
            except Exception as e:
                logger.error("DataCache.log_raw(%s): %s", name, e)

    def log_raw_many(self, rows: list[tuple]) -> None:
        """Insère plusieurs lignes history en une seule transaction. rows: [(name, ts, source, value, unit), ...]"""
        with self._lock:
            try:
                with self._connect() as conn:
                    conn.executemany(
                        "INSERT OR REPLACE INTO history (name,ts,source,value,unit) VALUES (?,?,?,?,?)",
                        rows,
                    )
            except Exception as e:
                logger.error("DataCache.log_raw_many: %s", e)

    def read_history(
        self,
        name: str,
        since_ts: float | None = None,
        limit: int | None = None,
        until_ts: float | None = None,
    ) -> list[dict]:
        """
        Retourne [{ts, source, value, unit}, …] trié ASC pour la série <name>.
        since_ts : borne basse INCLUSE (ts >= since_ts).
        until_ts : borne haute EXCLUE (ts < until_ts) — filtrer en SQL plutôt qu'en
                   Python évite de désérialiser des lignes qu'on jette ensuite.
        limit    : nombre maximum de lignes retournées — les PLUS RÉCENTES, le
                   résultat restant trié ASC.
        """
        try:
            where  = "name=?"
            params: list = [name]
            if since_ts is not None:
                where += " AND ts >= ?"
                params.append(since_ts)
            if until_ts is not None:
                where += " AND ts < ?"
                params.append(until_ts)
            cols = "ts, source, value, unit"
            if limit is None:
                query = f"SELECT {cols} FROM history WHERE {where} ORDER BY ts ASC"
            else:
                # Les N plus récentes : on trie DESC pour la limite, puis on
                # réordonne ASC — un LIMIT sur un ORDER BY ASC renverrait les
                # plus ANCIENNES.
                query = (f"SELECT * FROM (SELECT {cols} FROM history WHERE {where} "
                         f"ORDER BY ts DESC LIMIT {int(limit)}) ORDER BY ts ASC")
            with self._lock, self._connect() as conn:
                rows = conn.execute(query, params).fetchall()
            return [{"ts": r[0], "source": r[1], "value": r[2], "unit": r[3]}
                    for r in rows]
        except Exception as e:
            logger.error("DataCache.read_history(%s): %s", name, e)
            return []

    # Les séries numériques sont stockées en TEXT (la colonne value accueille
    # aussi des libellés : weather_sky, window_*_contact…). Ce garde-fou écarte
    # les valeurs non numériques AVANT le CAST, sans quoi SQLite convertirait
    # "True" en 0.0 et polluerait les courbes.
    _NUMERIC_GUARD = "(value GLOB '[0-9]*' OR value GLOB '-[0-9]*')"

    def read_series(
        self,
        name: str,
        since_ts: float | None = None,
        until_ts: float | None = None,
    ) -> list[tuple[float, float]]:
        """
        Retourne [(ts, valeur_float), …] trié ASC — variante numérique et
        allégée de read_history() pour les graphes.

        Trois économies par rapport à read_history() + conversion en Python,
        déterminantes sur un RPi 3 où une série de capteur dépasse 100 000
        lignes : deux colonnes au lieu de quatre, le CAST fait par SQLite (en C)
        au lieu d'un float() par ligne, et aucun dict intermédiaire.
        """
        try:
            query  = f"SELECT ts, CAST(value AS REAL) FROM history WHERE name=? AND {self._NUMERIC_GUARD}"
            params: list = [name]
            if since_ts is not None:
                query += " AND ts >= ?"
                params.append(since_ts)
            if until_ts is not None:
                query += " AND ts < ?"
                params.append(until_ts)
            query += " ORDER BY ts ASC"
            with self._lock, self._connect() as conn:
                return conn.execute(query, params).fetchall()
        except Exception as e:
            logger.error("DataCache.read_series(%s): %s", name, e)
            return []

    def read_history_latest(self, name: str) -> dict | None:
        """
        Dernière ligne de la série <name>, ou None si la série est vide.

        À préférer systématiquement à read_history(name)[-1] : l'index
        (name, ts) rend la requête O(1), là où lire toute la série pour n'en
        garder que le dernier point coûtait ~300 ms sur une série de 100 000
        lignes (et bien davantage sur microSD).
        """
        try:
            with self._lock, self._connect() as conn:
                row = conn.execute(
                    "SELECT ts, source, value, unit FROM history WHERE name=? "
                    "ORDER BY ts DESC LIMIT 1", (name,),
                ).fetchone()
            if row is None:
                return None
            return {"ts": row[0], "source": row[1], "value": row[2], "unit": row[3]}
        except Exception as e:
            logger.error("DataCache.read_history_latest(%s): %s", name, e)
            return None

    def series_extremes(self, name: str, since_ts: float | None = None) -> dict | None:
        """
        Extrema numériques de la série <name> :
        {"min", "min_ts", "max", "max_ts"} ou None si aucune valeur numérique.

        Calculé par SQLite : MIN()/MAX() sont des agrégats, et la forme
        `MAX(CAST(value AS REAL)), ts` exploite l'extension bare-column de
        SQLite, qui renvoie le ts de la ligne où l'extremum a été atteint.
        Évite de transférer toute la série pour en tirer deux points.
        """
        try:
            where  = f"name=? AND {self._NUMERIC_GUARD}"
            params: list = [name]
            if since_ts is not None:
                where += " AND ts >= ?"
                params.append(since_ts)
            with self._lock, self._connect() as conn:
                lo = conn.execute(
                    f"SELECT MIN(CAST(value AS REAL)), ts FROM history WHERE {where}",
                    params).fetchone()
                hi = conn.execute(
                    f"SELECT MAX(CAST(value AS REAL)), ts FROM history WHERE {where}",
                    params).fetchone()
            if not lo or lo[0] is None:
                return None
            return {"min": lo[0], "min_ts": lo[1], "max": hi[0], "max_ts": hi[1]}
        except Exception as e:
            logger.error("DataCache.series_extremes(%s): %s", name, e)
            return None

    def series_sum(self, name: str, since_ts: float, until_ts: float) -> tuple[float, int]:
        """(somme, nombre) des valeurs numériques de la série sur [since_ts, until_ts[."""
        try:
            with self._lock, self._connect() as conn:
                total, count = conn.execute(
                    "SELECT SUM(CAST(value AS REAL)), COUNT(*) FROM history "
                    f"WHERE name=? AND {self._NUMERIC_GUARD} AND ts >= ? AND ts < ?",
                    (name, since_ts, until_ts)).fetchone()
            return total or 0.0, count
        except Exception as e:
            logger.error("DataCache.series_sum(%s): %s", name, e)
            return 0.0, 0

    def newest_cache_ts(self, prefixes: tuple[str, ...]) -> float | None:
        """
        Horodatage le plus récent parmi les clés cache commençant par un des
        `prefixes` (ex. ("sensor.", "plant.")), ou None si aucune ne correspond.

        La table cache tient une ligne par clé (~80 en exploitation), et
        data_broker l'écrit dans la MÊME transaction que history : la réponse est
        celle d'un MAX(ts) sur les séries, sans parcourir leurs index.
        """
        try:
            with self._lock, self._connect() as conn:
                rows = conn.execute("SELECT key, updated_at FROM cache").fetchall()
        except Exception as e:
            logger.error("DataCache.newest_cache_ts: %s", e)
            return None
        return max((ts for key, ts in rows if key.startswith(prefixes)), default=None)

data_cache = DataCache()
