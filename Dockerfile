FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1

RUN useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin gateway \
 && mkdir -p /data && chown gateway:gateway /data

WORKDIR /app
# Behind restrictions? docker compose build --build-arg PIP_INDEX_URL=https://package-mirror.liara.ir/repository/pypi/simple
ARG PIP_INDEX_URL=https://pypi.org/simple
ARG WITH_EITAA=0
COPY requirements.txt requirements-telegram.txt requirements-eitaa.txt ./
RUN pip install --default-timeout=60 --index-url "$PIP_INDEX_URL" -r requirements.txt \
 && pip install --default-timeout=60 --index-url "$PIP_INDEX_URL" --no-deps --require-hashes -r requirements-telegram.txt \
 && if [ "$WITH_EITAA" = "1" ]; then pip install --default-timeout=60 --index-url "$PIP_INDEX_URL" -r requirements-eitaa.txt; fi

COPY gateway ./gateway

USER gateway
EXPOSE 8080
VOLUME ["/data"]

HEALTHCHECK --interval=15s --timeout=4s --start-period=10s --retries=3 \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=3).status==200 else 1)"

# Exactly one worker: live connections are held in this process's memory.
CMD ["uvicorn", "gateway.asgi:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", \
     "--workers", "1", "--no-access-log", "--log-level", "warning"]
