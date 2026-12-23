"""
HomeOS extended_dashboard — config.py
══════════════════════════════════════════════════════════════
Chargeur de configuration (versionné) : lit config.yml et pose les constantes
historiques (HOME_NAME, ROOMS, …) pour le code qui fait `import config as CFG`.
Ne pas y écrire de réglages : ils vont dans config.yml (modèle commenté :
config.example.yml ; schéma : config.schema.json, repris par la fiche du
catalogue du portail).

Où est lu config.yml :
  1. HOMEOS_CONFIG_FILE s'il est défini ;
  2. sinon ./config.yml à la racine du dépôt s'il existe (développement) ;
  3. sinon /app/config/config.yml (conteneur : dossier config/ monté :ro).
Fichier absent → valeurs par défaut (celles de config.example.yml) et un
avertissement ; config invalide → message clair et arrêt, sans trace Python.

Le déploiement prime sur config.yml :
  HOMEOS_MQTT_HOST / HOMEOS_MQTT_PORT  → broker de l'annonce au portail
  HOMEOS_PUBLIC_PORT                   → port annoncé (port hôte du conteneur)
══════════════════════════════════════════════════════════════
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from homeos_config import ConfigError, env_override, load_config, to_module_globals

_ROOT = Path(__file__).resolve().parent

SCHEMA: dict = json.loads((_ROOT / "config.schema.json").read_text(encoding="utf-8"))

# Valeurs par défaut = config.example.yml (vérifié par tests/test_config.py).
DEFAULTS: dict = {
    "home_name": "Mon Appartement",
    "alerts": {"plant_water_min": 20},
    "electricity": {"price_kwh": 0.1927},
    "rooms": [
        {"id": "salon", "name": "Salon", "color": "cyan", "sensors": [
            {"id": "salon-temp", "label": "Température", "placeholder": "21.4°C",
             "color": "cyan", "source": "DHT22 · RPi Zero W #1"},
            {"id": "salon-hygro", "label": "Hygrométrie", "placeholder": "58 %",
             "color": "yellow", "source": "DHT22 · RPi Zero W #1"},
        ]},
        {"id": "bureau", "name": "Bureau", "color": "green", "sensors": [
            {"id": "bureau-temp", "label": "Température", "placeholder": "--°C",
             "color": "green", "source": "DHT22 · RPi Zero W #2"},
            {"id": "bureau-lux", "label": "Luminosité", "placeholder": "-- lx",
             "color": "cyan", "source": "BH1750 · RPi Zero W #2"},
        ]},
    ],
    "zigbee_devices": {},
    "mqtt": {"host": "localhost", "port": 1883, "username": "", "password": ""},
    "server": {"host": "0.0.0.0", "port": 8070, "debug": False},
}

# Variables posées par le deployer (fiche du catalogue) : elles priment.
ENV_MAPPING: dict = {
    "HOMEOS_MQTT_HOST": ("mqtt.host", str),
    "HOMEOS_MQTT_PORT": ("mqtt.port", int),
    "HOMEOS_PUBLIC_PORT": ("server.port", int),
}

# Constantes historiques → clés de config.yml.
GLOBALS_MAPPING: dict = {
    "HOME_NAME": "home_name",
    "DASH_HOST": "server.host",
    "DASH_DEBUG": "server.debug",
    "EXTENDED_DASHBOARD_PORT": "server.port",
    "MQTT_BROKER_HOST": "mqtt.host",
    "MQTT_BROKER_PORT": "mqtt.port",
    "MQTT_USERNAME": "mqtt.username",
    "MQTT_PASSWORD": "mqtt.password",
    "ALERT_PLANT_WATER_MIN": "alerts.plant_water_min",
    "ELECTRICITY_PRICE_KWH": "electricity.price_kwh",
    "ZIGBEE_DEVICES": "zigbee_devices",
}

# Code de sortie d'une config invalide : 3 = WORKER_BOOT_ERROR de gunicorn, qui
# arrête alors le serveur au lieu de relancer le worker en boucle.
EXIT_BAD_CONFIG = 3


def _path() -> Path | None:
    """None → chemin par défaut du SDK (HOMEOS_CONFIG_FILE ou /app/config/config.yml)."""
    if os.environ.get("HOMEOS_CONFIG_FILE", "").strip():
        return None
    local = _ROOT / "config.yml"
    return local if local.is_file() else None


def sensor_tuple(sensor: dict) -> tuple:
    """Capteur de config.yml → tuple historique
    (id, libellé, valeur d'attente, couleur, matériel[, landing_pos][, type])."""
    out = (sensor["id"], sensor["label"], sensor.get("placeholder", "--"),
           sensor.get("color", "cyan"), sensor.get("source", ""))
    if "landing_pos" in sensor:
        out += (sensor["landing_pos"],)
    if "type" in sensor:
        out += (sensor["type"],)
    return out


def rooms_tuples(rooms: list) -> list:
    """rooms de config.yml → ROOMS historique [(id, nom, couleur, [capteurs]), …]."""
    return [(r["id"], r["name"], r.get("color", "cyan"),
             [sensor_tuple(s) for s in r.get("sensors", [])]) for r in rooms]


def load() -> dict:
    """Config fusionnée et validée, surcharges du déploiement appliquées."""
    cfg = load_config(DEFAULTS, path=_path(), schema=SCHEMA)
    return env_override(cfg, ENV_MAPPING)


try:
    CONFIG = load()
    to_module_globals(CONFIG, globals(), GLOBALS_MAPPING)
except ConfigError as exc:
    print(f"extended_dashboard : configuration invalide — {exc}", file=sys.stderr)
    raise SystemExit(EXIT_BAD_CONFIG) from None

ROOMS = rooms_tuples(CONFIG["rooms"])
