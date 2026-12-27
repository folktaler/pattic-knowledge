import re
from datetime import datetime
from functools import cached_property

from pattic.choices import Kind

from . import fulltext
from .base import ApiAdapter, Item

# {{@12}} or {{@12#section}}, as BookStack matches it.
INCLUDE = re.compile(r'\{\{@\s?([0-9]+).*?\}\}')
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

    def is_public(self, *levels):
        """The token sees hidden content too. The nearest level with its own rule decides, as in BookStack."""
        for kind, pk in levels:
            rules = self.get(f'/api/content-permissions/{kind}/{pk}')
            for rule in rules['role_permissions']:
                if rule['role_id'] == self.public_role['id']:
                    return bool(rule['view'])
            if not rules['fallback_permissions']['inheriting']:
                return bool(rules['fallback_permissions']['view'])
        return f'{levels[0][0]}-view-all' in self.public_role['permissions']

    def is_public_page(self, page):
        chapter = [('chapter', page['chapter_id'])] if page.get('chapter_id') else []  # Absent from a loose page in a book's contents.
        return self.is_public(('page', page['id']), *chapter, ('book', page['book_id']))

    def is_public_item(self, source_id):
        kind, pk = source_id.split('-')
        item = self.get(f'/api/{kind}s/{pk}')
        if kind == 'page':
            return not item['draft'] and not item['template'] and self.is_public_page(item)
        # A book is a course for as long as visitors can read a page in it.
        pages = [page for row in item['contents'] for page in (row['pages'] if row['type'] == 'chapter' else [row])]
        return self.is_public(('book', item['id'])) and any(
            not page['draft'] and not page['template'] and self.is_public_page(page) for page in pages)

    def includes_hidden(self, raw, public, seen):
        """Whether any page included here, directly or through another include, is not public."""
        for pk in {int(pk) for pk in INCLUDE.findall(raw)} - seen:
            seen.add(pk)
            if pk not in public or self.includes_hidden(self.get(f'/api/pages/{pk}')['raw_html'], public, seen):
                return True
        return False

    def page_html(self, page, public):
        """BookStack fills in {{@page}} includes with what the token can see, which may be hidden from visitors."""
        content = self.get(f'/api/pages/{page["id"]}')
        html = content['html']
        if self.includes_hidden(content['raw_html'], public, {page['id']}):
            self.left_out['includes on pages that include hidden text'] += 1
            html = INCLUDE.sub('', content['raw_html'])
        return html

    def page_item(self, page, book, kind):
        return Item(source=self.source, source_id=f'page-{page["id"]}', kind=kind, title=page['name'],
                    source_url=page['url'], updated_at=datetime.fromisoformat(page['updated_at']),
                    published_at=datetime.fromisoformat(page['created_at']), category=book['name'] if book['public'] else '', text=page['text'], html=page['html'])

    def calls(self):
        self.require_public('/')
        self.public_role  # Read first: a missing role must stop the run, not count as a deleted page.
        chapters = {chapter['id']: chapter for chapter in self.listing('chapters')}
        pages, public = {}, set()
        for page in self.listing('pages'):
            if page['draft'] or page['template']:
                self.left_out['draft or template pages'] += 1
                continue
            with self.skip_deleted():
                if self.is_public_page(page):
                    pages.setdefault(page['book_id'], []).append(page)
                    public.add(page['id'])
                else:
                    self.left_out['pages not public'] += 1
        for book in self.listing('books'):
            if not pages.get(book['id']):
                self.left_out['books with no public page'] += 1
                continue
            with self.skip_deleted():
                yield from self.book_items(book, pages[book['id']], chapters, public)

    def book_items(self, book, pages, chapters, public):
        book = {**book, 'public': self.is_public(('book', book['id']))}
        course = []
        # Chapters and loose pages share one order within a book.
        for page in sorted(pages, key=lambda page: (
                (chapters[page['chapter_id']]['priority'], page['chapter_id'], page['priority'])
                if page['chapter_id'] in chapters else (page['priority'], 0, 0))):
            # A public page's permalink does not carry the name of a hidden book.
            url = (f'{self.base_url}/books/{book["slug"]}/page/{page["slug"]}' if book['public'] else
                   f'{self.base_url}/link/{page["id"]}')
            single = CALENDAR.search(page['name']) or FAQ.search(page['name'])
            if not self.wanted(f'page-{page["id"]}' if single else f'book-{book["id"]}'):
                continue
            html = None
            with self.skip_deleted():
                html = self.page_html(page, public)
            if html is None:
                continue
            page = {**page, 'url': url, 'html': html, 'text': self.markdown(html, url)}
            if CALENDAR.search(page['name']):
                yield self.page_item(page, book, Kind.DEADLINE)
            elif FAQ.search(page['name']):
                yield self.page_item(page, book, Kind.QA)
            elif book['public']:
                course.append(page)
            else:
                self.left_out['course pages in a hidden book'] += 1
        if course:
            text = [book['description'] or '', *(f'--- Page: {page["name"]} ({page["url"]}) ---\n{page["text"]}'
                                                for page in course)]
            yield Item(source=self.source, source_id=f'book-{book["id"]}', kind=Kind.COURSE, title=book['name'],
                       source_url=f'{self.base_url}/books/{book["slug"]}',
                       updated_at=max(datetime.fromisoformat(row['updated_at']) for row in [book, *course]),
                       published_at=datetime.fromisoformat(book['created_at']),
                       text='\n\n'.join(part for part in text if part),
                       data={'full_text': '\n'.join(fulltext.page(page['name'], page['url'], page['html']) for page in course)})
