# Stage 1: install the pinned dependencies into an isolated folder
FROM python:3.12-slim-bookworm AS builder
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

# Stage 2: run the tests. A failing test fails the image build, so no image is pushed.
# Only tests that need neither Postgres nor Node run here; CI runs all of them (docs/OPERATIONS.md, CI).
FROM python:3.12-slim-bookworm AS test
WORKDIR /app
# No .pyc files: the runtime stage copies the tested code from here.
ENV PYTHONDONTWRITEBYTECODE=1
COPY --from=builder /install /usr/local
COPY requirements.txt requirements-dev.txt ./
RUN pip install --no-cache-dir -r requirements-dev.txt
COPY main.py conftest.py ./
COPY app/ app/
COPY test_*.py ./
RUN python -m pytest -q -p no:cacheprovider

# Stage 3: small runtime image
FROM python:3.12-slim-bookworm AS runtime
WORKDIR /app

# Apply OS security updates, remove pip (not needed at runtime; the base image's
# pip 25.0.1 had 5 known CVEs in the image scan), then create an unprivileged user (uid 65532).
# The build reuses this layer from its cache, so it would keep old packages after Debian
# publishes a fix. When the image scan blocks on a fixed package, set APT_REFRESH to today's
# date: the changed command makes the build run the upgrade again (docs/DECISIONS.md).
ARG APT_REFRESH=2026-12-16
RUN echo "apt refresh $APT_REFRESH" \
 && apt-get update \
 && apt-get -y upgrade \
 && rm -rf /var/lib/apt/lists/* \
 && pip uninstall -y pip \
 && groupadd -r -g 65532 appgroup \
 && useradd -r -u 65532 -g appgroup appuser

COPY --from=builder /install /usr/local
# The app is copied from the test stage: the image ships exactly the code that passed the
# tests, and the runtime stage depends on the test stage, so the tests cannot be skipped.
# Every Python file or folder the app needs must be copied here (docs/DECISIONS.md).
COPY --from=test --chown=65532:65532 /app/main.py .
COPY --from=test --chown=65532:65532 /app/app/ app/

# Never run as root
USER 65532:65532

ENV PORT=8080
EXPOSE 8080

# No Docker HEALTHCHECK: on VibeHub, Kubernetes ignores it and probes
# /healthz (liveness) and /readyz (readiness) itself.

# python is PID 1, so SIGTERM reaches uvicorn and it shuts down gracefully
CMD ["python", "main.py"]
