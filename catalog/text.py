"""Source documents to Markdown, retaining actionable links."""
from email.message import Message
from urllib.parse import quote, urljoin, urlsplit

from bs4 import BeautifulSoup
from markdownify import markdownify

SKIP = ('script', 'style', 'noscript', 'template', 'svg', 'head', 'nav', 'header', 'footer', 'form', 'select')


def html_to_text(html, url=''):
    soup = BeautifulSoup(html, 'html.parser')
    for node in soup.find_all(SKIP):
        node.decompose()
    for node in soup.find_all('a', href=True):
        href = node['href']
        target = urljoin(url, href)
        if href and not href.startswith('#') and urlsplit(target).scheme in ('http', 'https', 'mailto'):
            node['href'] = quote(target, safe="/:?#[]@!$&'()*+,;=%")
        else:
            del node['href']
    return markdownify(str(soup), heading_style='ATX', bullets='-', strip=['img', 'strong', 'b', 'em', 'i']).strip()


def to_text(body, content_type, url=''):
    headers = Message()
    headers['content-type'] = content_type
    media_type = headers.get_content_type()
    if body.startswith(b'%PDF-') or media_type == 'application/pdf':
        raise ValueError('PDF requires a text/OCR parser; implement Adapter.to_text() for this source.')
    if not (media_type.startswith('text/') or media_type in
            ('application/xhtml+xml', 'application/json', 'application/javascript', 'application/xml')):
        raise ValueError(f'Unsupported document type: {media_type}')
    text = body.decode(headers.get_content_charset() or 'utf-8', errors='replace')
    return html_to_text(text, url) if 'html' in media_type else text


def normalize(text):
    """For matching quotes against the source: case and whitespace insensitive."""
    return ' '.join(text.split()).lower()
