# E57 Meshify — Hugging Face Spaces (Docker SDK)
# Author: Maneet Bhuyan (MIT License)

FROM python:3.11-slim-bookworm

WORKDIR /app

# Open3D runtime dependencies (USB / OpenMP / headless OpenGL & X11 shared libs)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libusb-1.0-0 \
    libgl1 \
    libegl1 \
    libglib2.0-0 \
    libgomp1 \
    libx11-6 \
    libxcb1 \
    libxext6 \
    libxrender1 \
    libxcursor1 \
    libxi6 \
    libxinerama1 \
    libxrandr2 \
    libxxf86vm1 \
    && rm -rf /var/lib/apt/lists/*

ENV OPEN3D_CPU_RENDERING=true

COPY backend/requirements.txt /app/requirements.txt

RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt

COPY backend/ /app/

RUN mkdir -p /app/uploads /app/static/meshes /app/static/samples /app/static/showcase \
    && python scripts/generate_sample.py \
    && useradd -m -u 1000 user \
    && chown -R 1000:1000 /app

USER 1000

ENV PORT=7860
EXPOSE 7860

CMD gunicorn --bind 0.0.0.0:7860 --workers 1 --threads 2 --timeout 600 --keep-alive 75 app:app
