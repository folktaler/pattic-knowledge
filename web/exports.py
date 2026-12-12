"""Daily public catalogue snapshot and its download endpoint."""
import csv
import io
import json
import os
import tempfile
import time
from datetime import date, datetime
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from django.conf import settings
from django.http import FileResponse, HttpResponse, HttpResponseNotModified
from django.urls import reverse
from django.utils.http import http_date, parse_http_date_safe
from django.views.decorators.http import require_safe

from .api import DETAIL_FIELDS, SUMMARY_FIELDS, public_grants, public_institutions
from .views import status_q


def export_path():
    return settings.MEDIA_ROOT / 'exports' / 'data.zip'


def cell(value):
    if isinstance(value, list):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    return value


def write_csv(archive, name, fields, rows):
    with archive.open(name, 'w') as member:
        with io.TextIOWrapper(member, encoding='utf-8', newline='') as stream:
            writer = csv.DictWriter(stream, fieldnames=fields)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: cell(value) for key, value in row.items()})


def generate_export(max_age=0):
    """Replace the ZIP only after both CSVs have been successfully written."""
    path = export_path()
    if max_age and path.exists() and time.time() - path.stat().st_mtime < max_age:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    base_url = settings.WAGTAILADMIN_BASE_URL.rstrip('/')

    def institutions():
        for org in public_institutions().order_by('pk').iterator(chunk_size=500):
            yield {
                'id': org.pk, 'slug': org.slug, 'name': org.name,
                'type': org.type, 'country': org.country, 'homepage': org.url,
                'url': base_url + reverse('institution', args=[org.slug]),
                'description': org.description,
                'parent_id': org.parent_id if org.parent and org.parent.live else None,
            }

    def grants():
        for grant in public_grants().filter(status_q('active')).order_by('pk').iterator(chunk_size=500):
            yield {
                'id': grant.pk, 'slug': grant.slug, 'name': grant.name,
                'url': base_url + grant.get_absolute_url(),
                'institution_id': grant.organization_id,
                'institution_slug': grant.organization.slug,
                'institution_name': grant.organization.name,
                'status': grant.availability,
                'fields': [cat.slug for cat in grant.categories.all()],
                **{key: getattr(grant, key) for key in (*SUMMARY_FIELDS, *DETAIL_FIELDS)},
            }

    with tempfile.NamedTemporaryFile(dir=path.parent, suffix='.zip', delete=False) as temp:
        temporary = Path(temp.name)
    try:
        with ZipFile(temporary, 'w', compression=ZIP_DEFLATED) as archive:
            write_csv(archive, 'institutions.csv',
                      ('id', 'slug', 'name', 'type', 'country', 'homepage', 'url', 'description', 'parent_id'),
                      institutions())
            write_csv(archive, 'grants.csv',
                      ('id', 'slug', 'name', 'url', 'institution_id', 'institution_slug', 'institution_name',
                       'status', 'fields', *SUMMARY_FIELDS, *DETAIL_FIELDS), grants())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


@require_safe
def download(request):
    try:
        stream = export_path().open('rb')
    except FileNotFoundError:
        return HttpResponse('Data export is not available yet.', status=503,
                            headers={'Cache-Control': 'no-store', 'Retry-After': '300'})
    # Read metadata from the open file so an atomic replacement cannot mismatch it.
    stat = os.fstat(stream.fileno())
    modified_since = parse_http_date_safe(request.headers.get('If-Modified-Since', ''))
    if modified_since is not None and int(stat.st_mtime) <= modified_since:
        stream.close()
        response = HttpResponseNotModified()
    elif request.method == 'HEAD':
        stream.close()
        response = HttpResponse(content_type='application/zip')
        response['Content-Length'] = stat.st_size
        response['Content-Disposition'] = 'attachment; filename="indiagrants.zip"'
    else:
        response = FileResponse(stream, as_attachment=True, filename='indiagrants.zip',
                                content_type='application/zip')
    response['Last-Modified'] = http_date(stat.st_mtime)
    response['Cache-Control'] = 'public, max-age=300, s-maxage=3600'
    return response
