FROM nvidia/cuda:12.8.0-runtime-ubuntu24.04

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    PYTHONPATH="/app/src:/app/vendor_helpers" \
    MEDIA8_USE_NVENC=1 \
    LD_LIBRARY_PATH="/opt/venv/lib/python3.12/site-packages/nvidia/cudnn/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cublas/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cufft/lib:/opt/venv/lib/python3.12/site-packages/nvidia/cuda_runtime/lib:/opt/venv/lib/python3.12/site-packages/nvidia/curand/lib:/opt/venv/lib/python3.12/site-packages/nvidia/nvjitlink/lib:/usr/local/nvidia/lib:/usr/local/nvidia/lib64"

RUN apt-get update && apt-get install -y --no-install-recommends \
    python3.12 \
    python3.12-venv \
    python3.12-dev \
    curl \
    git \
    ca-certificates \
    xz-utils \
    libgl1 \
    libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# Pinned BtbN static FFmpeg 8.0 (inclui h264_nvenc / hevc_nvenc / av1_nvenc / libass / loudnorm / sidechaincompress)
ARG FFMPEG_RELEASE=https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-02-28-12-59
ARG FFMPEG_BUILD=ffmpeg-n8.0.1-66-g27b8d1a017
ARG FFMPEG_SHA256_AMD64=26d2ecd0cefba99f9d1ea92252a3a4f743a58df4c1c3cf9f8bbaaa40b1fca5b0
RUN curl -fsSL -o /tmp/ffmpeg.tar.xz "$FFMPEG_RELEASE/$FFMPEG_BUILD-linux64-gpl-8.0.tar.xz" \
    && echo "$FFMPEG_SHA256_AMD64  /tmp/ffmpeg.tar.xz" | sha256sum -c - \
    && tar -xJf /tmp/ffmpeg.tar.xz -C /usr/local/bin --strip-components=2 --wildcards '*/bin/ffmpeg' '*/bin/ffprobe' \
    && rm /tmp/ffmpeg.tar.xz \
    && ffmpeg -version

RUN python3.12 -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade "pip>=24.2" "setuptools<81" wheel uv

WORKDIR /app

# 1. Runtime CUDA 12 (<1.24) + OpenCV Headless + FastAPI + httpx + MCP SDK
RUN uv pip install --python /opt/venv/bin/python \
    "onnxruntime-gpu>=1.20.0,<1.24" \
    "nvidia-cublas-cu12>=12.4" \
    "nvidia-cudnn-cu12>=9.0" \
    "nvidia-cufft-cu12>=11.0" \
    "nvidia-cuda-runtime-cu12>=12.4" \
    "nvidia-curand-cu12>=10.3" \
    "nvidia-nvjitlink-cu12>=12.4" \
    "numpy>=1.26,<3" \
    "opencv-python-headless>=4.10,<5" \
    "Pillow>=12.1.1,<14" \
    "PyYAML>=6.0" \
    "fastapi>=0.115.0" \
    "uvicorn[standard]>=0.32.0" \
    "python-multipart>=0.0.12" \
    "pydantic>=2.9.0" \
    "pydantic-settings>=2.6.0" \
    "aiofiles>=24.1.0" \
    "httpx>=0.28.0" \
    "mcp>=2.0.0,<3" \
    "boto3>=1.35.0" \
    "jsonschema>=4.23,<5" \
    "portalocker>=3.2,<4" \
    "zstandard>=0.23,<1" \
    "pytest>=8.0"

# 2. RapidOCR sem sobrescrever opencv-python-headless nem onnxruntime-gpu
RUN uv pip install --python /opt/venv/bin/python "rapidocr-onnxruntime>=1.3,<2" \
    && (/opt/venv/bin/python -m pip uninstall -y opencv-python onnxruntime || true) \
    && uv pip install --python /opt/venv/bin/python --reinstall --no-deps \
        "opencv-python-headless>=4.10,<5" \
        "onnxruntime-gpu>=1.20.0,<1.24"

COPY vendor_helpers ./vendor_helpers
COPY pyproject.toml ./
COPY src ./src
COPY scripts ./scripts
RUN uv pip install --python /opt/venv/bin/python --no-deps --no-build-isolation -e .

# Validação em build: ONNX CUDA + libs CUDA 12 + MCP SDK + boto3
RUN python -c "import cv2, onnxruntime as ort, rapidocr_onnxruntime, mcp, boto3; provs = ort.get_available_providers(); print('ORT providers:', provs); assert 'CUDAExecutionProvider' in provs" \
    && ! ldd /opt/venv/lib/python3.12/site-packages/onnxruntime/capi/libonnxruntime_providers_cuda.so | grep -q "not found"

RUN mkdir -p /data/jobs /data/state /data/m8studio

EXPOSE 8780
CMD ["uvicorn", "media8_engine.api:app", "--host", "0.0.0.0", "--port", "8780"]
