# Lightweight open-source Chip EDA image for gk.packs.chip_eda (I1 / E1).
# Build: docker build -f deploy/docker/chip_eda.Dockerfile -t gongkong-chip-eda:local .
FROM alpine:3.21

RUN apk add --no-cache \
    verilator \
    yosys \
    g++ \
    make \
    perl \
    python3

WORKDIR /work
