"""Keep members who asked anonymously, through the forum's relay account, out of the records."""
import re

from django.utils.text import slugify

from catalog.evidence import canonical, dates

RELAY = 'curious.rabbit'  # Posts questions from members who asked anonymously.
POST = re.compile(r'^--- Post (\d+) by .* ---$', re.M)  # As pattic.sources.discourse writes them.
CONTACT = re.compile(
    r'[\w.+-]+@[\w-]+(?:\.[\w-]+)+'  # Email.
    r'|\b[A-Z]{5}\d{4}[A-Z]\w*'  # PAN, and the 12A/80G and TAN-like numbers that begin with one.
    r'|\b\d{2}[A-Z]{5}\d{4}[A-Z]\w{3}\b'  # GSTIN.
    r'|\b[A-Z]{4}\d{5}[A-Z]\b'  # TAN.
    r'|\b[A-Z]{2}/\d{4}/\d{5,}\b'  # Darpan ID.
    r'|\b[LU]\d{5}[A-Z]{2}\d{4}[A-Z]{3}\d{6}\b|\bCSR\d{8}\b'  # Company and CSR registration.
    r'|\+?\d(?:[\s-]?\d){7,}', re.I)  # Phone, FCRA registration and account numbers.
HONORIFICS = {'adv', 'ca', 'cs', 'dr', 'mr', 'mrs', 'ms', 'prof', 'shri', 'smt'}
COMPANY_FORMS = {'inc', 'limited', 'llp', 'ltd', 'private', 'pvt'}
YEARS = re.compile(r'(?:19|20)\d\d\s?-\s?(?:19|20)\d\d')  # "2024-2025" has 8 digits too, as a date does.


def name_key(name):
    """Compares names without case, punctuation, a title such as CA or Dr, or a company form such as LLP."""
    words = canonical(name.replace('_', ' ').replace('.', ' ')).split()
    while len(words) > 1 and words[0] in HONORIFICS:
        words.pop(0)
    while len(words) > 1 and words[-1] in COMPANY_FORMS:
        words.pop()
    return ' '.join(words)


def is_anonymous(item):
    return bool(item.posts) and item.posts[min(item.posts)].username == RELAY


class Identity:
    """What would identify the asker: details the LLM step found, and numbers and addresses the asker wrote.

    earlier: the details of an earlier reading. They still count once the topic no longer has them, as a record may.
    cleared: details that someone found not to be the asker's."""
    def __init__(self, item, found, earlier=(), cleared=()):
        parts = POST.split(item.text)
        asked = '\n'.join([item.title, *(text for number, text in zip(parts[1::2], parts[2::2])
                                         if int(number) in item.posts and item.posts[int(number)].username == RELAY)])
        source = f' {canonical(f"{item.title} {item.text}")} '
        details = {entry['detail'].strip(): entry['type'] for entry in found
                   if canonical(entry['detail']) not in ('', canonical(RELAY)) and f' {canonical(entry["detail"])} ' in source}
        details = {**{entry['detail']: entry['type'] for entry in earlier}, **details}
        details.update((detail, 'number_or_contact') for detail in CONTACT.findall(asked)
                       if detail not in details and not YEARS.fullmatch(detail) and not dates(detail))
        # "CA Mina Shah" is also Mina Shah. One word alone, the Rao of "Mr Rao", could be anyone's: see is_asker.
        details.update({key: kind for detail, kind in details.items()
                        if kind in ('person', 'organisation') and ' ' in (key := name_key(detail)) and key != canonical(detail)})
        cleared = set(map(name_key, cleared))
        self.details = dict(sorted(((detail, kind) for detail, kind in details.items() if name_key(detail) not in cleared),
                                   key=lambda detail: -len(detail[0])))

    def types(self):
        return sorted(set(self.details.values()))

    def named_in(self, text):
        # Without spaces and signs, so that a phone number written another way is still found.
        words, joined = f' {canonical(text)} ', re.sub(r'[\W_]', '', text).casefold()
        return any(f' {canonical(detail)} ' in words or
                   any(char.isdigit() for char in detail) and re.sub(r'[\W_]', '', detail).casefold() in joined
                   for detail in self.details)

    def is_asker(self, *names):
        """Whether one of the names of a person or an organisation is the asker's, also as an account: mina_shah, MinaShah."""
        joined = lambda name: name_key(name).replace(' ', '')
        details = {joined(detail) for detail in self.details}
        return any(name and (self.named_in(name) or joined(name) in details) for name in names)

    def in_slug(self, slug):
        return self.named_in(slug.replace('-', ' ')) or any(
            re.search(rf'(?<![a-z0-9]){re.escape(part)}s?(?![a-z0-9])', slug) for part in map(slugify, self.details) if part)

    def in_record(self, record):
        """Whether a knowledge record names the asker, in its text, credits or address."""
        return (any(map(self.named_in, [record.title, record.summary, record.question, record.body, record.seo_title,
                                        record.search_description, *record.sections_cited])) or
                any(self.is_asker(credit.contributor.name, *credit.contributor.aliases) for credit in record.credits.all()) or
                self.in_slug(record.slug))

    def redact(self, text):
        for detail in self.details:
            text = re.sub(re.escape(detail), '[removed]', text, flags=re.I)
        return '[removed]' if self.named_in(text) else text
