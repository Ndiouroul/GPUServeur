# syntax=docker/dockerfile:1
# =============================================================================
#  gpuserv — image d'inférence GPU (reconstruction)
#
#  Base PyTorch CUDA. Remplacer par le moteur réel (vLLM, TGI, etc.).
#  Volumineuse : à construire uniquement avec le profil Compose `gpu`.
# =============================================================================
FROM pytorch/pytorch:2.4.0-cuda12.1-cudnn9-runtime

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

COPY requirements/ /tmp/requirements/
RUN pip install -r /tmp/requirements/inference.txt

COPY . .

RUN useradd --create-home --uid 1000 appuser \
 && chown -R appuser:appuser /app
USER appuser

EXPOSE 8000

CMD ["uvicorn", "inference.server:app", "--host", "0.0.0.0", "--port", "8000"]
