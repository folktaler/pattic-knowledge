import base64
import hashlib
import hmac
import json
import time
from datetime import datetime

from pattic.choices import Kind

from .base import ApiAdapter, Item

NEWSLETTERS_TAG = 'newsletters'
CALENDAR = 'compliance-calendar'  # Both a tag on posts and the slug of a page.
# Named fields keep authors' account details out of the responses.
FIELDS = 'id,title,slug,html,url,status,visibility,created_at,updated_at,published_at'


def token(key):
    """Short-lived HS256 JWT for the Ghost Admin API."""
    key_id, secret = key.split(':')
    encode = lambda data: base64.urlsafe_b64encode(data).rstrip(b'=')
    now = int(time.time())
    message = b'.'.join(encode(json.dumps(part).encode()) for part in (
        {'alg': 'HS256', 'typ': 'JWT', 'kid': key_id}, {'iat': now, 'exp': now + 300, 'aud': '/admin/'}))
    return (message + b'.' + encode(hmac.new(bytes.fromhex(secret), message, hashlib.sha256).digest())).decode()


class Ghost(ApiAdapter):
    """Published public posts and pages with their tags. The key can do anything; only these two lists are read."""
    source = 'newsletter'
    site_setting = 'GHOST_URL'

    def credentials(self):
        return {'Authorization': f'Ghost {token(self.secret("GHOST_ADMIN_API_KEY"))}', 'Accept-Version': 'v5.0'}

    def listing(self, name):
        page = 1
        while page:
            data = self.get(f'/ghost/api/admin/{name}/?filter=status:published&formats=html&fields={FIELDS}'
                            f'&include=tags&limit=100&page={page}')
            yield from data[name]
            page = data['meta']['pagination']['next']

    def calls(self):
        for name, prefix in [('posts', 'post'), ('pages', 'page')]:
            for entry in self.listing(name):
                if entry['status'] != 'published' or entry['visibility'] != 'public':
                    self.left_out['not public'] += 1
                    continue
                tags = [tag['slug'] for tag in entry.get('tags', [])]
                if CALENDAR in tags or (prefix == 'page' and entry['slug'] == CALENDAR):
                    kind = Kind.DEADLINE
                elif NEWSLETTERS_TAG in tags:
                    kind = Kind.ANNOUNCEMENT
                else:
                    kind = ''
                yield Item(source=self.source, source_id=f'{prefix}-{entry["id"]}', kind=kind, title=entry['title'],
                           source_url=entry['url'], updated_at=datetime.fromisoformat(entry['updated_at']),
                           published_at=datetime.fromisoformat(entry['published_at']), tags=tags,
                           text=self.markdown(entry['html'], entry['url']))
