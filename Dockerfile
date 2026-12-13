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

# AI inference environment
RUN apt-get update && apt-get install -y --no-install-recommends \
    python3-venv \
    && rm -rf /var/lib/apt/lists/*

RUN python3 -m venv --system-site-packages /opt/venv

ENV PATH="/opt/venv/bin:${PATH}"
ENV HF_HOME=/models/huggingface
ENV TORCH_HOME=/models/torch

RUN pip install --no-cache-dir --upgrade pip

RUN pip install --no-cache-dir \
    torch torchvision \
    --index-url https://download.pytorch.org/whl/cu128

RUN pip install --no-cache-dir open_clip_torch

WORKDIR /workspace

CMD ["/bin/bash"]