# ===== Dockerfile =====
FROM python:3.11-slim

# Nastavení pracovního adresáře
WORKDIR /app

# Instalace systémových závislostí pro MediaInfo
RUN apt-get update && apt-get install -y \
    mediainfo \
    ffmpeg \
    && rm -rf /var/lib/apt/lists/*

# Kopírování souborů
COPY requirements.txt .

# Instalace Python balíčků
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Expozice portů: HTTP a HTTPS (HTTPS se zapne nastavením SSL_CERTFILE a SSL_KEYFILE)
EXPOSE 8000 8443

# Spuštění serveru
CMD ["python", "server.py"]
