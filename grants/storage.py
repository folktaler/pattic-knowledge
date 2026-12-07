from django.contrib.staticfiles.storage import ManifestStaticFilesStorage


class StaticStorage(ManifestStaticFilesStorage):
    """Content-hashed static file names, so caches (browsers, Cloudflare) never serve a stale asset."""
    # Also rewrite ES module imports (site.js imports vendor/autocomp.js).
    support_js_module_import_aggregation = True
