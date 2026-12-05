# syntax=docker/dockerfile:1

# ---------------------------------------------------------------------------
# Stage 1: build the dependency environment
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY requirements.lock /build/requirements.lock

RUN python -m venv /opt/venv \
 && /opt/venv/bin/pip install --no-deps --require-virtualenv \
      -r /build/requirements.lock

# --no-deps is deliberate, not an optimisation. requirements.lock is already the
# complete transitive closure, so letting the resolver walk the graph again at
# build time would be the exact mechanism by which a pinned build silently
# acquires an unpinned package.

# ---------------------------------------------------------------------------
# Stage 2: runtime
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS runtime

ENV PATH="/opt/venv/bin:/usr/local/bin:$PATH" \
    PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONHASHSEED=0

# PYTHONHASHSEED=0 is required, not cosmetic. Several digests in this system are
# computed over dict-derived canonical JSON. Python's per-process string hash
# randomisation would otherwise make the ledger head hash differ between two runs
# of identical code on identical input, which is invariant I5 failing in CI while
# passing locally.

RUN groupadd --system apm \
 && useradd --system --gid apm --home-dir /app --shell /usr/sbin/nologin apm

WORKDIR /app

COPY --from=builder /opt/venv /opt/venv
COPY src ./src
COPY data ./data

RUN mkdir -p /app/out /app/bench && chown -R apm:apm /app

USER apm

ENTRYPOINT ["python", "-m", "apm.cli"]
CMD ["run"]

# Build context carries no network requirement and no API key. `docker run`
# succeeds with no credentials, which is what the reproducibility mandate needs.

# ---------------------------------------------------------------------------
# Stage 3: test image (not part of the runtime target)
# ---------------------------------------------------------------------------
# Kept as a separate stage so the shipped image stays free of dev tooling while
# `docker build --target test` still reproduces the full suite in CI.
FROM python:3.11-slim AS test

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/app/src \
    PYTHONHASHSEED=0

WORKDIR /app
COPY requirements.lock requirements-dev.txt ./
RUN pip install --no-deps -r requirements-dev.txt

COPY src ./src
COPY data ./data
COPY tests ./tests
COPY pyproject.toml ./

CMD ["python", "-m", "pytest", "-q"]
