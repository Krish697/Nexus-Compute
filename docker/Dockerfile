# ──────────────────────────────────────────────
# NexusCompute — Base Worker Image
# Lightweight Python image with ML libraries + wrapper entry point.
# Approx ~200MB — pulls in <30s on campus Wi-Fi.
#
# Build:  docker build -t nexus-base-image .
# Push:   docker tag nexus-base-image hunter201105/nexus-base-image:latest
#         docker push hunter201105/nexus-base-image:latest
# ──────────────────────────────────────────────

FROM python:3.11-slim

# Prevent Python from writing .pyc files and buffering stdout/stderr
ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1

# Set working directory
WORKDIR /app

# Install system dependencies for numpy/pandas (minimal)
RUN apt-get update && \
    apt-get install -y --no-install-recommends gcc g++ && \
    rm -rf /var/lib/apt/lists/*

# Install Python dependencies
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && \
    apt-get purge -y --auto-remove gcc g++

# Copy the universal wrapper script
COPY wrapper.py .

# The container doesn't know what to do until env vars are injected
# ENV vars set at runtime by the Host Manager:
#   MASTER_URL      — Master server address (e.g., http://192.168.1.100:5000)
#   TASK_ID         — Unique task identifier
#   SHARD_INDEX     — Which shard this container processes
#   WORKER_ID       — Host Manager's worker ID
#   TASK_TYPE       — "csv_merge" or "gradient_avg"

ENTRYPOINT ["python", "wrapper.py"]
