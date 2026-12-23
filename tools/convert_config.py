#!/usr/bin/env python3
"""
HomeOS extended_dashboard — tools/convert_config.py
Convertit un ancien config.py (en pratique le config_dashboard.py partagé par
les trois services) en config.yml pour extended_dashboard. Sert à la bascule
vers l'installation par le store homeOS.

    python3 tools/convert_config.py ancien_config.py config.yml

- L'ancien fichier est exécuté par runpy.run_path : ne convertir qu'un fichier
  de confiance (le sien).
- Seules les constantes lues par ce dashboard sont reprises ; les autres (clés
  d'API, identifiants, coordonnées du data_broker…) sont ignorées et listées.
- ROOMS (tuples positionnels) devient une liste d'objets rooms/sensors.
- Le fichier de sortie n'est jamais écrasé.

Stdlib + pyyaml.
"""

from __future__ import annotations

import argparse
import runpy
import sys
from pathlib import Path

import yaml

# Constante historique → chemin dans config.yml. ROOMS est traité à part.
MAPPING = {
    "HOME_NAME": "home_name",
    "ALERT_PLANT_WATER_MIN": "alerts.plant_water_min",
    "ELECTRICITY_PRICE_KWH": "electricity.price_kwh",
    "ZIGBEE_DEVICES": "zigbee_devices",
    "MQTT_BROKER_HOST": "mqtt.host",
    "MQTT_BROKER_PORT": "mqtt.port",
    "MQTT_USERNAME": "mqtt.username",
    "MQTT_PASSWORD": "mqtt.password",
    "DASH_HOST": "server.host",
    "EXTENDED_DASHBOARD_PORT": "server.port",
    "DASH_DEBUG": "server.debug",
}

HEADER = """\
# Extended Dashboard — configuration (config.yml)
# Converti depuis {source} par tools/convert_config.py.
# Modèle commenté de toutes les clés : config.example.yml du dépôt.
# Installé par homeOS, HOMEOS_MQTT_HOST / HOMEOS_MQTT_PORT et le port public
# viennent du déploiement et priment sur mqtt.* et server.port.

"""


def convert_sensor(sensor) -> dict:
    """(id, libellé, valeur d'attente, couleur, matériel[, landing_pos][, type]) → objet.
    Les champs optionnels sont reconnus par leur type (int : landing_pos, str : type),
    comme le fait le code des dashboards."""
    sensor = list(sensor)
    if len(sensor) < 2:
        raise ValueError(f"capteur illisible (id et libellé attendus) : {sensor!r}")
    out = {"id": sensor[0], "label": sensor[1]}
    for key, value in zip(("placeholder", "color", "source"), sensor[2:5]):
        out[key] = value
    for opt in sensor[5:]:
        if isinstance(opt, bool):
            continue
        if isinstance(opt, int) and "landing_pos" not in out:
            out["landing_pos"] = opt
        elif isinstance(opt, str) and "type" not in out:
            out["type"] = opt
    return out


def convert_rooms(rooms) -> list[dict]:
    out = []
    for room in rooms:
        room_id, name, color, sensors = room
        out.append({"id": room_id, "name": name, "color": color,
                    "sensors": [convert_sensor(s) for s in sensors]})
    return out


def _set(cfg: dict, dotted: str, value) -> None:
    *parents, last = dotted.split(".")
    node = cfg
    for part in parents:
        node = node.setdefault(part, {})
    node[last] = value


def convert(namespace: dict) -> tuple[dict, list[str]]:
    """(config.yml en dict, constantes ignorées)."""
    cfg: dict = {}
    for name, dotted in MAPPING.items():
        if name in namespace:
            _set(cfg, dotted, namespace[name])
    if "ROOMS" in namespace:
        cfg["rooms"] = convert_rooms(namespace["ROOMS"])
    known = set(MAPPING) | {"ROOMS"}
    ignored = sorted(k for k in namespace if k.isupper() and k not in known)
    return cfg, ignored


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="ancien config.py → config.yml d'extended_dashboard")
    ap.add_argument("ancien", type=Path, help="ancien config.py (ex. config_dashboard.py)")
    ap.add_argument("nouveau", type=Path, help="config.yml à créer")
    args = ap.parse_args(argv)

    if not args.ancien.is_file():
        print(f"{args.ancien} : fichier introuvable", file=sys.stderr)
        return 2
    if args.nouveau.exists():
        print(f"{args.nouveau} existe déjà : rien n'est écrasé", file=sys.stderr)
        return 2

    namespace = runpy.run_path(str(args.ancien))
    try:
        cfg, ignored = convert(namespace)
    except (TypeError, ValueError) as exc:
        print(f"{args.ancien} : ROOMS illisible — {exc}", file=sys.stderr)
        return 2

    text = HEADER.format(source=args.ancien.name)
    text += yaml.safe_dump(cfg, allow_unicode=True, sort_keys=False, default_flow_style=False)
    args.nouveau.parent.mkdir(parents=True, exist_ok=True)
    args.nouveau.write_text(text, encoding="utf-8")

    print(f"✓ {args.nouveau} écrit ({len(cfg)} sections)")
    if ignored:
        # Noms seulement, jamais les valeurs (l'ancien fichier contient des secrets).
        print("Constantes ignorées (non lues par extended_dashboard) : " + ", ".join(ignored))
    return 0


if __name__ == "__main__":
    sys.exit(main())
