FROM jellyfin/jellyfin:latest

USER root

RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      python3 python3-pip curl ca-certificates socat \
 && pip3 install --no-cache-dir --break-system-packages yt-dlp ytmusicapi mutagen requests \
 && rm -rf /var/lib/apt/lists/*

COPY sync.py /opt/sync/sync.py
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh

EXPOSE 10000

ENTRYPOINT ["/entrypoint.sh"]
