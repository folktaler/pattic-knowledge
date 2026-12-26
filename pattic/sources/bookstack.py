import re
from datetime import datetime
from functools import cached_property

from pattic.choices import Kind

from .base import ApiAdapter, Item

FAQ = re.compile(r'\bfaqs?\b', re.I)
CALENDAR = re.compile(r'\bcompliance calendar\b', re.I)


class BookStack(ApiAdapter):
    """Public, published pages: FAQ pages, compliance calendar pages, and books of the remaining pages as courses."""
    source = 'library'
    site_setting = 'BOOKSTACK_URL'

    def credentials(self):
        return {'Authorization': f'Token {self.secret("BOOKSTACK_TOKEN_ID")}:{self.secret("BOOKSTACK_TOKEN_SECRET")}'}

    def listing(self, name):
        rows = []
        while True:
            page = self.get(f'/api/{name}?count=500&offset={len(rows)}&sort=id')
            rows += page['data']
            if not page['data'] or len(rows) >= page['total']:
                return rows

    @cached_property
    def public_role(self):
        """The role BookStack gives to visitors who are not signed in."""
        return next(self.get(f'/api/roles/{role["id"]}') for role in self.listing('roles')
                    if role.get('system_name') == 'public')

    def is_public(self, page):
        """The token sees hidden pages too. The nearest level with its own rule decides, as in BookStack."""
        for kind, pk in [('page', page['id']), ('chapter', page['chapter_id']), ('book', page['book_id'])]:
            if not pk:
                continue
            rules = self.get(f'/api/content-permissions/{kind}/{pk}')
            for rule in rules['role_permissions']:
                if rule['role_id'] == self.public_role['id']:
                    return bool(rule['view'])
            if not rules['fallback_permissions']['inheriting']:
                return bool(rules['fallback_permissions']['view'])
        return 'page-view-all' in self.public_role['permissions']

    def page_item(self, page, book, kind):
        return Item(source=self.source, source_id=f'page-{page["id"]}', kind=kind, title=page['name'],
                    source_url=page['url'], updated_at=datetime.fromisoformat(page['updated_at']),
                    published_at=datetime.fromisoformat(page['created_at']), category=book['name'], text=page['text'])

    def calls(self):
        chapters = {chapter['id']: chapter for chapter in self.listing('chapters')}
        pages = {}
        for page in self.listing('pages'):
            if page['draft'] or page['template']:
                self.left_out['draft or template pages'] += 1
            elif not self.is_public(page):
                self.left_out['pages not public'] += 1
            else:
                pages.setdefault(page['book_id'], []).append(page)
        for book in self.listing('books'):
            course = []
            # Chapters and loose pages share one order within a book.
            for page in sorted(pages.get(book['id'], []), key=lambda page: (
                    (chapters[page['chapter_id']]['priority'], page['chapter_id'], page['priority'])
                    if page['chapter_id'] in chapters else (page['priority'], 0, 0))):
                url = f'{self.base_url}/books/{book["slug"]}/page/{page["slug"]}'
                page |= {'url': url, 'text': self.markdown(self.get(f'/api/pages/{page["id"]}')['html'], url)}
                if CALENDAR.search(page['name']):
                    yield self.page_item(page, book, Kind.DEADLINE)
                elif FAQ.search(page['name']):
                    yield self.page_item(page, book, Kind.QA)
                else:
                    course.append(page)
            if course:
                text = [book['description'] or '', *(f'--- Page: {page["name"]} ({page["url"]}) ---\n{page["text"]}'
                                                    for page in course)]
                yield Item(source=self.source, source_id=f'book-{book["id"]}', kind=Kind.COURSE, title=book['name'],
                           source_url=f'{self.base_url}/books/{book["slug"]}',
                           updated_at=max(datetime.fromisoformat(row['updated_at']) for row in [book, *course]),
                           published_at=datetime.fromisoformat(book['created_at']),
                           text='\n\n'.join(part for part in text if part))
            elif not pages.get(book['id']):
                self.left_out['books with no public page'] += 1
