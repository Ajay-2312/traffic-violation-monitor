FROM python:3.12-slim-bookworm
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 PIP_NO_CACHE_DIR=1 \
    DATA_DIR=/data MPLCONFIGDIR=/tmp/matplotlib
WORKDIR /app
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN python -m pip install -r requirements.txt
COPY fetch_model.py .
RUN python fetch_model.py
COPY app.py .
COPY src/ src/
COPY frontend/ frontend/
COPY third-party/ third-party/
RUN useradd --create-home monitor && mkdir -p /data && chown monitor:monitor /data
USER monitor
CMD ["sh", "-c", "exec waitress-serve --listen=0.0.0.0:${PORT:-8080} --threads=8 --max-request-body-size=115343360 --call app:create_app"]
