FROM python:3.12-slim

# Saaras may reject what a browser records (iOS Safari sends audio/mp4); ffmpeg converts it.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1
WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY server ./server
COPY web ./web

# Only the two folders the app writes to belong to the user it runs as.
RUN useradd --system --create-home app \
    && mkdir -p data server/data \
    && chown app data server/data
USER app

# One process: call state lives in memory. --no-proxy-headers leaves X-Forwarded-For to the app,
# which reads it only when KAVALIS_TRUST_PROXY=1.
CMD ["sh", "-c", "exec uvicorn server.app:app --host 0.0.0.0 --port \"${PORT:-8000}\" --no-proxy-headers --timeout-graceful-shutdown 2"]
