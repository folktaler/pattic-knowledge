import base64
import hashlib
import hmac
import json
import time
from datetime import datetime

from pattic.choices import Kind

from .base import ApiAdapter, Item

CALENDAR = 'compliance-calendar'
ABOUT_PATTIC = {'hash-faq', 'forum-library'}  # Tags "#faq" and "500+ Answers": posts that explain PATTIC itself.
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
    """Published public posts with their tags. The key can do anything; only this list is read."""
    source = 'newsletter'
    site_setting = 'GHOST_URL'

    def credentials(self):
        return {'Authorization': f'Ghost {token(self.secret("GHOST_ADMIN_API_KEY"))}', 'Accept-Version': 'v5.0'}

    def listing(self):
        page = 1
        while page:
            data = self.get(f'/ghost/api/admin/posts/?filter=status:published&formats=html&fields={FIELDS}'
                            f'&include=tags&limit=100&page={page}')
            yield from data['posts']
            page = data['meta']['pagination']['next']

    def calls(self):
        for post in self.listing():
            source_id = f'post-{post["id"]}'
            tags = [tag['slug'] for tag in post.get('tags', [])]
            if post['status'] != 'published' or post['visibility'] != 'public':
                self.left_out['not public'] += 1
            elif ABOUT_PATTIC & set(tags):
                self.left_out['about PATTIC itself'] += 1
            elif self.wanted(source_id):
                calendar = CALENDAR in tags
                yield Item(source=self.source, source_id=source_id, kind=Kind.DEADLINE if calendar else '',
                           options=() if calendar else (Kind.ANNOUNCEMENT, Kind.COURSE), title=post['title'],
                           source_url=post['url'], updated_at=datetime.fromisoformat(post['updated_at']),
                           published_at=datetime.fromisoformat(post['published_at']), tags=tags,
                           text=self.markdown(post['html'], post['url']))
