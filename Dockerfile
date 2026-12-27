FROM python:3.11-slim-bullseye

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8080

WORKDIR /app

# ffmpeg reads the subtitle tracks out of a video container and writes SRT.
# Only the demuxers and subtitle decoders are used at runtime; no video is
# ever decoded, so this stays cheap on a 0.1 vCPU instance.
RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN groupadd -r appuser && useradd --no-log-init -r -g appuser appuser

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY --chown=appuser:appuser StreamBot/ ./StreamBot/

USER appuser
EXPOSE 8080

CMD ["python", "-m", "StreamBot"]
