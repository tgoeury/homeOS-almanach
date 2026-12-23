"""
config.yml : lecture, défauts, surcharges du déploiement, messages d'erreur,
cohérence avec la fiche du catalogue du portail.
"""

from __future__ import annotations

import json
import textwrap

import pytest
import yaml

from tests.helpers import PORTAL, ROOT, config_constants, run_py

GOOD = textwrap.dedent("""\
    home_name: Chez Test
    alerts:
      plant_water_min: 35
    electricity:
      price_kwh: 0.25
    rooms:
      - id: salon
        name: Salon
        color: cyan
        sensors:
          - {id: salon-temp, label: Température, placeholder: "--°C", color: cyan,
             source: "SNZB-02P · Zigbee2MQTT"}
          - {id: frigo-temp, label: Frigo, placeholder: "--°C", color: blue,
             source: "SNZB-02P", landing_pos: 2, type: fridge}
      - id: ext-terrasse
        name: Terrasse
        color: cyan_dim
        sensors: []
    zigbee_devices:
      plante-salon: {plant: plante-salon}
""")


def _write(tmp_path, text: str):
    path = tmp_path / "config.yml"
    path.write_text(text, encoding="utf-8")
    return str(path)


def test_starts_without_config(tmp_path):
    """Pas de config.yml (dev, premier lancement) : défauts + avertissement, page servie."""
    res = run_py(
        "import app\n"
        "r = app.server.test_client().get('/')\n"
        "print(r.status_code, 'HomeOS Extended v' in r.get_data(as_text=True))\n",
        HOMEOS_CONFIG_FILE=str(tmp_path / "absent.yml"),
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip().splitlines()[-1] == "200 True"
    assert "absente" in res.stderr          # avertissement de homeos_config
    assert "Traceback" not in res.stderr


def test_config_file_is_read(tmp_path):
    c = config_constants(HOMEOS_CONFIG_FILE=_write(tmp_path, GOOD))
    assert c["HOME_NAME"] == "Chez Test"
    assert c["ALERT_PLANT_WATER_MIN"] == 35
    assert c["ELECTRICITY_PRICE_KWH"] == 0.25
    # ROOMS garde la forme historique (tuples positionnels) attendue par le code.
    assert c["ROOMS"] == [
        ["salon", "Salon", "cyan", [
            ["salon-temp", "Température", "--°C", "cyan", "SNZB-02P · Zigbee2MQTT"],
            ["frigo-temp", "Frigo", "--°C", "blue", "SNZB-02P", 2, "fridge"],
        ]],
        ["ext-terrasse", "Terrasse", "cyan_dim", []],
    ]
    assert c["ZIGBEE_DEVICES"] == {"plante-salon": {"plant": "plante-salon"}}
    # Valeurs non fournies : défauts du service.
    assert c["EXTENDED_DASHBOARD_PORT"] == 8070


def test_rooms_feed_ext_data(tmp_path):
    res = run_py(
        "from modules import ext_data as d\n"
        "print(d.list_rooms('indoor'), d.list_rooms('outdoor'), d.list_appliances(), d.list_plants())\n",
        HOMEOS_CONFIG_FILE=_write(tmp_path, GOOD),
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip().splitlines()[-1] == (
        "[('salon', 'Salon', 'cyan')] [('ext-terrasse', 'Terrasse', 'cyan_dim')] "
        "[('frigo', 'Frigo', 'Salon')] [('plante-salon', 'plante-salon')]")


def test_deployment_env_wins(tmp_path):
    text = GOOD + "mqtt: {host: nas.local, port: 1999}\nserver: {port: 9000}\n"
    c = config_constants(HOMEOS_CONFIG_FILE=_write(tmp_path, text),
                         HOMEOS_MQTT_HOST="192.168.1.19", HOMEOS_MQTT_PORT="1883",
                         HOMEOS_PUBLIC_PORT="8071")
    assert c["MQTT_BROKER_HOST"] == "192.168.1.19"
    assert c["MQTT_BROKER_PORT"] == 1883
    assert c["EXTENDED_DASHBOARD_PORT"] == 8071


def test_retired_links_key_is_ignored(tmp_path):
    """Un config.yml déjà installé porte encore `links` (anciens boutons vers les
    autres dashboards) : le service démarre et n'en fait rien."""
    text = GOOD + 'links:\n  data_broker: {port: 8060, url: ""}\n  main_dashboard: {port: 8050, url: ""}\n'
    assert config_constants(HOMEOS_CONFIG_FILE=_write(tmp_path, text))["HOME_NAME"] == "Chez Test"


def test_no_links_to_other_dashboards(tmp_path):
    """La navigation entre services passe par le portail."""
    res = run_py(
        "import json\n"
        "from plotly.utils import PlotlyJSONEncoder\n"
        "from modules.ext_layout import build_layout\n"
        "text = json.dumps(build_layout(), cls=PlotlyJSONEncoder)\n"
        "print('topbar-clock' in text, 'btn-open-' in text, 'links-cfg' in text)\n",
        HOMEOS_CONFIG_FILE=_write(tmp_path, GOOD),
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip().splitlines()[-1] == "True False False"


def test_bad_config_message(tmp_path):
    """Clé inconnue + faute de type : message clair (chemin de la clé), pas de trace."""
    text = GOOD.replace("plant_water_min: 35", "plant_water_min: beaucoup") + "theme: sombre\n"
    res = run_py("import app", HOMEOS_CONFIG_FILE=_write(tmp_path, text))
    assert res.returncode == 3   # WORKER_BOOT_ERROR de gunicorn
    assert "Traceback" not in res.stderr
    assert "alerts.plant_water_min" in res.stderr
    assert "theme : clé inconnue" in res.stderr


def test_invalid_yaml_message(tmp_path):
    res = run_py("import config", HOMEOS_CONFIG_FILE=_write(tmp_path, "rooms: [\n"))
    assert res.returncode == 3   # WORKER_BOOT_ERROR de gunicorn
    assert "Traceback" not in res.stderr
    assert "YAML invalide" in res.stderr


def test_bad_sensor_shape_message(tmp_path):
    text = GOOD.replace("label: Frigo, ", "")
    res = run_py("import config", HOMEOS_CONFIG_FILE=_write(tmp_path, text))
    assert res.returncode == 3 and "Traceback" not in res.stderr
    assert "rooms.0.sensors.1.label : clé obligatoire absente" in res.stderr


def test_example_is_valid_and_equals_defaults():
    """config.example.yml = défauts du service, et passe le schéma."""
    import config
    from homeos_config import load_config

    example = ROOT / "config.example.yml"
    loaded = load_config({}, path=example, schema=config.SCHEMA)
    assert loaded == config.DEFAULTS


def _catalog_entry():
    path = PORTAL / "app" / "catalog" / "extended_dashboard.yml"
    if not path.is_file():
        pytest.skip("dépôt du portail absent : cohérence avec la fiche non vérifiée")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_catalog_entry_matches_repo():
    """La fiche du portail reprend le schéma et l'exemple du dépôt, à l'identique."""
    entry = _catalog_entry()
    schema = json.loads((ROOT / "config.schema.json").read_text(encoding="utf-8"))
    assert entry["config_schema"] == schema
    assert entry["config_default"] == (ROOT / "config.example.yml").read_text(encoding="utf-8")
    assert entry["ports"] == {"http": 8070}
    assert entry["depends_on"] == ["data_broker"]


def test_schema_documents_every_property():
    """Chaque propriété du schéma a un titre et une description (formulaire du portail)."""
    schema = json.loads((ROOT / "config.schema.json").read_text(encoding="utf-8"))
    missing = []

    def walk(node, path):
        for key, sub in node.get("properties", {}).items():
            if not (sub.get("title") and sub.get("description")):
                missing.append(f"{path}{key}")
            walk(sub, f"{path}{key}.")
            if isinstance(sub.get("items"), dict):
                walk(sub["items"], f"{path}{key}[].")
            if isinstance(sub.get("additionalProperties"), dict):
                walk(sub["additionalProperties"], f"{path}{key}.*.")

    walk(schema, "")
    assert missing == []
