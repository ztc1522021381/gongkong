# Reproducible Open-Source PLC / Test Runner image (E1).
# Build: docker build -f deploy/docker/plc.Dockerfile -t gongkong-plc:local .
FROM python:3.12-slim

WORKDIR /work
ENV PYTHONUTF8=1 PYTHONDONTWRITEBYTECODE=1
