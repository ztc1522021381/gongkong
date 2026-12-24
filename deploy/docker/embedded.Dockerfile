# Reproducible Open-Source Embedded (PlatformIO + Renode) image skeleton (E1 / F5).
# Build: docker build -f deploy/docker/embedded.Dockerfile -t gongkong-embedded:local .
FROM python:3.12-slim

RUN pip install --no-cache-dir platformio

WORKDIR /work
ENV PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
