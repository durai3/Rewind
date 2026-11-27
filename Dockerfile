# agent-bench: Flight Recorder dashboard + benchmark CLI
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /app

# Install the package first so source-only edits to configs/skills reuse this layer.
# pytest is a runtime dependency here: the software sandbox runs `python -I -m pytest`
# on generated code with the interpreter that runs agent-bench.
COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir . "pytest>=8.0"

COPY configs ./configs
COPY skills ./skills
COPY principles ./principles
COPY teams ./teams
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/entrypoint.sh

# Unprivileged runtime user. The entrypoint rewrites configs/, and logs/ and
# reports/ are the compose bind mounts, so all three must be writable.
RUN useradd --create-home --uid 1000 bench \
    && mkdir -p logs reports \
    && chown -R bench:bench configs logs reports
USER bench

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4)"]

ENTRYPOINT ["entrypoint.sh"]
# 0.0.0.0 is required for the port mapping to reach uvicorn; the container is the
# isolation boundary the trigger endpoint needs (see README "Security").
CMD ["agent-bench", "dashboard", "--host", "0.0.0.0", "--port", "8000", "--db", "logs/telemetry_metrics.db"]
