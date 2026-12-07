"""Public WordPress feeds used by the new central-ministry websites."""
import json
import re
from urllib.parse import urlencode

from bs4 import BeautifulSoup

from ..text import html_to_text
from .listing import ListingAdapter, NOISE, absolute

SCHEMES = '/cms/wp-json/wp/v2/schemes_and_services'


def strings(value):
    """Scheme text lives in nested ACF fields; media objects and URLs are not content."""
    if isinstance(value, str):
        return [] if value.startswith('http') else [value]
    if isinstance(value, dict):
        return [] if 'mime_type' in value else [s for v in value.values() for s in strings(v)]
    return [s for v in value for s in strings(v)] if isinstance(value, list) else []


class MinistryAdapter(ListingAdapter):
    feed = '/cms/wp-json/wp/v2/whats_new'
    include = r'call.{0,40}proposals?|invites?.{0,40}proposals?|applications?.{0,40}fellowship|innovation grant'
    exclude = r'project management unit|consultant|empanel|procurement|recruit|expression of interest'
    content = 'main, article, .region-content, .entry-content, #fellowship, .about-fellow'
    # Standing schemes from the CMS; their public pages are empty JavaScript shells.
    schemes = ()

    def calls(self):
        yield from super().calls()
        for slug in self.schemes:
            api = absolute(self.base_url, f'{SCHEMES}?slug={slug}&acf_format=standard')
            records = json.loads(self.download(api)[0])
            if len(records) != 1:
                raise ValueError(f'Ministry scheme not found: {api}')
            name = records[0]['acf'].get('long_title') or records[0]['title']['rendered']
            yield self.make_call(BeautifulSoup(name, 'html.parser').get_text(' ', strip=True),
                                 absolute(self.base_url, slug), self.base_url, [api])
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
                initiative = '/offerings/initiative/details/' in '/' + (fields.get('internal_link') or '')
                if initiative and not file:
                    # Initiative pages are JavaScript shells. Their linked documents
                    # live in the detail API, not the ordinary WordPress ACF response.
                    query = urlencode({'search': name, 'per_page': 100})
                    body, _, _ = self.download(absolute(self.base_url, '/cms/wp-json/wp/v2/initiatives?' + query))
                    matches = [item for item in json.loads(body)
                               if BeautifulSoup(item['title']['rendered'], 'html.parser').get_text(' ', strip=True).casefold() == name.casefold()]
                    if len(matches) != 1:
                        raise ValueError(f'Ministry initiative not uniquely found: {name}')
                    body, _, _ = self.download(absolute(self.base_url, f"/cms/wp-json/post-page/post?id={matches[0]['id']}"))
                    file = list(dict.fromkeys(media_id for item in json.loads(body)['posts']['acf_data']['detailed_documents']
                                              if item['choose_from_below'] == 'Document' for media_id in item['file']))
                    if not file:
                        raise ValueError(f'Ministry initiative has no documents: {name}')
                attachments = []
                for media_id in file if isinstance(file, list) else []:
                    media, _, _ = self.download(absolute(self.base_url, f'/cms/wp-json/wp/v2/central_documents/{media_id}?acf_format=standard'))
                    document = json.loads(media)['acf']
                    pdf = document.get('pdf') or document.get('pdf_both') or document.get('pdf_hindi')
                    if not pdf:
                        raise ValueError(f'Ministry document {media_id} has no attachment')
                    if initiative and not attachments:
                        name = document['title']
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

    def documents(self, call):
        if SCHEMES in call.documents[-1]:
            return [self.fetch(call.documents[-1])]
        return super().documents(call)

    def to_text(self, body, content_type, url=''):
        if SCHEMES not in url:
            return super().to_text(body, content_type, url)
        return html_to_text('\n\n'.join(strings(json.loads(body)[0]['acf'])), url)
