"""The full text of library pages as safe HTML: headings, lists, tables and links, without pictures, videos, styles or scripts."""
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from django.utils.html import format_html
from wagtail.whitelist import Whitelister, allow_without_attributes, attribute_rule, check_url

LEFT_OUT = ('script', 'style', 'template', 'noscript', 'iframe', 'object', 'embed', 'video', 'audio', 'svg', 'math', 'img', 'form', 'input',
            'button', 'select', 'textarea')
HEADINGS = ('h1', 'h2', 'h3', 'h4', 'h5', 'h6')
MAY_BE_EMPTY = ('br', 'hr', 'td', 'th')


def digits(text):
    return text if text.isdecimal() else None


CELL = attribute_rule({'colspan': digits, 'rowspan': digits})


class FullText(Whitelister):
    element_rules = {
        **dict.fromkeys(['[document]', 'b', 'blockquote', 'br', 'caption', 'code', 'div', 'em', 'h4', 'h5', 'h6', 'hr', 'i', 'p', 'pre',
                         'strong', 'sub', 'sup', 'table', 'tbody', 'tfoot', 'thead', 'tr', 'u', 'ul'], allow_without_attributes),
        'a': attribute_rule({'href': check_url}), 'td': CELL, 'th': CELL, 'li': attribute_rule({'value': digits}),
        'ol': attribute_rule({'start': digits, 'type': lambda kind: kind if kind in ('1', 'a', 'A', 'i', 'I') else None})}


def page(title, url, html):
    """One page under its title, which links to the original. Its own headings start one level below that."""
    soup = BeautifulSoup(html, 'html.parser')
    for tag in soup.find_all(LEFT_OUT):
        tag.decompose()
    levels = sorted({tag.name for tag in soup.find_all(HEADINGS) if tag.get_text(strip=True)})
    for tag in soup.find_all(HEADINGS):
        tag.name = f'h{min(4 + (levels.index(tag.name) if tag.name in levels else 0), 6)}'
    for tag in soup.find_all('a', href=True):
        tag['href'] = urljoin(url, tag['href'])
    # What held only a picture or a video. The innermost first, so that whatever that empties goes too.
    for tag in reversed(soup.find_all(True)):
        if tag.name not in MAY_BE_EMPTY and not tag.get_text(strip=True) and not tag.find(MAY_BE_EMPTY[1:]):
            tag.decompose()
    for tag in soup.find_all('table'):
        tag.wrap(soup.new_tag('div'))
    text = FullText().clean(str(soup)).replace('<div><table>', '<div class="table"><table>')
    return format_html('<h3><a href="{}">{}</a></h3>\n', url, title) + text
