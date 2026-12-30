FROM mcr.microsoft.com/devcontainers/python:1-3.12-bookworm
RUN rm -f /etc/apt/sources.list.d/*yarn* ; apt-get update || true ; apt-get install -y --no-install-recommends ffmpeg curl && rm -rf /var/lib/apt/lists/*
