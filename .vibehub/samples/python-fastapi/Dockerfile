FROM python:3.12-slim AS builder
WORKDIR /app
RUN pip install --no-cache-dir --upgrade pip
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.12-slim AS runtime
WORKDIR /app
COPY .vibehub/samples/_shared/debian-apt-upgrade.sh /tmp/vibehub-debian-upgrade.sh
RUN sh /tmp/vibehub-debian-upgrade.sh && rm /tmp/vibehub-debian-upgrade.sh \
 && groupadd -r appgroup && useradd -r -g appgroup -u 1000 appuser
COPY --from=builder /install /usr/local
COPY --chown=appuser:appgroup . .
USER appuser
ENV PORT=8000
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c \
  "import os, urllib.request; urllib.request.urlopen(f'http://localhost:{os.environ.get(\"PORT\", \"8000\")}/healthz')"
CMD ["sh", "-c", "uvicorn main:app --host 0.0.0.0 --port ${PORT:-8000}"]
