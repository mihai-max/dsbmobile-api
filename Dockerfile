FROM python:3.12-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY dsbmobile ./dsbmobile
RUN pip install --no-cache-dir ".[server]" \
    && useradd -r -u 10001 app \
    && mkdir -p /data && chown app /data

USER app
ENV DSB_CACHE_SECONDS=60 \
    DSB_ARCHIVE_DIR=/data \
    DSB_ARCHIVE_INTERVAL=300 \
    DSB_ARCHIVE_KEEP_DAYS=0 \
    DSB_ENV_FILE=/data/.env \
    PYTHONUNBUFFERED=1
VOLUME ["/data"]
EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=4)"

CMD ["uvicorn", "dsbmobile.server:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
