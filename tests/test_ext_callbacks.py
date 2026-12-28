"""Rendu des onglets : chaque callback s'exécute sur une base vide puis remplie."""
import time
from unittest.mock import patch

import pytest

from modules import ext_callbacks as cb
from modules import ext_data
from modules.data_cache import DataCache

ROOMS = [("salon", "Salon", "cyan")]


@pytest.fixture(params=["vide", "remplie"])
def dc(request, tmp_path):
    ext_data._closed_days.clear()
    ext_data._extremes_cache.clear()
    cache = DataCache(path=tmp_path / "test.db")
    if request.param == "remplie":
        now = time.time()
        for name in ("sensor_salon_temperature", "sensor_salon_humidity", "enedis_daily",
                     "network_devices_count", "weather_temperature"):
            cache.log_raw(name, now - 90_000, 10, "", "t")
            cache.log_raw(name, now - 60, 20, "", "t")
        cache.write("sensor.salon.temperature", 20)
        cache.write("network.devices", [{"ip": "192.168.1.1", "name": "box"}])
        cache.write("weather.snapshot", {})
    with patch.object(ext_data, "data_cache", cache), patch.object(cb, "data_cache", cache), \
         patch.object(cb, "ROOMS", ROOMS), patch.object(cb, "ROOMS_INDOOR", ROOMS):
        cache.filled = request.param == "remplie"
        yield cache


def test_accueil(dc):
    out = cb.update_accueil(0, "accueil")
    states = [row.children[1].children for row in out[-1]]
    if dc.filled:
        assert out[0] == "20.0°C" and out[1].startswith("▲ +10.0")
        assert states == ["À JOUR"] * 4
    else:
        assert out[0] == "—"
        assert states == ["AUCUNE DONNÉE"] * 4


def test_other_tabs(dc):
    temp, _hum = cb.update_capteurs_hist(0, ["salon"], None, None, None, "capteurs")
    assert bool(temp["data"]) is dc.filled
    cb.update_capteurs_recent(0, ["salon"], None, None, None, "capteurs")
    cb.update_capteurs_latest(0, "capteurs")
    cb.update_plantes(0, ["ficus"], "plantes")
    cb.update_enedis_graphs(0, None, None, None, None, None, None, "kWh", ["on"], "enedis")
    cb.update_reseau(0, None, None, None, "reseau")
