FROM ubuntu:24.04

LABEL description="GoPro timelapse processing pipeline"

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    NVIDIA_VISIBLE_DEVICES=all \
    NVIDIA_DRIVER_CAPABILITIES=compute,video,utility

RUN apt-get update && apt-get install -y --no-install-recommends \
    ffmpeg \
    imagemagick \
    libimage-exiftool-perl \
    python3 \
    python3-numpy \
    python3-opencv \
    python3-pil \
    python3-yaml \
    python3-tqdm \
    sqlite3 \
    parallel \
    jq \
    procps \
    time \
    ca-certificates \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /workspace

CMD ["/bin/bash"]