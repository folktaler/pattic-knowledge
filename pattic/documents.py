"""aikyam hq's registration details and documents, copied from its own page so that nobody types them twice."""
import json
from functools import cache
from pathlib import Path

from bs4 import BeautifulSoup

SOURCE = 'https://aikyamhq.com/'
# Of the documents there, the ones that this site shows (the owner's choice), in this order. The page there has them all.
SHOWN = ('Tax status', 'Company registration', 'CSR')
FILE = Path(__file__).with_suffix('.json')  # Written by update_documents, and part of the code: the page never waits for another site.


@cache
def load():
    return json.loads(FILE.read_text())


def read(html):
    """What this site shows of the page's Proudly Not For Profit section. Raises ValueError unless every part of the section is there."""
    def words(tag):
        return ' '.join(tag.get_text(' ').split()) if tag else ''

    def linked(tag, *parts):
        return [*(words(tag.select_one(part)) for part in parts), tag.get('href', '')]

    section = BeautifulSoup(html, 'html.parser').find(id='not-for-profit')
    if section is None:
        raise ValueError('the section #not-for-profit is gone')
    found = {
        'heading': words(section.h2), 'intro': words(section.select_one('.sec-intro')), 'statement': words(section.select_one('.nfp__stmt')),
        'facts': [[words(term), words(term.find_next_sibling('dd'))] for term in section.select('.facts dt')],
        'reports': [linked(row, '.record__yr', '.record__t') for row in section.select('a.record__row')],
        'documents_heading': words(section.select_one('.desk__stmt')),
        'documents': [[words(group.select_one('.desk__grp__h')), [linked(row, '.t') for row in group.select('a.desk__row')]]
                      for group in section.select('.desk__grp')]}

    def full(part):
        return bool(part) and all(map(full, part)) if isinstance(part, list) else bool(part)

    if missing := [name for name, part in found.items() if not full(part)]:
        raise ValueError(f'nothing or an empty entry was found for: {", ".join(missing)}')
    rows = [*found['reports'], *(row for _, group in found['documents'] for row in group)]
    if len(rows) != len(section.select('a[href]')):
        raise ValueError('the section has links that are not in its lists')
    if bad := [row[-1] for row in rows if not row[-1].startswith('https://')]:
        raise ValueError(f'not an https address: {", ".join(bad)}')
    del found['reports']
    groups = dict(found['documents'])
    if len(groups) < len(found['documents']):
        raise ValueError('two lists have the same heading')
    if gone := [name for name in SHOWN if name not in groups]:
        raise ValueError(f'no documents were found under: {", ".join(gone)}')
    return {**found, 'documents': [[name, groups[name]] for name in SHOWN]}
