# InvoiceIQ - one container serves the API and the built UI on $PORT.
# ---------------------------------------------------------------- 1. build the React UI
FROM node:22-alpine AS ui
WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# ---------------------------------------------------------------- 2. Python runtime with Tesseract OCR
FROM python:3.10-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN apt-get update \
 && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install -r backend/requirements.txt
COPY backend/ backend/
COPY scripts/ scripts/
COPY data/ data/
COPY demo_inputs/ demo_inputs/
COPY reports/ reports/
COPY --from=ui /ui/dist frontend/dist
RUN chmod +x scripts/docker-entrypoint.sh && useradd --create-home --uid 10001 app && mkdir -p storage && chown -R app /app/storage
USER app
# production: no CORS (same origin), demo reset refused. Secrets (API keys, access password) come from the host.
ENV INVOICEIQ_ENVIRONMENT=production INVOICEIQ_LOG_LEVEL=INFO PORT=8000
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=40s CMD python -c "import urllib.request,os;urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\",\"8000\")}/api/health')" || exit 1
ENTRYPOINT ["scripts/docker-entrypoint.sh"]
