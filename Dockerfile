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

# Expozice portu
EXPOSE 8000

# Spuštění serveru
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
