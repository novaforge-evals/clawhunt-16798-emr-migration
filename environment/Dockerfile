FROM python:3.12-slim@sha256:0000000000000000000000000000000000000000000000000000000000000000
# Note: replace the placeholder digest above with your registry mirror's verified python:3.12-slim digest when building in an online CI environment.
LABEL org.opencontainers.image.title="clawhunt-16798-emr-migration"
LABEL org.opencontainers.image.licenses="Apache-2.0"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    EMR_DB_PATH=/app/data/emr.db \
    EMR_PII_SALT=harbor-emr-synthetic-salt-v1

RUN groupadd --system app && useradd --system --gid app --create-home app
WORKDIR /app

COPY environment/requirements.lock /app/environment/requirements.lock
RUN pip install --no-cache-dir -r /app/environment/requirements.lock

COPY environment/seed_data.py /app/environment/seed_data.py
COPY workspace /app/workspace
COPY tests /app/tests
COPY solution /app/solution

RUN mkdir -p /app/data && \
    python3 /app/environment/seed_data.py --db /app/data/emr.db --seed 20261226 --manifest /app/data/seed_manifest.json && \
    chown -R app:app /app/data /app/workspace && \
    chmod -R a-w /app/tests

USER app
WORKDIR /app/workspace
EXPOSE 8000
CMD ["uvicorn", "emr_service.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
