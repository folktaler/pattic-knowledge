"""Check extracted facts against the source text, on top of catalog.evidence.

A fact is kept only when the source states it. Each check adds a note for every fact it refuses."""
import re
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

from catalog import evidence
from catalog.evidence import MONTHS, TENS, WORDS, canonical, locate

VERSION = '6'  # Bump when a check or a crediting rule changes: the next run then reads every item anew, from stored answers.

# "One" that counts nothing: "one of them", "the one that applies", "a different one", "if it has one". Not "one month"
# or "one director".
ONE = re.compile(r'\bone\s+(?:of|or|another|where|whose|with|using|for|the|in\s+which)\b|\bno[\s-]one\b|'
                 r'\b(?:different|previous|new|old|existing)\s+one\b|\b(?:has|have|had|need|needs|provides?)\s+one(?=\s*(?:[.,;:!?)]|$))|'
                 r'\b(?:the|this|that|which|each|every|any)\s+one(?=\s*(?:[.,;:!?)]|$)|\s+(?:is|was|that|which|who|for|to|and)\b)', re.I)
COUNT = '|'.join([*TENS, *WORDS])
HUNDRED = re.compile(rf'\b(?:(\d+|{COUNT}|an?)[\s-]+)?hundred(?:\s+(?:and\s+)?((?:{COUNT})(?:[\s-](?:{COUNT}))?|\d{{1,2}}(?![\d.,]))'
                     r'(?!\s+hundred))?\b', re.I)
# catalog.evidence takes any word that begins like a month for one, eg "3 separate returns" or "section 8 may apply".
# These endings still let a misspelt month through.
MONTH = (r'(?:jan(?:[a-z]*ry)?|feb(?:[a-z]*ry)?|mar(?:ch)?|apr(?:[a-z]*il)?|may|june?|july?|aug(?:[a-z]*st)?|sept?|sep[a-z]*ber|'
         r'(?:oct|nov|dec)(?:[a-z]*ber)?)')
NOT_A_MONTH = re.compile(rf'(?<![a-z])(?!{MONTH}(?![a-z]))(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]+', re.I)
WRITTEN_DATE = re.compile(rf'\b\d{{1,2}}(?:st|nd|rd|th)?[\s,.-]*(?:of\s+)?{MONTHS}(?:[\s,.-]*\d{{4}})?|\b{MONTHS}\s*\d{{1,2}}\b(?:,?\s*\d{{4}})?|'
                          rf'\b{MONTHS},?\s+\d{{4}}\b|\b\d{{1,2}}[./-]\d{{1,2}}[./-]\d{{2,4}}\b|\b\d{{4}}-\d{{2}}-\d{{2}}\b', re.I)
CODE = re.compile(r'\b(?:[A-Z]{1,6}-?\d+[A-Z]*|\d+[A-Z]{1,3})\b')  # Forms and sections: GSTR-3B, 10BD, 80G.
CAPITALISED = re.compile(r"\b(?!I(?:['’]\w+)?\b)[A-Z](?:[\w&'’]|-(?![a-z]))*")  # "I" is no name; "SEBI-run" names SEBI.
AMOUNT = re.compile(rf'(?:{COUNT}|hundred|thousand|lakhs?|crores?)', re.I)  # Checked as a figure, however it is capitalised.
SPELLINGS = {'govt': 'government', 'labor': 'labour'}
TABLE = re.compile(r'(?:^[ \t]*\|.*(?:\n|\Z))+', re.M)
LAW_COLUMN = re.compile(r'\b(?:sections?|rules?|act)\b', re.I)
RUPEES = re.compile(r'\b(?:Rs\.?|INR)\s*(?=\d)')  # Another way to write the source's ₹.
RUPEE = re.compile(r'₹|\brs\b|\binr(?![a-z])|\brupees?\b|\brs(?=\d)|\d/-(?!\w)', re.I)
RUPEES_STATED = re.compile(rf"{evidence.CURRENCIES['INR']}|\brs(?=\d)|\d/-(?!\w)", re.I)  # Also "Rs500" and "5,000/-".
LIST_ITEM = re.compile(r'^[ \t]*(?:[-*+]|\d{1,2}[.)])[ \t]+', re.M)
LAW_WORDS = r'(?:sections?|sec|s|ss|u[ /]s|rules?|schedules?|articles?|regulations?|clauses?|chapters?|paras?|paragraphs?|parts?)'

