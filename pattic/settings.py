"""India Grants settings plus the PATTIC app. Use with DJANGO_SETTINGS_MODULE=pattic.settings."""
import os

from grants.settings import *  # noqa: F403

INSTALLED_APPS = ['pattic', *INSTALLED_APPS]  # noqa: F405

# Read-only source APIs (pattic.sources).
DISCOURSE_SITE = os.getenv('DISCOURSE_SITE', '')
DISCOURSE_API_KEY = os.getenv('DISCOURSE_API_KEY', '')
BOOKSTACK_URL = os.getenv('BOOKSTACK_URL', '')
BOOKSTACK_TOKEN_ID = os.getenv('BOOKSTACK_TOKEN_ID', '')
BOOKSTACK_TOKEN_SECRET = os.getenv('BOOKSTACK_TOKEN_SECRET', '')
GHOST_URL = os.getenv('GHOST_URL', '')
GHOST_ADMIN_API_KEY = os.getenv('GHOST_ADMIN_API_KEY', '')
