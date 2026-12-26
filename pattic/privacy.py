"""Keep members who asked anonymously, through the forum's relay account, out of the records."""
import re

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
YEARS = re.compile(r'(?:19|20)\d\d\s?-\s?(?:19|20)\d\d')  # "2024-2025" has 8 digits too, as a date does.


def is_anonymous(item):
    return bool(item.posts) and item.posts[min(item.posts)].username == RELAY


class Identity:
    """What would identify the asker: details the LLM step found, and numbers and addresses the asker wrote."""
    def __init__(self, item, found):
        parts = POST.split(item.text)
        asked = '\n'.join([item.title, *(text for number, text in zip(parts[1::2], parts[2::2])
                                         if int(number) in item.posts and item.posts[int(number)].username == RELAY)])
        source = f' {canonical(f"{item.title} {item.text}")} '
        details = {entry['detail'].strip(): entry['type'] for entry in found
                   if canonical(entry['detail']) not in ('', canonical(RELAY)) and f' {canonical(entry["detail"])} ' in source}
        details.update((detail, 'number_or_contact') for detail in CONTACT.findall(asked)
                       if detail not in details and not YEARS.fullmatch(detail) and not dates(detail))
        self.details = dict(sorted(details.items(), key=lambda detail: -len(detail[0])))

    def types(self):
        return sorted(set(self.details.values()))

    def named_in(self, text):
        # Without spaces and signs, so that a phone number written another way is still found.
        words, joined = f' {canonical(text)} ', re.sub(r'[\W_]', '', text).casefold()
        return any(f' {canonical(detail)} ' in words or
                   any(char.isdigit() for char in detail) and re.sub(r'[\W_]', '', detail).casefold() in joined
                   for detail in self.details)

    def redact(self, text):
        for detail in self.details:
            text = re.sub(re.escape(detail), '[removed]', text, flags=re.I)
        return '[removed]' if self.named_in(text) else text
