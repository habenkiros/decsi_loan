# Use an official Python runtime as a parent image
FROM python:3.12-bookworm

WORKDIR /app

# Tesseract OCR for scanned document text extraction
# WeasyPrint needs Pango/Cairo for HTML→PDF appraisal packs
# gosu drops to appuser when USE_GUNICORN=1
# apt-get upgrade picks up Debian security fixes released after the base image was built.
RUN apt-get update && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends \
    tesseract-ocr \
    tesseract-ocr-eng \
    tesseract-ocr-amh \
    tesseract-ocr-tir \
    poppler-utils \
    libpango-1.0-0 \
    libpangocairo-1.0-0 \
    libgdk-pixbuf-2.0-0 \
    libffi-dev \
    shared-mime-info \
    fonts-dejavu-core \
    gosu \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 --shell /usr/sbin/nologin appuser

COPY requirements.txt /app/
RUN pip install --upgrade pip \
    && pip install --no-cache-dir --default-timeout=120 --retries=10 -r requirements.txt

COPY . /app/

EXPOSE 8000

COPY scripts/docker_entrypoint.sh /app/scripts/docker_entrypoint.sh
RUN chmod +x /app/scripts/docker_entrypoint.sh \
    && mkdir -p /app/media /app/staticfiles \
    && chown -R appuser:appuser /app

# Production: USE_GUNICORN=1 (migrate + collectstatic + gunicorn as appuser).
# Local: runserver as root so the compose bind-mount can write pyc files.
CMD ["/app/scripts/docker_entrypoint.sh"]
