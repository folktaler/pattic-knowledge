import tempfile
from pathlib import Path
from types import ModuleType

from django.test import SimpleTestCase, override_settings
from django.urls import re_path

from grants.urls import image_serve


class ImageSecurityTests(SimpleTestCase):
    def test_svg_originals_and_renditions_are_sandboxed(self):
        with tempfile.TemporaryDirectory() as directory:
            Path(directory, 'image.svg').write_text(
                '<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
            urls = ModuleType('image_security_urls')
            urls.urlpatterns = [
                re_path(r'^media/(?:original_images|images)/(?P<path>.*)$', image_serve,
                        {'document_root': directory}),
            ]
            with override_settings(ROOT_URLCONF=urls):
                for prefix in ['original_images', 'images']:
                    with self.subTest(prefix=prefix):
                        response = self.client.get(f'/media/{prefix}/image.svg')
                        self.assertEqual(response.status_code, 200)
                        directives = response['Content-Security-Policy'].split('; ')
                        self.assertIn("default-src 'none'", directives)
                        self.assertIn('sandbox', directives)
                        self.assertEqual(response['Content-Type'], 'image/svg+xml')
                        response.close()
