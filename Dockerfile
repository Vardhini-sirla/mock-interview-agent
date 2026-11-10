# syntax=docker/dockerfile:1
FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# Non-root user for runtime
ARG UID=10001
RUN adduser --disabled-password --gecos "" --home /home/appuser --uid ${UID} appuser

WORKDIR /home/appuser

# Dependencies first for layer caching
COPY requirements.txt .
RUN pip install -r requirements.txt

# App code (.dockerignore keeps .env, venv, logs out)
COPY --chown=appuser:appuser . .

USER appuser

# Download Silero VAD and other plugin assets at build time
RUN python agent.py download-files

CMD ["python", "agent.py", "start"]
