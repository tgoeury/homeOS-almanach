# syntax=docker/dockerfile:1
#
# HomeOS extended_dashboard — dashboard d'analyse avancée, lecture seule sur
# data/cache.db. Aucune dépendance système particulière (pas de nmap/VLC/ffmpeg).
# Multi-arch : linux/amd64 (PC Ubuntu 22) et linux/arm64 (RPi 3 avec OS 64-bit)
#
# Build image locale :
#   docker build -t homeos-extended-dashboard .
#
# Installation normale : par le store du portail homeOS (fiche
# extended_dashboard du catalogue). Lancement à la main :
#   docker run -d --name homeos-extended-dashboard \
#     -p 8070:8070 \
#     -v $(pwd)/config:/app/config:ro \
#     -v /home/pi/homeos/services/data_broker/data:/app/data \
#     homeos-extended-dashboard
#
# config/ contient config.yml (modèle : config.example.yml) ; il est monté en
# DOSSIER et en lecture seule. Sans lui : valeurs par défaut + avertissement.
#
# IMPORTANT : le volume /app/data doit être LE MÊME répertoire hôte que le
# data/ du data_broker (celui qui contient cache.db).
#
# Le volume data est monté en LECTURE-ÉCRITURE, et non :ro. Ce n'est pas parce
# que le dashboard modifie les données — il ne fait que lire — mais parce que
# cache.db est en mode WAL : SQLite doit pouvoir écrire les fichiers annexes
# cache.db-wal et cache.db-shm même pour une simple lecture. Avec un montage
# :ro, toute requête échoue sur « attempt to write a readonly database »
# (`immutable=1` lèverait l'erreur mais suppose un fichier figé, ce qui est faux
# tant que data_broker écrit).

FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1
ENV PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

RUN useradd --create-home appuser \
    && mkdir -p data config \
    && chown -R appuser:appuser /app

USER appuser

EXPOSE 8070

# /health : convention du portail homeOS (cf. portal/README.md). Pas de curl
# dans l'image slim : la sonde passe par Python.
# Sonde en bash : lancer un interpréteur Python toutes les 30 s coûtait ~40 fois plus de CPU.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD bash -c 'exec 3<>/dev/tcp/127.0.0.1/8070 && printf "GET /health HTTP/1.0\r\n\r\n" >&3 && read -r -t 4 _ c _ <&3 && [ "$c" = 200 ]' || exit 1

CMD ["gunicorn", "app:server", "-b", "0.0.0.0:8070", "-w", "1", "--timeout", "300"]
