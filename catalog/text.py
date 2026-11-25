"""Source documents to Markdown, retaining actionable links."""
from email.message import Message
from pathlib import Path
import re
import subprocess
import tempfile
from urllib.parse import quote, urljoin, urlsplit

from bs4 import BeautifulSoup
from markdownify import markdownify

VERSION = 'text-3'

SKIP = ('script', 'style', 'noscript', 'template', 'svg', 'title', 'meta', 'link', 'nav', 'header', 'footer', 'input', 'button', 'select')


def clean_text(text, layout=False):
    """Compact prose without flattening Markdown indentation, code or PDF columns."""
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    text = text.translate(str.maketrans('', '', '\ufeff\u200b\u00ad'))
    lines, fence, blanks = [], None, 0
    for line in text.split('\n'):
        marker = re.match(r'^\s*(`{3,}|~{3,})', line)
        protected = not layout and (fence is not None or marker is not None or
                                    (bool(line.strip()) and line.startswith(('    ', '\t'))))
        if marker:
            token = marker[1]
            if fence is None:
                fence = token
            elif token[0] == fence[0] and len(token) >= len(fence) and not line.strip()[len(token):].strip():
                fence = None
        if protected:
            lines.append(line)
            blanks = 0
            continue
        line = line.rstrip()
        if not layout:
            indent = re.match(r'^[ \t]*', line)[0]
            line = indent + re.sub(r'[ \t\u00a0\u202f]{2,}', ' ', line[len(indent):])
        blanks = blanks + 1 if not line else 0
        if blanks <= 1:
            lines.append(line)
    return '\n'.join(lines).strip('\n')


def document_context(documents):
    """Send identical text once, retaining every source URL for links and provenance."""
    groups = {}
    for doc in documents:
        urls = groups.setdefault(doc.text, [])
        if doc.url not in urls:
            urls.append(doc.url)
    return '\n\n'.join('\n'.join(f'--- Document: {url} ---' for url in urls) + '\n' + text
                       for text, urls in groups.items())


def html_to_text(html, url='', content=''):
    soup = BeautifulSoup(html, 'html.parser')
    for node in soup.find_all(SKIP):
        node.decompose()
    if content:
        roots = soup.select(content)
        # Keep outermost matches only: main > article must not duplicate the article.
        selected = {id(node) for node in roots}
        roots = [node for node in roots if not any(id(parent) in selected for parent in node.parents)]
        if roots:
            soup = BeautifulSoup('\n'.join(str(node) for node in roots), 'html.parser')
    for node in soup.find_all('a', href=True):
        href = node['href']
        target = urljoin(url, href)
        if href and not href.startswith('#') and urlsplit(target).scheme in ('http', 'https', 'mailto'):
            node['href'] = quote(target, safe="/:?#[]@!$&'()*+,;=%")
        else:
            del node['href']
    return clean_text(markdownify(str(soup), heading_style='ATX', bullets='-', strip=['img', 'strong', 'b', 'em', 'i']).strip())


def to_text(body, content_type, url='', content=''):
    headers = Message()
    headers['content-type'] = content_type
    media_type = headers.get_content_type()
    if body.startswith(b'%PDF-') or media_type == 'application/pdf':
        return document_text(body, '.pdf')
    if media_type in ('application/msword', 'application/vnd.openxmlformats-officedocument.wordprocessingml.document') or urlsplit(url).path.lower().endswith(('.doc', '.docx')):
        return document_text(body, '.docx' if body.startswith(b'PK') else '.doc')
    if not (media_type.startswith('text/') or media_type in
            ('application/xhtml+xml', 'application/json', 'application/javascript', 'application/xml')):
        raise ValueError(f'Unsupported document type: {media_type}')
    text = body.decode(headers.get_content_charset() or 'utf-8', errors='replace')
    if 'html' in media_type:
        return html_to_text(text, url, content)
    # JSON/JavaScript/XML can contain significant whitespace in string values.
    return clean_text(text) if media_type == 'text/plain' else text


def document_text(body, suffix):
    """Poppler text extraction, bounded OCR fallback, and isolated Office conversion."""
    def run(args):
        try:
            return subprocess.run(args, check=True, capture_output=True, timeout=120).stdout
        except FileNotFoundError as error:
            raise ValueError(f'Missing document parser: {args[0]}; rebuild the Docker image') from error
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            raise ValueError(f'Document parsing failed: {args[0]}') from error

    with tempfile.TemporaryDirectory(prefix='grant-document-') as directory:
        root = Path(directory)
        source = root / ('source' + suffix)
        source.write_bytes(body)
        if suffix != '.pdf':
            run(['libreoffice', f'-env:UserInstallation={root.as_uri()}/profile', '--headless',
                 '--convert-to', 'pdf', '--outdir', directory, str(source)])
            source = root / 'source.pdf'
            if not source.exists():
                raise ValueError('Office document conversion produced no PDF')
        info = run(['pdfinfo', str(source)]).decode(errors='replace')
        pages = next((int(line.split(':', 1)[1]) for line in info.splitlines() if line.startswith('Pages:')), 0)
        if not 0 < pages <= 100:
            raise ValueError('Document must contain 1–100 pages')
        # Check each page: mixed text/scanned PDFs must not silently lose scanned sections.
        texts = []
        for page in range(1, pages + 1):
            text = run(['pdftotext', '-f', str(page), '-l', str(page), '-layout', str(source), '-']).decode(errors='replace')
            if sum(char.isalnum() for char in text) < 40:
                prefix = root / f'page-{page}'
                run(['pdftoppm', '-f', str(page), '-l', str(page), '-r', '150', '-singlefile', '-png',
                     str(source), str(prefix)])
                text = run(['tesseract', str(prefix) + '.png', 'stdout', '-l', 'eng+hin']).decode(errors='replace')
                prefix.with_suffix('.png').unlink(missing_ok=True)
            if len(re.findall(r'\S {4,}\S', text)) >= 6:
                # PDF columns can split a single amount/name across unrelated cells.
                # Retain both layouts from the same page, with explicit provenance.
                raw = run(['pdftotext', '-f', str(page), '-l', str(page), '-raw', str(source), '-']).decode(errors='replace')
                if raw.split() != text.split():
                    text += '\n\n--- Reading order ---\n' + clean_text(raw).strip()
            texts.append(f'--- Page {page} ---\n{clean_text(text, layout=True).strip()}')
        if not any(sum(char.isalnum() for char in text.split('---', 2)[-1]) >= 40 for text in texts):
            raise ValueError('Document contains no usable text after OCR')
        return '\n\n'.join(texts)
