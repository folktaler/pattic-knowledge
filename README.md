# india-science-grants

Wagtail + Granian CMS for a discovery platform of science research funding available to researchers in India.

## Development

```sh
cp .env.example .env   # set DJANGO_SECRET_KEY and POSTGRES_PASSWORD
docker compose up --build
docker compose exec web python manage.py createsuperuser
```

Admin: http://localhost:8000/admin/

## Production

Build the `production` stage of `docker/Dockerfile`. Run `docker/init.sh` once per release (waits for the
database, migrates, runs `setup_catalog`), then the image's default command (`docker/serve.sh`).
