"""
tools/convert_config.py : ancien config.py → config.yml. Testé uniquement sur
un config.py FICTIF (jamais sur les vrais fichiers de homeOS/configs/).
"""

from __future__ import annotations

import json
import runpy
import subprocess
import sys
import textwrap

import yaml

from tests.helpers import ROOT, config_constants

FAKE = textwrap.dedent('''\
    HOME_NAME = "Maison fictive"
    DASH_HOST = "127.0.0.1"
    DASH_DEBUG = True
    DATA_BROKER_PORT = 8061
    DATA_BROKER_URL = ""
    MAIN_DASHBOARD_PORT = 8051
    MAIN_DASHBOARD_URL = "http://10.0.0.2:8051/"
    EXTENDED_DASHBOARD_PORT = 8071
    EXTENDED_DASHBOARD_URL = ""
    MQTT_BROKER_HOST = "10.0.0.9"
    MQTT_BROKER_PORT = 1884
    ALERT_TEMP_MIN = 16.0
    ALERT_PLANT_WATER_MIN = 25
    ELECTRICITY_PRICE_KWH = 0.2
    # Clés d'autres services (Ruche) : ignorées par la conversion.
    NEXTDNS_API_KEY = "cle-fictive-ne-doit-pas-sortir"
    GEO_LATITUDE = 1.5
    ROOMS = [
        ("salon", "Salon", "cyan", [
            ("salon-temp", "Température", "--°C", "cyan", "SNZB-02P"),
            ("salon-hygro", "Hygrométrie", "-- %", "cyan", "SNZB-02P", 3),
            ("frigo-temp", "Frigo", "--°C", "blue", "SNZB-02P", 4, "fridge"),
            ("congel-temp", "Congélateur", "--°C", "blue", "SNZB-02P", "freezer"),
        ]),
        ("ext-terrasse", "Terrasse", "cyan_dim", []),
    ]
    ZIGBEE_DEVICES = {
        "capteur-salon": {"room": "salon", "type": "snzb02p"},
        "plante-salon": {"plant": "plante-salon"},
    }
''')


def _convert(tmp_path):
    old = tmp_path / "config_fictif.py"
    old.write_text(FAKE, encoding="utf-8")
    new = tmp_path / "config.yml"
    res = subprocess.run([sys.executable, str(ROOT / "tools" / "convert_config.py"),
                          str(old), str(new)], capture_output=True, text=True, cwd=tmp_path)
    assert res.returncode == 0, res.stderr
    return old, new


def test_convert_config_roundtrip(tmp_path):
    old, new = _convert(tmp_path)
    text = new.read_text(encoding="utf-8")
    assert "cle-fictive" not in text and "GEO_LATITUDE" not in text and "latitude" not in text
    assert "links" not in text and "8051" not in text   # anciens boutons entre dashboards

    # Le YAML produit, relu par le chargeur du service, redonne les mêmes constantes.
    c = config_constants(HOMEOS_CONFIG_FILE=str(new))
    ref = json.loads(json.dumps({k: v for k, v in runpy.run_path(str(old)).items()
                                 if k.isupper()}))
    for key in ("HOME_NAME", "DASH_HOST", "DASH_DEBUG",
                "MQTT_BROKER_HOST", "MQTT_BROKER_PORT", "ALERT_PLANT_WATER_MIN",
                "ELECTRICITY_PRICE_KWH", "ZIGBEE_DEVICES"):
        assert c[key] == ref[key], key
    assert c["ALMANACH_PORT"] == ref["EXTENDED_DASHBOARD_PORT"]   # constante renommée
    # Capteurs : champs optionnels conservés (même ordre), champs manquants complétés.
    assert c["ROOMS"] == ref["ROOMS"]


def test_convert_refuses_to_overwrite(tmp_path):
    _, new = _convert(tmp_path)
    res = subprocess.run([sys.executable, str(ROOT / "tools" / "convert_config.py"),
                          str(tmp_path / "config_fictif.py"), str(new)],
                         capture_output=True, text=True)
    assert res.returncode != 0 and "existe déjà" in res.stderr


def test_converted_file_is_commented_yaml(tmp_path):
    _, new = _convert(tmp_path)
    text = new.read_text(encoding="utf-8")
    assert text.startswith("#")
    data = yaml.safe_load(text)
    assert data["rooms"][0]["sensors"][2] == {
        "id": "frigo-temp", "label": "Frigo", "placeholder": "--°C", "color": "blue",
        "source": "SNZB-02P", "landing_pos": 4, "type": "fridge"}
