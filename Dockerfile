# One image for the Python services: api, workers, mcp, migrate, seed (see docker-compose.yml).
FROM python:3.12.11-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /srv

# Exact versions the test suite passed on.
COPY requirements.lock .
RUN pip install --timeout 180 --retries 10 -r requirements.lock

COPY app ./app
COPY seed ./seed
COPY scripts ./scripts
COPY evals ./evals
COPY pytest.ini ./

# Never run as root.
RUN useradd --create-home --uid 10001 metamob && chown -R metamob /srv
USER metamob

EXPOSE 8000 8001
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