# The number in "Section 80G(5) of the Income Tax Act". Read from the text as written: canonical() would take the
# K of section 271K for a thousand.
NUMBERED = re.compile(r'\d+(?:[A-Z]{1,3})?\b(?:\s?\(\w{1,5}\))*', re.I)
AND = r'(?:\s*(?:,|&|-|–|\band\b|\bor\b|\bto\b))+\s*'

# "May" is a verb before another word, in lower case or after the number of a section or form, unless that word can
# follow a date: "by 8 may for", "8 may or 9 may".
VERB = (r'(?=\s+(?!(?:to|and|or(?!\s+may)|for|is|was|in|by|of|if|with|on|at|as|from|until|till|before|after|when|each|every|it|the|this)\b)'
        r'[A-Za-z])')
MAY = re.compile(rf'(?<![A-Za-z])may{VERB}|(?i:\b(?:{LAW_WORDS}|forms?|types?|category|table)\s+\d+(?:\s?\(\w+\))*\s+)May{VERB}')
# "January 10-14, 2026": catalog.evidence takes only the day beside the month. The second number is a day too, unless what
# follows makes it a time or a count: "January 5 - 12 noon", "January 5 - 10 to 11 am", "January 10 and 20 participants".
TIME = r"\s*(?:[ap]\.?\s?m\b|noon\b|midnight\b|h(?:ou)?rs?\b|o['’]clock\b|(?:IST|GMT|UTC)\b|in\s+the\s+(?:morning|afternoon|evening)\b)|[:.]\d"
COUNTED = (r'\s*[%+]|\s*per\s?cent\b|[ -]?(?:(?:day|week|month|year|hour|minute|min)s?|weekly|participants|people|persons|attendees|members|seats|spots|places|'
           r'slots|sessions|modules|classes|lessons|webinars|workshops|speakers|trainers|teams|students|women|organi[sz]ations|non-?profits|NGOs|'
           r'lakhs?|crores?|states)\b(?!\s*:)')  # "Sessions:" is the next heading.
DAY_RANGE = re.compile(rf'\b{MONTHS}\s*(\d{{1,2}})(?:st|nd|rd|th)?(\s*(?:[-–—&]|to|and)\s*)(\d{{1,2}})(?:st|nd|rd|th)?\b'
                       rf'(?!{TIME}|{COUNTED}|\s*(?:[-–—]|to)\s*\d{{1,2}}(?:{TIME}))', re.I)


def months_only(text):
    """The text with the words that only look like a month blanked out, at the same length."""
    text = NOT_A_MONTH.sub(lambda found: '_' * len(found[0]), text)
    return MAY.sub(lambda found: found[0][:-3] + '___', text)


def dates(text):
    return evidence.dates(months_only(text))


def compact(number):
    return re.sub(r'\s', '', number).casefold()


def law_cells(text):
    """The cells of table columns whose heading names sections, rules or an Act."""
    for table in TABLE.findall(text):
        heads, *rows = ([cell.strip() for cell in row.strip().strip('|').split('|')] for row in table.splitlines())
        for row in rows:
            yield from (cell for head, cell in zip(heads, row) if LAW_COLUMN.search(head))


def plain(word):
    """One form for the singular and plural of a word, and for its British and American spellings."""
    word = re.sub(r'is(?=(?:e|es|ed|ing|ations?|ational)$)', 'iz', word)
    word = re.sub(r'ies$', 'y', word).removesuffix('s')
    return SPELLINGS.get(word, word)


def cites(number, text):
    """Whether the text cites this section, or a part of it. A bare "12" could be anything, so it has to follow
    "section", or a list after it as in "sections 11, 12 and 13", and not be the 12 of section 4(12)."""
    if number.isdigit():
        return (bool(re.search(rf'\b{LAW_WORDS}\W{{0,2}}(?:{NUMBERED.pattern}{AND})*{number}\b', text, re.I)) or
                # A list of sections: "- 355 – Interpretation". A table with a column for them: "347-350".
                bool(re.search(rf'^[ \t]*[-*+][ \t]+{number}(?:\(\w+\))*[ \t]+[-–—][ \t]+[A-Z]', text, re.M)) or
                any(re.search(rf'(?:^|[,;–-]|\band\b)\s*{number}\b', cell) for cell in law_cells(text)))
    return any(found == number or found.startswith(number + '(') for found in map(compact, NUMBERED.findall(text)))


