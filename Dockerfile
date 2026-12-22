FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    GRPC_DEFAULT_SSL_ROOTS_FILE_PATH=/etc/ssl/certs/ca-certificates.crt \
    PIP_CERT=/etc/ssl/certs/ca-certificates.crt

COPY certs/russian_trusted_root_ca.pem /usr/local/share/ca-certificates/russian_trusted_root_ca.crt

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && update-ca-certificates \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY pyproject.toml README.md LICENSE requirements-tinvest.txt ./
COPY src ./src

RUN pip install --upgrade pip \
    && pip install --no-deps -r requirements-tinvest.txt \
    && pip install "t-tech-investments==1.55.1" "tzdata>=2024.1" \
    && pip install --no-deps .

RUN useradd -m -u 10001 bot && mkdir -p /app/state && chown -R bot:bot /app
USER bot

ENTRYPOINT ["python", "-m", "t_invest_bot.cli"]
