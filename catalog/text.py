"""Fetched content to plain text for the LLM."""
import re
from html.parser import HTMLParser

SKIP = {'script', 'style', 'noscript', 'template', 'svg', 'head', 'nav', 'header', 'footer', 'form', 'select'}
BLOCK = {'p', 'div', 'section', 'article', 'br', 'li', 'tr', 'td', 'th', 'table', 'ul', 'ol', 'dl', 'dt', 'dd',
         'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'blockquote', 'pre', 'hr', 'fieldset', 'legend'}


class _Text(HTMLParser):
    """Text of the page minus scripts, navigation, headers and footers. Block elements become line breaks."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip, self.out = 0, []

    def handle_starttag(self, tag, attrs):
        if tag in SKIP:
            self.skip += 1
        elif not self.skip and tag in BLOCK:
            self.out.append('\n- ' if tag == 'li' else '\n')

    def handle_startendtag(self, tag, attrs):
        if not self.skip and tag in BLOCK:
            self.out.append('\n')

    def handle_endtag(self, tag):
        if tag in SKIP:
            self.skip = max(0, self.skip - 1)
        elif not self.skip and tag in BLOCK:
            self.out.append('\n')

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def html_to_text(html):
    parser = _Text()
    parser.feed(html)
    lines = (' '.join(line.replace('​', '').split()) for line in ''.join(parser.out).splitlines())
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(line for line in lines if line not in ('', '-'))).strip()


def to_text(body, content_type):
    text = body.decode('utf-8', errors='replace')
    return html_to_text(text) if 'html' in content_type else text


def normalize(text):
    """For matching quotes against the source: case and whitespace insensitive."""
    return ' '.join(text.split()).lower()
