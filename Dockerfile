# One image for every Sika Ledger process (Bit 13): the API, the relay, the
# consumers, the webhook sender, the recovery job and the provider simulator.
# Each compose service runs it with a different command.

# --- Stage 1: build wheels (compilers and headers stay out of the final image) ---
FROM python:3.15-slim AS build
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY requirements.txt /tmp/
RUN pip wheel --wheel-dir /wheels -r /tmp/requirements.txt

# --- Stage 2: the runtime image -----------------------------------------------------
FROM python:3.15-slim
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus \
    LOG_FORMAT=json
WORKDIR /app

COPY --from=build /wheels /wheels
RUN pip install --no-index /wheels/* && rm -rf /wheels

COPY . .
# Static files for the admin, collected at build time. The values here only let
# settings load during the build; real ones are given when the container runs.
RUN DJANGO_DEBUG=false DJANGO_SECRET_KEY=build-only FIELD_ENCRYPTION_KEYS=build-only \
    POSTGRES_PASSWORD=build-only \
    python manage.py collectstatic --noinput --verbosity 0

# Never run as root: a compromised process gets as little as possible.
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin sika \
    && mkdir -p /tmp/prometheus && chown sika /tmp/prometheus
USER sika

EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=3s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/', timeout=2).status == 200 else 1)"
CMD ["gunicorn", "config.wsgi", "--config", "config/gunicorn.conf.py"]
