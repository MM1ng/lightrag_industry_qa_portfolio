FROM python:3.11-slim-trixie
ARG SOURCE_REVISION
LABEL org.opencontainers.image.revision=$SOURCE_REVISION
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1 PYTHONPATH=/app/src
WORKDIR /app
RUN apt-get update && apt-get install --no-install-recommends -y curl libgl1 libglib2.0-0 libgomp1 && rm -rf /var/lib/apt/lists/*
COPY deploy/docker/backend-runtime.lock /tmp/runtime.lock
RUN python -m pip install -r /tmp/runtime.lock
COPY src ./src
COPY migrations ./migrations
COPY alembic.ini .
COPY evaluation/bootstrap_suites/ ./evaluation/bootstrap_suites/
COPY data/evaluation/industrial_pump_golden_set_50.jsonl ./data/evaluation/
COPY scripts/check_active_indexes.py ./scripts/
COPY tools/docker_acceptance.py ./tools/
COPY deploy/docker/start_backend.py .
RUN useradd --create-home --uid 10001 appuser
USER appuser
EXPOSE 8000
HEALTHCHECK --interval=10s --timeout=4s --start-period=20s --retries=4 CMD curl -fsS http://127.0.0.1:8000/readyz || exit 1
CMD ["python", "/app/start_backend.py"]