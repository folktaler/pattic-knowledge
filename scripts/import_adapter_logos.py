"""Attach the assets in logos/sources.json; run with manage.py shell on each environment.

Creates missing organizations, preserves existing logos/icons, and never enables
adapters or publishes schemes. Safe to repeat after deployment.
"""
import json
from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.db import transaction
from wagtail.images import get_image_model
from willow.image import Image as WillowImage

from catalog.adapters import ADAPTERS
from catalog.models import Organization


root = Path(settings.BASE_DIR) / 'logos'
assets = {}
for slug in json.loads((root / 'sources.json').read_text()):
    if slug not in ADAPTERS:
        raise ValueError(f'Unknown adapter: {slug}')
    logos = [p for suffix in ('.svg', '.png') if (p := root / (slug + suffix)).is_file()]
    if len(logos) != 1:
        raise ValueError(f'Expected exactly one logo for {slug}')
    assets[slug] = {'logo': logos[0], 'icon': root / f'{slug}-icon.png'}
    for path in assets[slug].values():
        with path.open('rb') as stream:
            WillowImage.open(stream).get_size()

Image = get_image_model()
for slug, files in assets.items():
    with transaction.atomic():
        organization, _ = Organization.objects.get_or_create(slug=slug, defaults=ADAPTERS[slug].organization)
        organization = Organization.objects.select_for_update().get(pk=organization.pk)
        changed = []
        for field, path in files.items():
            if getattr(organization, field + '_id'):
                continue
            with path.open('rb') as stream:
                image = Image.objects.create(title=f'{organization.name} — {field}', file=File(stream, name=path.name))
            setattr(organization, field, image)
            changed.append(field)
        if changed:
            organization.save(update_fields=changed)
        print(f'{slug}: {", ".join(changed) if changed else "already attached"}')