class Checker:
    def __init__(self, source):
        self.source = source
        self.documents = [SimpleNamespace(pk=None, url='', text=source)]
        self.canonical = f' {canonical(source)} '
        self.words = set(self.canonical.split())
        self.plain = set(map(plain, self.words))
        self.dates = dates(source)
        self.figures = figures(source)
        self.evidence, self.notes = {}, []

    def reject(self, name, value, reason):
        self.notes.append(f'evidence rejected {name}={value!r}: {reason}')

    def has(self, quote):
        return locate(quote, self.documents) is not None

    def states(self, phrase):
        return bool(canonical(phrase)) and f' {canonical(phrase)} ' in self.canonical

    def states_date(self, year, month, day):
        return any(m == month and (day is None or d == day) and (year is None or y == year or
                                                                y is None and Decimal(year) in self.figures)
                   for y, m, d in self.dates)

    def states_word(self, word):
        """Whether a name's words are in the source, in the singular or the plural, in either spelling."""
        return {plain(part) for part in canonical(re.sub(r"['’]s?$", '', word)).split()} <= self.plain

    def unsupported(self, text):
        """The dates, codes, figures and names in a text that the source does not have."""
        missing = [str(tuple(found)) for found in dates(text) if not self.states_date(*found)]
        for found in reversed([*WRITTEN_DATE.finditer(months_only(text))]):
            text = f'{text[:found.start()]} {text[found.end():]}'
        # A lakh or a crore is an amount in rupees too. In a source without any of these, rupees are a made-up currency.
        if RUPEES_STATED.search(self.source):
            text = RUPEES.sub('₹', text)
        elif RUPEE.search(text):
            missing.append('rupees')
        missing += [code for code in CODE.findall(text) if not self.states(code)]
        missing += [str(number) for number in figures(ONE.sub(' ', text)) - self.figures]
        for sentence in re.split(r'(?:^|(?<=[.!?:]))\s+|\n+', text):
            # The first word of a sentence has a capital anyway.
            missing += [word for word in CAPITALISED.findall(sentence.partition(' ')[2])
                        if not CODE.fullmatch(word) and not AMOUNT.fullmatch(word) and not self.states_word(word)]
        return list(dict.fromkeys(missing))

    def prose(self, name, text, markdown=False):
        """The text, or nothing when it states a fact that the source does not."""
        text = text.strip()
        # The number of a list item is not a figure, and the word after its sign begins a sentence.
        if missing := self.unsupported(LIST_ITEM.sub('', text).replace('**', '') if markdown else text):
            self.reject(name, text, f'not in the source: {", ".join(missing)}')
            return ''
        return text

    def sections(self, found, filing=''):
        kept, records = [], []
        for entry in found:
            section, quote = entry['section'].strip(), entry['quote'].strip()
            # Only at the start: in "First Schedule of the Code 2020", 2020 is no section.
            number = NUMBERED.match(re.sub(rf'^(?:{LAW_WORDS}\b\W*)+', '', section, flags=re.I))
            named = compact(number[0]) if number else ''
            match = locate(quote, self.documents)
            if named:
                cited, in_quote = cites(named, self.source), match and cites(named, quote)
            else:  # "Schedule VII", "First Schedule".
                cited, in_quote = self.states(section), match
            if not cited:
                reason = 'number not found in the source'
            elif not set(canonical(section).split()) - set(LAW_NAMES) <= self.words:
                reason = 'the Act is not named in the source'
            else:
                reason = ''
            records.append({**entry, 'status': 'rejected' if reason else 'supported' if in_quote else 'inferred',
                            'reason': reason})
            if reason:
                self.reject('section', section, reason)
            elif section not in kept:
                kept.append(section)
        if filing:
            self.evidence.setdefault('sections', {})[filing] = records
        else:
            self.evidence['sections'] = records
        return kept

    def contributors(self, found):
        kept, records = [], []
        for entry in found:
            match = locate(entry['quote'], self.documents)
            reason = '' if self.states(entry['name']) else 'name not found in the source'
            if not reason and not match:
                reason = 'quote not found in the source'
            elif not reason and f' {canonical(entry["name"])} ' not in f' {canonical(entry["quote"])} ':
                reason = f'the quote does not name them: {entry["quote"]!r}'
            records.append({**entry, 'status': 'rejected' if reason else 'supported', 'reason': reason})
            if reason:
                self.reject('contributor', entry['name'], reason)
            else:
                kept.append(entry)
        self.evidence['contributors'] = records
        return kept

    def quoted(self, name, value, quote):
        """A statement in the model's words, which needs both a real quote and no facts of its own."""
        if not value.strip():
            return ''
        if not self.has(quote):
            self.reject(name, value, f'quote not found in the source: {quote!r}')
            return ''
        return self.prose(name, value)

    def portal(self, value):
        value = value.strip()
        if value and not self.states(value) and value.casefold() not in self.source.casefold():
            self.reject('portal', value, 'not found in the source')
            return ''
        return value

    def day(self, name, value, quote, posted):
        """A day that the quote gives. Without a year there, it is the one nearest to the day the text was posted."""
        if not value.strip():
            return None
        try:
            found = date.fromisoformat(value)
        except ValueError:
            return self.reject(name, value, 'not a date')
        if not self.has(quote):
            return self.reject(name, value, f'quote not found in the source: {quote!r}')
        range_ends = DAY_RANGE.sub(lambda span: f'{span[1]} {span[4]}' if int(span[2]) < int(span[4]) else span[0], quote)
        stated = {(y, d) for y, m, d in dates(quote) | dates(range_ends) if m == found.month}
        if (found.year, found.day) in stated or (None, found.day) in stated and abs(found - posted) <= timedelta(days=183):
            return found
        return self.reject(name, value, f'date not stated in the quote: {quote!r}')

    def last_day(self, found, posted):
        """The last day of a course: as stated, or else from its first day and its length when both are stated."""
        self.evidence['course_dates'] = found
        if found['last_day'].strip():
            return self.day('last day', found['last_day'], found['last_day_quote'], posted)
        first, length = self.day('first day', found['first_day'], found['first_day_quote'], posted), found['length']
        if not first or length < 1 or not found['length_unit']:
            return None
        # "A week-long course" states one week without a figure; "a six-week-long course" does not.
        before = [canonical(found['length_quote'][:match.start()]).split()[-1:] or ['']
                  for match in re.finditer(rf'\b{found["length_unit"]}[\s-]?long\b', found['length_quote'], re.I)]
        one = before and not any(re.match(r'\d|(?:multi|half|several|few)$', word) for word, in before)
        lengths = figures(found['length_quote']) | ({1} if one else set())
        if not self.has(found['length_quote']) or length not in lengths:
            return self.reject('length', f'{length} {found["length_unit"]}', f'not stated in the quote: {found["length_quote"]!r}')
        # The longest it can take, so that nothing is called over too early.
        return first + timedelta(days=length * {'day': 1, 'week': 7, 'month': 31}[found['length_unit']] - 1)

    def due_dates(self, filing, found):
        """[(date, label)]. The line must hold the day and name the filing; its year can come from a heading."""
        words = canonical(filing).split()
        # A name made only of common words, eg "Annual return", has to be on the line as a whole.
        named = set(words) - COMMON
        # What tells GSTR-1 from GSTR-3B, or category X from Y, has to be on the line itself.
        exact = {word for word in words if word.isdigit() or len(word) == 1} - {'a', 's'}
        kept, records = {}, []
        for entry in found:
            reason, due = '', None
            match = locate(entry['quote'], self.documents)
            try:
                due = date.fromisoformat(entry['date'])
            except ValueError:
                reason = 'not a date'
            if due and not match:
                reason = 'quote not found in the source'
            elif due:
                stated = {(y, d) for y, m, d in dates(entry['quote']) if m == due.month}
                if (due.year, due.day) not in stated and not (
                        (None, due.day) in stated and any(m == due.month and y == due.year for y, m, _ in self.dates)):
                    reason = 'date not stated in the quote and its heading'
                elif not (exact <= (line := set(canonical(entry['quote']).split())) and (
                        named & line if named else words and f' {" ".join(words)} ' in f' {canonical(entry["quote"])} ')):
                    reason = 'the quote does not name the filing'
            records.append({**entry, 'status': 'rejected' if reason else 'supported', 'reason': reason})
            if reason:
                self.reject(f'due date of {filing}', entry['date'], f'{reason}: {entry["quote"]!r}')
            else:
                kept.setdefault(due, self.prose(f'period of {filing}', entry['label']))
        self.evidence.setdefault('due_dates', {})[filing] = records
        return sorted(kept.items())


# Words that do not say which filing a calendar line is about.
COMMON = set('a an and annual by category filing for form in is monthly of on or quarterly return returns scheme state states statement the to under'.split())
LAW_NAMES = {'section', 'sections', 'rule', 'rules', 'schedule', 'article', 'regulation', 'clause'}


def hundreds(found):
    """"Two hundred and fifty" as 250: catalog.evidence reads the words up to ninety-nine only."""
    first, rest = found[1], found[2]
    return str((1 if first is None or first.casefold() in ('a', 'an') else int(canonical(first))) * 100 +
               (sum(map(int, canonical(rest).split())) if rest else 0))


def figures(text):
    text = HUNDRED.sub(hundreds, text)
    return {Decimal(number) for number in re.findall(r'\b\d+(?:\.\d+)?\b', canonical(text))}