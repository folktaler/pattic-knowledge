# The PATTIC site as one image: India Grants plus pattic/. India Grants' own image (docker/Dockerfile) leaves pattic/ out.
# Built by deploy.sh. Chromium, Tesseract and LibreOffice are left out too: only the scraper uses them, and it does not
# run here.
FROM python:3.14.8-slim-bookworm
COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv
LABEL org.opencontainers.image.source=https://github.com/folktaler/pattic-knowledge
ENV UV_PROJECT_ENVIRONMENT=/venv UV_COMPILE_BYTECODE=1 PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PATH="/venv/bin:$PATH" DJANGO_SETTINGS_MODULE=pattic.settings
WORKDIR /deps
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
WORKDIR /app
COPY manage.py ./
COPY grants/ grants/
COPY catalog/ catalog/
COPY web/ web/
COPY pattic/ pattic/
COPY docker/init.sh docker/serve.sh docker/
# Placeholders for this step only; the real values are in .env on the box.
RUN DJANGO_SECRET_KEY=build-only SECRETS_KEY=build-only POSTGRES_PASSWORD=build-only \
    python manage.py collectstatic --noinput \
    && mkdir -p /app/media && chown 1000:1000 /app/media
USER 1000:1000
EXPOSE 8000
CMD ["sh", "docker/serve.sh"]
