# syntax=docker/dockerfile:1.7

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore
WORKDIR /app
RUN groupadd --system app && useradd --system --gid app --no-create-home --shell /usr/sbin/nologin app

# --- runtime image ----------------------------------------------------------
FROM base AS runtime
COPY requirements.txt ./
RUN pip install -r requirements.txt
# Code stays root-owned and read-only for the app user.
COPY alembic.ini main.py ./
COPY alembic ./alembic
COPY bot ./bot
COPY db ./db
USER app
HEALTHCHECK --interval=60s --timeout=5s --start-period=90s --retries=3 \
    CMD ["python", "-m", "bot.healthcheck"]
CMD ["python", "main.py"]

# --- test image (CI and local test runs) ------------------------------------
FROM runtime AS test
USER root
COPY requirements-dev.txt ./
RUN pip install -r requirements-dev.txt
COPY pyproject.toml ./
COPY tests ./tests
# The code is read-only for the app user; coverage data goes to /tmp.
ENV COVERAGE_FILE=/tmp/.coverage
USER app
CMD ["pytest", "-p", "no:cacheprovider"]
