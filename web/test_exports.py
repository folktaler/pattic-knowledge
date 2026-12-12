import csv
import io
import json
import os
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import ZipFile

from django.core.management import call_command
from django.test import TestCase
from django.utils import timezone
from django.utils.http import http_date

from catalog.models import Category, Organization, Scheme
from .exports import export_path, generate_export


class ExportTests(TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = self.settings(MEDIA_ROOT=Path(directory.name), WAGTAILADMIN_BASE_URL='https://indiagrants.org')
        settings.enable()
        self.addCleanup(settings.disable)
        self.org = Organization.objects.create(name='Council, विज्ञान', slug='council')
        hidden = Organization.objects.create(name='Hidden', slug='hidden', live=False)
        Organization.objects.create(name='No active grants', slug='empty')
        self.grant = Scheme.objects.create(
            name='Research grant', slug='research', organization=self.org,
            description='First line, with comma\nSecond "quoted" line', career_stages=['phd'],
            amount_max='1234.50', currency='INR')
        self.grant.categories.add(Category.objects.create(name='Physics', slug='physics'))
        self.grant.save()
        now = timezone.now()
        Scheme.objects.create(name='Upcoming', slug='upcoming', organization=self.org,
                              starts_at=now + timedelta(days=1))
        Scheme.objects.create(name='Closed', slug='closed', organization=self.org,
                              ends_at=now - timedelta(days=1))
        Scheme.objects.create(name='Draft', slug='draft', organization=self.org, live=False)
        Scheme.objects.create(name='Hidden institution', slug='hidden-org', organization=hidden)

    def test_csv_contents_and_public_active_scope(self):
        call_command('export_data', stdout=io.StringIO())
        with ZipFile(export_path()) as archive:
            self.assertEqual(archive.namelist(), ['institutions.csv', 'grants.csv'])
            institutions = list(csv.DictReader(io.StringIO(archive.read('institutions.csv').decode('utf-8'))))
            grants = list(csv.DictReader(io.StringIO(archive.read('grants.csv').decode('utf-8'))))
        self.assertEqual({row['slug'] for row in institutions}, {'council', 'empty'})
        self.assertEqual({row['slug'] for row in grants}, {'research', 'upcoming'})
        grant = next(row for row in grants if row['slug'] == 'research')
        org = next(row for row in institutions if row['id'] == grant['institution_id'])
        self.assertEqual(grant['institution_name'], org['name'])
        self.assertEqual(grant['institution_slug'], org['slug'])
        self.assertEqual(grant['description'], self.grant.description)
        self.assertEqual(grant['amount_max'], '1234.50')
        self.assertEqual(json.loads(grant['fields']), ['physics'])
        self.assertEqual(json.loads(grant['career_stages']), ['phd'])
        self.assertEqual(grant['url'], 'https://indiagrants.org' + self.grant.get_absolute_url())
        self.assertNotIn('protected_fields', grant)

    def test_refresh_and_failure_preserve_previous_snapshot(self):
        self.assertTrue(generate_export(max_age=86400))
        path = export_path()
        old_content = path.read_bytes()
        modified = path.stat().st_mtime
        self.assertFalse(generate_export(max_age=86400))
        self.assertEqual(path.stat().st_mtime, modified)
        os.utime(path, (modified - 86401, modified - 86401))
        with patch('web.exports.write_csv', side_effect=RuntimeError('export failed')):
            with self.assertRaises(RuntimeError):
                generate_export(max_age=86400)
        self.assertEqual(path.read_bytes(), old_content)
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertTrue(generate_export(max_age=86400))
        self.assertGreater(path.stat().st_mtime, modified - 86401)

    def test_download_headers_and_conditional_requests(self):
        missing = self.client.get('/data.zip')
        self.assertEqual(missing.status_code, 503)
        self.assertEqual(missing['Cache-Control'], 'no-store')
        generate_export()
        modified = http_date(export_path().stat().st_mtime)
        response = self.client.get('/data.zip')
        self.assertEqual(response['Content-Type'], 'application/zip')
        self.assertEqual(response['Content-Disposition'], 'attachment; filename="indiagrants.zip"')
        self.assertEqual(response['Cache-Control'], 'public, max-age=300, s-maxage=3600')
        self.assertEqual(response['Last-Modified'], modified)
        self.assertEqual(b''.join(response.streaming_content), export_path().read_bytes())
        head = self.client.head('/data.zip')
        self.assertEqual(head.content, b'')
        self.assertEqual(int(head['Content-Length']), export_path().stat().st_size)
        for value, status in [(modified, 304), ('invalid', 200), (http_date(0), 200)]:
            response = self.client.get('/data.zip', HTTP_IF_MODIFIED_SINCE=value)
            self.assertEqual(response.status_code, status)
            self.assertEqual(response['Last-Modified'], modified)
            if response.streaming:
                b''.join(response.streaming_content)
        self.assertEqual(self.client.post('/data.zip').status_code, 405)
