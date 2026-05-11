FROM python:3.11-slim

WORKDIR /app

# PyMuPDF ships bundled MuPDF on PyPI — only need poppler-utils for fallback
RUN apt-get update && apt-get install -y --no-install-recommends \
    poppler-utils \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Tell Python where to find the 'server' package regardless of how it's invoked
ENV PYTHONPATH=/app

EXPOSE 8765 8766

CMD ["bash", "start.sh"]
