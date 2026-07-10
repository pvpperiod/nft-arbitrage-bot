FROM python:3.11-slim

WORKDIR /app

RUN apt-get update && apt-get install -y --no-install-recommends \
    git \
    gcc \
    build-essential \
    libffi-dev \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

RUN git clone https://github.com/bleach-hub/aportalsmp.git /tmp/aportalsmp \
    && cp -r /tmp/aportalsmp/aportalsmp ./aportalsmp \
    && rm -rf /tmp/aportalsmp

COPY . .

VOLUME ["/app/data"]

CMD ["python", "main.py"]
