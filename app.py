"""
HomeOS extended_dashboard — app.py
Dashboard d'analyse avancée : aucune connexion externe, lecture exclusive de
data/cache.db (alimentée par le processus indépendant data_broker).
Lancement : python app.py
Accès     : http://<host>:<EXTENDED_DASHBOARD_PORT>  (8070 par défaut)
"""

import logging
import os

from dash import Dash

# Journalisation configurée AVANT de lire la config : l'avertissement « config.yml
# absent » de homeos_config sort ainsi au même format que le reste.
_LOG_LEVEL = getattr(logging, os.environ.get("HOMEOS_LOG_LEVEL", "INFO").upper(), logging.INFO)
logging.basicConfig(
    level=_LOG_LEVEL,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
    datefmt="%H:%M:%S",
)

import config as CFG  # noqa: E402 — config.yml lu ici (arrêt propre si invalide)
from homeos_profiles import picker_tag  # noqa: E402
from version import APP_VERSION  # noqa: E402

app = Dash(
    __name__,
    title=f"HomeOS Extended v{APP_VERSION} — {CFG.HOME_NAME}",
    update_title=None,
    suppress_callback_exceptions=True,
)

# Profils homeOS : sélecteur « Qui est-ce ? » servi par le portail
# (HOMEOS_PORTAL_URL ; rien sans elle). Il lit ?hos_profile= ou le cookie du
# service et expose window.homeos.profile. Le script est chargé par le
# navigateur : un portail injoignable ne bloque jamais la page. Ce dashboard n'a
# qu'un thème et aucune préférence propre pour l'instant : global.theme est ignoré.
_PICKER = picker_tag("extended_dashboard")
if _PICKER:
    app.index_string = app.index_string.replace("{%css%}", "{%css%}\n        " + _PICKER, 1)

from modules.ext_layout import build_layout
app.layout = build_layout()

import modules.ext_callbacks  # noqa: F401 — enregistre les @callback

server = app.server  # WSGI entry point pour gunicorn (app:server)


# ── Registre homeOS : /health + annonce au portail ───────────────────────────
# Convention : cf. portal/README.md. Broker et port annoncé : config.yml, sauf
# si le déploiement pose HOMEOS_MQTT_HOST / HOMEOS_MQTT_PORT / HOMEOS_PUBLIC_PORT
# (déjà appliqués par config.py).

@server.route("/health")
def health():
    return {"status": "ok", "version": APP_VERSION}


from homeos_announce import announce  # noqa: E402

announce(
    "extended_dashboard", "Extended Dashboard",
    port=CFG.EXTENDED_DASHBOARD_PORT,
    description="Historiques et analyses",
    category="dashboard", icon="chart", order=20, version=APP_VERSION,
    mqtt_host=getattr(CFG, "MQTT_BROKER_HOST", None),
    mqtt_port=getattr(CFG, "MQTT_BROKER_PORT", None),
    mqtt_username=getattr(CFG, "MQTT_USERNAME", "") or None,
    mqtt_password=getattr(CFG, "MQTT_PASSWORD", "") or None,
)

if __name__ == "__main__":
    # Lancement direct (développement) : réglages server.* de config.yml.
    logging.info("HomeOS extended_dashboard démarrage — http://%s:%s",
                 CFG.DASH_HOST, CFG.EXTENDED_DASHBOARD_PORT)
    app.run(
        host=CFG.DASH_HOST,
        port=CFG.EXTENDED_DASHBOARD_PORT,
        debug=CFG.DASH_DEBUG,
    )
