# syntax=docker/dockerfile:1
# =============================================================================
#  gpuserv — Dockerfile de reconstruction
#
#  ⚠️  Généré à partir de l'arborescence ; le point d'entrée et les dépendances
#       restent à confirmer avec les vraies sources.
#
#  Build :
#      docker build -f dockerfiles/Dockerfile -t gpuserv/app:dev .
# =============================================================================
FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        build-essential \
        libpq-dev \
        curl \
 && rm -rf /var/lib/apt/lists/*

# Les fichiers de requirements référencent base.txt en chemin relatif.
COPY requirements/ /tmp/requirements/
RUN pip install -r /tmp/requirements/prod.txt

COPY . .

# UID 1000 pour rester compatible avec les volumes montés depuis l'hôte.
RUN useradd --create-home --uid 1000 appuser \
 && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["gunicorn", "--bind", "0.0.0.0:8000", "--workers", "2", "--access-logfile", "-", "flask_app.wsgi:app"]
