"""Public WordPress feeds used by the new central-ministry websites."""
import json
import re
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from .listing import ListingAdapter, NOISE, absolute


class MinistryAdapter(ListingAdapter):
    feed = '/cms/wp-json/wp/v2/whats_new'
    include = r'call.{0,40}proposals?|invites?.{0,40}proposals?|applications?.{0,40}fellowship|innovation grant'
    exclude = r'project management unit|consultant|empanel|procurement|recruit|expression of interest'
    content = 'main, article, .region-content, .entry-content, #fellowship, .about-fellow'

    def calls(self):
        for page in range(1, 11):
            endpoint = absolute(self.base_url, f'{self.feed}?per_page=100&page={page}&acf_format=standard')
            body, headers, _ = self.download(endpoint)
            records = json.loads(body)
            if not isinstance(records, list):
                raise ValueError(f'Unexpected ministry feed: {endpoint}')
            for record in records:
                fields = record['acf']
                name = BeautifulSoup(fields.get('title') or record['title']['rendered'], 'html.parser').get_text(' ', strip=True)
                if NOISE.search(name) or not re.search(self.include, name, re.I) or re.search(self.exclude, name, re.I):
                    continue
                file = fields.get('file') or fields.get('pdf') or {}
                attachments = []
                for media_id in file if isinstance(file, list) else []:
                    media, _, _ = self.download(absolute(self.base_url, f'/cms/wp-json/wp/v2/central_documents/{media_id}?acf_format=standard'))
                    document = json.loads(media)['acf']
                    pdf = document.get('pdf') or document.get('pdf_both') or document.get('pdf_hindi')
                    if not pdf:
                        raise ValueError(f'Ministry document {media_id} has no attachment')
                    attachments.append(pdf['url'])
                if fields.get('internal_link') and not attachments:
                    query = urlencode({'search': name, 'acf_format': 'standard', 'per_page': 100})
                    body, _, _ = self.download(absolute(self.base_url, '/cms/wp-json/wp/v2/central_documents?' + query))
                    documents = json.loads(body)
                    exact = [d for d in documents if BeautifulSoup(d['title']['rendered'], 'html.parser').get_text(' ', strip=True).casefold() == name.casefold()]
                    if len(exact) == 1:
                        attachments = [exact[0]['acf']['pdf']['url']]
                        attachments += [d['acf']['pdf']['url'] for d in documents if d != exact[0]
                                        and d['title']['rendered'].casefold().startswith(name.casefold())
                                        and d.get('acf', {}).get('pdf')]
                target = fields.get('external_link') or (attachments[0] if attachments else None) or fields.get('internal_link') or (file.get('url') if isinstance(file, dict) else file)
                if not target:
                    raise ValueError(f'Call has no document link: {name}')
                url = absolute(self.base_url, target)
                call = self.make_call(name, url, self.base_url, attachments)
                call.slug = f"{self.organization['slug']}-{record['id']}"
                yield call
            if page >= int(headers.get('X-WP-TotalPages', '1')):
                break
        else:
            raise ValueError('Ministry pagination exceeded 10 pages; increase the bound explicitly')
