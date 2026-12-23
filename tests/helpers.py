"""
Aides de test : lancer un bout de Python dans un sous-processus, à la racine du
dépôt, avec un environnement maîtrisé. Indispensable pour config.py, qui est lu
une seule fois à l'import (comme au démarrage du conteneur).
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORTAL = ROOT.parent / "portal"

# Variables qui fuiraient de l'environnement du développeur vers les tests.
_SCRUB = ("HOMEOS_CONFIG_FILE", "HOMEOS_PORTAL_URL", "HOMEOS_MQTT_HOST", "HOMEOS_MQTT_PORT",
          "HOMEOS_MQTT_USERNAME", "HOMEOS_MQTT_PASSWORD", "HOMEOS_PUBLIC_HOST",
          "HOMEOS_PUBLIC_PORT", "HOMEOS_PUBLIC_URL", "HOMEOS_HOST_LABEL")


def run_py(code: str, **env: str) -> subprocess.CompletedProcess:
    """Exécute `code` (python -c) depuis la racine du dépôt. Annonce MQTT coupée."""
    full = {k: v for k, v in os.environ.items() if k not in _SCRUB}
    full.update({"HOMEOS_ANNOUNCE": "0", "PYTHONDONTWRITEBYTECODE": "1"})
    full.update(env)
    return subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=full,
                          capture_output=True, text=True, timeout=120)


def config_constants(**env: str) -> dict:
    """Constantes posées par config.py (JSON), lues dans un sous-processus."""
    code = (
        "import json, config as C\n"
        "print(json.dumps({k: getattr(C, k) for k in dir(C) if k.isupper()}, default=repr))\n"
    )
    res = run_py(code, **env)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])
