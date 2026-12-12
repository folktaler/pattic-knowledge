# Compose uses this stage with the source mounted from the checkout.
FROM python:3.14.8-slim-bookworm AS dev
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv
ENV UV_PROJECT_ENVIRONMENT=/venv UV_COMPILE_BYTECODE=1 \
    PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/venv/bin:$PATH"
RUN apt-get update && apt-get install -y --no-install-recommends \
    chromium libatomic1 poppler-utils tesseract-ocr tesseract-ocr-eng tesseract-ocr-hin libreoffice-writer \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /deps
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
WORKDIR /app
EXPOSE 8000

# CI builds the final stage: source and assets travel with the image.
FROM dev AS production
COPY manage.py ./
COPY grants/ grants/
COPY catalog/ catalog/
COPY web/ web/
COPY docker/init.sh docker/serve.sh docker/cron.sh docker/
# Build-only placeholders; no database or production credentials are needed.
RUN DJANGO_SECRET_KEY=build-only SECRETS_KEY=build-only POSTGRES_PASSWORD=build-only \
    python manage.py collectstatic --noinput \
    && mkdir -p /app/media && chown 1000:1000 /app/media
USER 1000:1000
CMD ["sh", "docker/serve.sh"]
