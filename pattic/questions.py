"""Cut an FAQ page at its headings, keeping the anchors that link to them."""
import re
from dataclasses import dataclass
from urllib.parse import quote

from bs4 import BeautifulSoup

HEADINGS = ('h1', 'h2', 'h3', 'h4', 'h5', 'h6')
# In a quotation, a list or a table the line starts with that element's own sign.
MARK = re.compile(r'(?:^[ \t>|*+-]*(?:\d+\.[ \t]+)?)?\[\[heading (\d+)\]\]', re.M)
QUESTION = re.compile(r'^Q(?:uestion)?\.?\s*\d', re.I)
NUMBER = re.compile(r'^(?:Q(?:uestion)?\.?\s*\d+(?:\.\d+)*\s*[.):]?|\d+(?:\.\d+)*[.):])\s+(?=\S)', re.I)


@dataclass
class Heading:
    level: int
    anchor: str
    title: str
    text: str = ''  # From this heading to the next one.


def without_number(title):
    """"Q12. Who must register?" without its number."""
    return NUMBER.sub('', title)


def cut(html, url, markdown):
    """(the page as text with each heading marked by its number, {number: Heading}). Headings need an anchor."""
    soup = BeautifulSoup(html, 'html.parser')
    headings = {}
    for tag in soup.find_all(HEADINGS):
        title = ' '.join(tag.get_text(' ').split())
        if not title or not tag.get('id'):
            continue
        number = len(headings) + 1
        headings[number] = Heading(int(tag.name[1]), tag['id'], title)
        mark = soup.new_tag('p')
        mark.string = f'[[heading {number}]]'
        tag.insert_before(mark)
    text = markdown(str(soup), url)
    parts = MARK.split(text)
    for number, part in zip(parts[1::2], parts[2::2]):
        headings[int(number)].text = part.strip()
    return text, headings


def section(headings, number, questions):
    """The question with its answer: up to the next question, or the next heading of its own level or above."""
    parts = [headings[number].text]
    for following in range(number + 1, len(headings) + 1):
        if following in questions or headings[following].level <= headings[number].level:
            break
        parts.append(headings[following].text)
    return '\n\n'.join(parts)


def link(url, anchor):
    # BookStack's anchors can hold a literal "%3A", so the percent sign itself has to be escaped.
    return f'{url}#{quote(anchor)}'
