FROM python:3.12-slim

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    NAUKRI_HEADLESS=true \
    PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

WORKDIR /app

# Install system dependencies for Playwright Chromium + lxml/pypdf builds if needed
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip \
    && pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium

COPY . .

# Ensure writable directories for non-root cloud runners (e.g. Hugging Face Spaces UID 1000)
RUN mkdir -p /app/data/resumes /app/data/cache /app/data/naukri_browser_profile /app/output /app/config \
    && chmod -R 777 /app/data /app/output /app/config /ms-playwright

EXPOSE 7860

CMD ["sh", "-c", "uvicorn src.web_app:app --host 0.0.0.0 --port ${PORT:-7860}"]
