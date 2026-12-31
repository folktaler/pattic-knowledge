"""Machine translations of the records, for their PDFs. Bhashini is asked by translate_records only, never for a visitor: what it
answers is kept in Translation, by the sentence, and a page or a PDF reads it from there."""
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter
from functools import cache, lru_cache
from http.client import HTTPException

from django.conf import settings

from .languages import LANGUAGES, TERM_PATTERNS
from .models import Contributor, Translation
from .sources.base import NoRedirect

TIMEOUT, TRIES = 60, 4
BATCH, BATCH_CHARACTERS = 24, 6000  # What one request may hold.

# Words that a text puts in capitals for stress. Without this, "NOT" would go as an abbreviation, and the translation would lose it unseen.
STRESSED = (r'NOT|NO(?![. ]*\d)|NOR|NEVER|NONE|NOTHING|CANNOT|WITHOUT|UNLESS|EXCEPT|ONLY|MUST|SHALL|SHOULD|MAY(?= (?:NOT|ONLY|not|only|be)\b)|CAN|WILL|DO|DOES|IS|ARE|BE|HAS|HAVE|AND|OR|BUT|IF|ANY|ALL|EACH|EVERY|BOTH|'
            'EITHER|ALWAYS|BEFORE|AFTER|ABOVE|BELOW|WITHIN|UNTIL|THE|THIS|THAT|TO|OF|FOR|FROM|IN|ON|BY|AT|WITH|ALSO|YES|NEW|OLD|FREE|NOTE|IMPORTANT|MANDATORY|REQUIRED|'
            'OPTIONAL|ALLOWED|PERMITTED|PROHIBITED|EXEMPT|VALID|INVALID')
# Abbreviations that the model garbles or that look like the end of a sentence.
WRITTEN_OUT = [(re.compile(pattern), text) for pattern, text in [
    (rf'(?P<opens>^|[.?!:]\s+)?(?<![\w&-])(?P<word>{STRESSED})(?![\w&-])',
     lambda match: (match['opens'] or '') + (match['word'].lower() if match['opens'] is None else match['word'].capitalize())),
    (r'\bw\.e\.f\.', 'with effect from'), (r'\be\.?g\.[:,]?', 'for example'), (r'\bi\.e\.,?', 'that is'),
    (r'\b(?:S|Sl|Sr)\. ?[Nn]o(s?)\.', r'serial number\1'), (r'\b[Nn]o(s?)\. ?(?=\d)', r'number\1 '), (r'\bF\.?Y\.? ?(?=\d)', 'financial year '),
    (r'\bA\.?Y\.? ?(?=\d)', 'assessment year '), (r'\b[Ss]ec\. ?(?=\d)', 'section '), (r'\bForm(?=\d)', 'Form '), (r'\bvs\. |(?<=\w )v\. (?=[A-Z])', 'versus '),
    # It takes "under" before an amount for "under" a law.
    (r'\b(U|u)nder (?=₹|Rs\b|INR\b)', 'below '),
    # "No TDS" would be a number.
    (r'\b([Nn]o) (?=[A-Z]{2,}|\d+[A-Z]+ )(?<!Form No )', r'\1 any '),
    # To draw wages is to pull or to sketch them.
    (r'\bdraw(s|ing|) (?=(?:wages|salary|a salary|more|less|up to)\b)', r'earn\1 ')]]

MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December']
MONTH = rf'(?:{"|".join(MONTHS)})'
SHORT = r'(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sept?|Oct|Nov|Dec)\b\.?'
DAY, YEAR = r'\d{1,2}(?:st|nd|rd|th)?', r'(?:,? \d{4}| \d{2})(?!\d|[-/,]\d)'
DATE = (rf'\b{DAY},? (?:{MONTH}\b|{SHORT})(?:{YEAR})?|\b(?:{MONTH}\b|{SHORT}) {DAY}\b(?:,? \d{{4}}\b)?|\b(?:{MONTH}\b|{SHORT}){YEAR}'
        rf'|\b(?!May\b){MONTH}\b|\b\d{{1,2}}(?P<dot>[./-])\d{{1,2}}(?P=dot)(?:\d{{4}}|\d{{2}})\b')
MONEY = r'(?:₹|\bRs\.?|\bINR) ?\d[\d,]*(?:\.\d+)?(?<!,)(?: ?(?:[Ll]akh|[Cc]rore|[Tt]housand)s?\b)?'
# The name of a law begins with a capital, but not with a word that only opens the sentence or says which kind of law it is.
NOT_NAME = (r'(?!(?:The|This|That|These|A|An|Under|Which|What|Who|When|Why|How|Can|Could|Are|Is|Was|Do|Does|Did|Has|Have|Will|Must|Should|May|If|In|On|By|As|At|For|From|'
            r'To|With|And|Or|But|Of|Yes|No|Any|All|Both|New|Old|Draft|State|Central|Each|Every|Your|Our|Its|Act|Rules?|Codes?|Schemes?|Bill|Regulations?|'
            r'Schedule|Webinar|Sections?|Chapter|Part|Forms?|Clause|First|Second|Third|Eighth|Read|See|Check|Follow|[IVX]+)\b)')
WORD = r"(?:[A-Z][\w&'’-]*|\([A-Z][^()]*\))"
LAW = (rf'\b{NOT_NAME}{WORD}(?:(?: |(?<![A-Z][A-Z]) and | (?:&|of|for|on) ){WORD})*? (?:Act|Rules|Codes?|Regulations|Schemes?|Bill)\b(?:,? \d{{4}}\b)?'
       r'|\bCode (?:on|of) [A-Z]\w+(?: [A-Z]\w+)*(?:,? \d{4}\b)?')
NAME = r"\b(?:[A-Z][\w&'’]+ )+(?:Foundation|University|Collective|Associates|Fellows|Lab)\b"
CODE = r'(?:[A-Z]{1,6}[ -]?)?\d+[A-Z]{1,4}(?:-[A-Z])?(?:\(\w{1,5}\))*|\b\d+(?:\(\w{1,5}\))+|[A-Z]{1,6}-?\d+(?:\(\w{1,5}\))*'
CODES = (rf'(?<![\w])(?:{CODE})(?:/(?:{CODE}|\d+))*(?!\w)|(?<!\w)\((?:[a-zA-Z]|[ivx]{{2,5}})\)|\b(?:[A-Z]{{2,}}|[A-Z]+&[A-Z]+|PoSH)(?:[-&][A-Z]+)*(?:s\b|\b)'
         r'|\b[B-HJ-Z]\b(?![.\'’&])|(?<=\bForm )A\b')
ADDRESS = r'\[[^\]\n]+\]\([^)\s]+\)|<?\b(?:https?://|www\.)[^\s<>]*[^\s<>.,;:)]>?|\S+@[\w.-]+\w|\b(?:[\w-]+\.)+(?:in|org|com|net)\b(?:/[^\s<>]*[^\s<>.,;:)])?'

PLACEHOLDER = re.compile(r'\{\d+\}')
# Each keeps some that the model loses in braces. The first is its own.
OTHER_MARKS = [('<ID{}>', r'<[^<>\d]*(\d+)\s*>'), ('X{}', r'(?<!\w)(?:X|एक्स|এক্স|એક્સ|ಎಕ್ಸ್|എക്സ്|எக்ஸ்|ఎక్స్|ਐਕਸ|ଏକ୍ସ) ?(\d+)'), ('"{{{}}}"', r'["“”]?\{(\d+)\}["“”]?')]
LINE = re.compile(r'(\s*(?:(?:[-*+]|(?:\d+|[a-z]|[ivxl]+|[IVXL]+)[.)]|#+)\s+)?)(?:\*\*([^*]+)\*\*(?=$|(?<=:\*\*)))?(.*)')
SENTENCE = re.compile(r'(?<=[.?!])\s+(?=["“‘(\[]?[A-Z\d{]|(?:financial|assessment) year )|(?<=:)\s+')


# The endings of a Hindi plural, and which one a word takes by its last letter.
PLURAL = {**dict.fromkeys(['ों', 'ओं', 'यों'], {'ी': 'ियों', 'ि': 'यों', 'ा': 'ओं', '': 'ों'}),
          **dict.fromkeys(['याँ', 'यां', 'एँ', 'एं'], {'ी': 'ियाँ', 'ि': 'याँ', 'ा': 'एँ', '': ''})}
TERMS = {language: (re.compile(rf'(?<![\w-])(?:{"|".join(f"({TERM_PATTERNS[name]})" for name in strings["terms"])})(?:s|es)?(?![\w-])', re.I),
                    [(name, *term[:2]) for name, term in strings['terms'].items()]) for language, strings in LANGUAGES.items()}
FORMS = {(language, term[0]): term[2] for language, strings in LANGUAGES.items() for term in strings['terms'].values() if term[2:]}
# Letters of every Indian script here, without its digits and full stops, and the vowel signs and the like among them.
SCRIPTS = 'ऀ-ॣॱ-ॿঀ-ৣৰৱਁ-੣ੰ-ੵઁ-ૣଁ-ୣୱஂ-ௗఀ-ౣಀ-ೣഀ-ൣൺ-ൿꯀ-ꯪ꯬꯭'
MARKS = 'ऀ-ः़ा-ॏঁ-ঃ়া-্ਁ-ਃ਼ਾ-੍ઁ-ઃ઼ા-્ଁ-ଃ଼ା-୍ஂா-்ఀ-ఃా-్ಁ-ಃ಼ಾ-್ഀ-ഃാ-്ꯣ-ꯪ꯬꯭'
JOINERS = dict.fromkeys([0x200c, 0x200d])  # Not seen, and not always written.


# Where English says "not" and the translation has to. Not in a set phrase that other languages say in another way.
NOT = re.compile(r"(?<!whether or )\b(?:not(?!-for-| for profit| only| just| merely| less than| more than| later than| exceed\w*| chargeable to tax)"
                 r"|cannot|never|\w+n['’]t)\b", re.I)
NEGATIVES = {language: re.compile(strings['not'].replace(r'\b', f'(?:(?<![{SCRIPTS}])(?=[{SCRIPTS}])|(?<=[{SCRIPTS}])(?![{SCRIPTS}]))'))
             for language, strings in LANGUAGES.items()}
LOST_NOT = '"not" is missing'


class TranslationError(Exception):
    """No answer from Bhashini."""


def terms(language, source):
    """The Hindi, say, of every fixed term in the source."""
    pattern, rows = TERMS[language]
    return [rows[match.lastindex - 1][1] for match in pattern.finditer(source)]


def key(language, source):
    # The terms are part of it, so that a sentence is sent again once a term in it is added or changed.
    return hashlib.sha256('\n'.join([source, *terms(language, source)]).encode()).hexdigest()


def numbers(text):
    # int() reads the digits of every script. A number that is grouped anew, eg: 1,00,000 for 100,000, counts as changed.
    return Counter(str(int(number)) for number in re.findall(r'\d+', re.sub(r'(?<=\d):00\b', '', PLACEHOLDER.sub(' ', text))))


@cache
def written(language, term):
    """Finds a term as a word of its own: दान is not in अनुदान. Its last vowel sign may change with the grammar, it may have a plural ending,
    and a compound may be written with a space, a hyphen or neither. Outside Hindi a word may go on after the term, because those languages
    write their endings and postpositions on to it. What stays the same in all its forms is then the term without its last vowel sign, or
    the pattern that the language gives with the term."""
    if language != 'hi':
        stem = FORMS.get((language, term)) or re.escape(re.sub(f'[{MARKS}]$', '', term.translate(JOINERS))).replace('\\-', ' ')
        stem = re.sub(r'\\? ', '[ -]?', stem)
        return re.compile(f'(?<![{SCRIPTS}])(?:{stem})[{SCRIPTS}]*')
    letters = [letter for word in re.split(r'[\s-]', term) for letter in [*word[:-1], '[ािीे]' if word[-1] in 'ािीे' else word[-1]]]
    return re.compile(rf'(?<![ऀ-ॣ]){"[ -]?".join(letters)}(?:{"|".join(PLURAL)}|ें|ो)?(?![ऀ-ॣ])')


def lost_terms(language, source, text):
    """{term: how many times it is missing}. The longest first, so that a term within another is not counted for both."""
    text, lost = text.translate(JOINERS), {}
    for term, times in sorted(Counter(terms(language, source)).items(), key=lambda row: -len(row[0])):
        text, found = written(language, term).subn(' ', text, count=times)
        if found < times:
            lost[term] = times - found
    return lost


def problem(language, source, text):
    """What a translation lost of the source, or added to it. '' if every number and placeholder is there once, and every fixed term, a "not"
    where English has one, and no English is left."""
    if (before := Counter(PLACEHOLDER.findall(source))) != (after := Counter(PLACEHOLDER.findall(text))):
        return f'names or codes: {sum(before.values())} in English, {sum(after.values())} in the translation'
    if (before := numbers(source)) != (after := numbers(text)):
        return f'numbers missing: {", ".join(before - after) or "none"}; added: {", ".join(after - before) or "none"}'
    if missing := lost_terms(language, source, text):
        return f'fixed terms missing: {", ".join(missing)}'
    if NOT.search(source) and not NEGATIVES[language].search(text):
        return LOST_NOT
    words, own = (PLACEHOLDER.sub(' ', part) for part in [text, source])
    letters = LANGUAGES[language]['letters']
    if re.search(f'(?![{letters}])[{SCRIPTS}]', words):
        return 'letters of another script'
    if re.search('[A-Za-z]{2,}', words) or not re.search(f'[{letters}]', words) and re.search(r'\b(?!(?:the|an?)\b)[a-z]{2,}', own, re.I):
        return 'not translated'
    return '' if text.strip() else 'empty'


@lru_cache(1)
def kept_parts(names):
    """What is not translated: an address, a name, a date, an amount or a code."""
    known = rf'(?<!\w)(?:{"|".join(map(re.escape, names))})(?!\w)|' if names else ''
    return re.compile(rf'(?P<address>{ADDRESS})|{PLACEHOLDER.pattern}|(?P<name>{known}{LAW}|{NAME})|(?P<date>{DATE})|(?P<money>{MONEY})|(?P<code>{CODES})')


@lru_cache(1000)
def masked(names, text):
    """[(sentence as it is sent, [(kind, part) that each placeholder stands for, ...]), ...], the same for every language."""
    pieces = re.split(f'({ADDRESS})', text.strip())
    for pattern, full in WRITTEN_OUT:
        pieces[::2] = [pattern.sub(full, piece) for piece in pieces[::2]]
    parts = []

    def hide(match):
        parts.append((match.lastgroup, match[0]))
        return f'{{{len(parts)}}}'
    rows = []
    for sentence in SENTENCE.split(kept_parts(names).sub(hide, ''.join(pieces))):
        # Numbered anew in each sentence, so that the same sentence is the same string wherever it stands.
        held = [parts[int(found[1:-1]) - 1] for found in PLACEHOLDER.findall(sentence)]
        order = iter(range(1, len(held) + 1))
        rows.append((PLACEHOLDER.sub(lambda _: f'{{{next(order)}}}', sentence), held))
    return rows


def names():
    """The contributors, the longest first, so that a name within another is not taken for it."""
    return sorted(filter(None, Contributor.objects.values_list('name', flat=True)), key=len, reverse=True)


class Words:
    """The words of a PDF in one language. text and markdown give the kept translation. A text with a sentence that has none, or one that
    lost a number, stays in English, and the sentence is added to `missing`."""
    def __init__(self, language, known=None):
        self.language, self.strings = language, LANGUAGES[language]
        self.names = tuple(names() if known is None else known)
        self.dated = re.compile(rf'{"|".join(self.strings["months"])}|^[\d./-]+$')
        self.known, self.missing = {}, set()

    def label(self, text, *values):
        return self.strings['labels'][text].format(*values)

    def day(self, text):
        """A date with its month in this language. The day and the year stay as they are."""
        text = re.sub(r'(?<=\d)(?:st|nd|rd|th)\b', '', text)
        return re.sub(rf'{MONTH}\b|{SHORT}', lambda match: self.strings['months'][
            next(at for at, month in enumerate(MONTHS) if month.startswith(match[0][:3]))], text)

    def printed(self, kind, part):
        """What stands in the translation for a part that is not translated."""
        if kind == 'date':
            return self.day(part)
        if kind == 'money':
            return re.sub(r'(lakh|crore|thousand)s?$', lambda unit: self.strings['units'][unit[1].lower()], part, flags=re.I)
        # A plural "s" has no place in the other language.
        return re.sub(r'(?<=[A-Z])s$', '', part) if kind == 'code' else part

    def masked(self, text):
        """[(sentence as it is sent, what its placeholders stand for), ...]"""
        return [(source, [self.printed(*part) for part in held]) for source, held in masked(self.names, text)]

    def text(self, text):
        done, whole = [], True
        for source, held in self.masked(text or ''):
            # Sent without its colon, which comes back as the vowel sign that looks like one.
            source, colon = (source[:-1], ':') if source.endswith(':') else (source, '')
            found = source
            if answer := self.strings.get('answers', {}).get(source):
                found = answer
            elif re.search(r'[A-Za-z]', PLACEHOLDER.sub('', source)):
                if source not in self.known:
                    self.missing.add(source)
                    whole = False
                found = self.known.get(source, source)
            for number, part in enumerate(held, 1):
                if (self.dated.search(part) and (before := re.search(rf'\b(by|on) \{{{number}\}}', source, re.I))
                        and (words := self.strings['dates'].get(before[1].lower()))):
                    wrong, right = words
                    found = re.sub(rf'(\{{{number}\}})(?:{wrong})(?![{SCRIPTS}])', rf'\1{right}', found)
            found = re.sub(f'(?<=[{SCRIPTS}])[.।]$', self.strings['stop'], found)
            done.append(PLACEHOLDER.sub(lambda match: held[int(match[0][1:-1]) - 1], found) + colon)
        return ' '.join(done) if whole else text

    def markdown(self, text):
        """Line by line: the marks of lists and headings are not sent. A bold label is a string of its own; other bold words lose their marks."""
        lines = []
        for line in text.split('\n'):
            mark, bold, rest = LINE.fullmatch(line).groups()
            lines.append(mark + ' '.join(filter(None, [bold and f'**{self.text(bold)}**', self.text(rest.replace('**', '').strip())])))
        return '\n'.join(lines)

    def read(self, item):
        """Asks for all of a record's own text that its PDF prints."""
        for text in [item.title, item.summary, item.question, item.applies_to, item.public_law_area and item.public_law_area.name,
                     *(due.label for due in item.all_due_dates)]:
            self.text(text)
        self.markdown(item.body)

    def load(self):
        rows = Translation.objects.filter(language=self.language, key__in=[key(self.language, source) for source in self.missing])
        self.known.update({row.source: row.text for row in rows if not problem(self.language, row.source, row.text)})
        self.missing = set()


def words(language, item, related=(), known=None):
    """The words for a record's PDF, or None while a sentence of the record has no translation that keeps every number."""
    found = Words(language, known)
    found.read(item)
    for row in related:
        found.text(row.title)  # One without a translation stays in English.
    found.load()
    found.read(item)
    return None if found.missing else found


def with_terms(language, source, text):
    """The translation with the fixed terms in place of the words that Bhashini may use for them, in the plural where those are. Not where
    there are more of those words than terms are missing: some then stand for another word."""
    pattern, rows = TERMS[language]
    for term, others in {term: others for _, term, others in rows}.items():
        shared, right_for = LANGUAGES[language].get('shared', {}).get(term, ('', ''))
        rest = pattern.sub(lambda match: '' if rows[match.lastindex - 1][1] == term else match[0], source)
        others = '|'.join(filter(None, [others, '' if re.search(rf'\b(?:{right_for})', rest, re.I) else shared]))
        if not others:
            continue
        if language != 'hi':
            other = re.compile(f'(?<![{SCRIPTS}])(?:{others})')  # What follows is an ending, and it stays.
            if len(other.findall(text)) <= lost_terms(language, source, text).get(term, 0):
                text = other.sub(term, text)
            continue
        other = re.compile(rf'(?<![ऀ-ॣ])(?:{others.replace("ी", "[ीि]")})({"|".join(PLURAL)})?(?![ऀ-ॣ])')
        if len(other.findall(text)) <= lost_terms(language, source, text).get(term, 0):
            text = other.sub(lambda match: term + PLURAL[match[1]].get(term[-1], PLURAL[match[1]]['']) if match[1] else term, text)
            text = re.sub('ी(?=ि)', '', text)
    return text


def tidy(language, text):
    """What Bhashini said, with Western digits, as in the rest of a PDF, and without the marks that it gets wrong in this language."""
    for wrong, right in LANGUAGES[language].get('repairs', []):
        text = re.sub(wrong, right, text)
    return re.sub(r'\d', lambda digit: str(int(digit[0])), text).strip()


def translate(language, sources):
    """{source: translation}. Those that lost something are sent again: with the terms they lost in the other language already, and
    "You must not" for a "Do not" that was lost, then also with other placeholders."""
    pattern, rows = TERMS[language]

    def hinted(source):
        lost = lost_terms(language, source, found[source])
        sent = pattern.sub(lambda match: term if (term := rows[match.lastindex - 1][1]) in lost else match[0], source)
        return re.sub('^Do not ', 'You must not ', sent) if problem(language, source, found[source]) == LOST_NOT else sent

    found = {source: with_terms(language, source, text) for source, text in zip(sources, ask(language, sources))}
    for mark, back in [('{{{}}}', r'\{(\d+)\}'), *OTHER_MARKS]:
        again = {source: PLACEHOLDER.sub(lambda match: mark.format(match[0][1:-1]), hinted(source))
                 for source in sources if problem(language, source, found[source])}
        again = {source: sent for source, sent in again.items() if sent != source}
        for source, text in zip(again, ask(language, [*again.values()]) if again else []):
            if not problem(language, source, text := with_terms(language, source, re.sub(back, r'{\1}', text))):
                found[source] = text
    return found


def ask(language, sources):
    """Bhashini's translation of each source, in the same order."""
    body = {'pipelineTasks': [{'taskType': 'translation', 'config': {'language': {'sourceLanguage': 'en', 'targetLanguage': language},
                                                                     'serviceId': settings.PATTIC_BHASHINI_SERVICE}}],
            'inputData': {'input': [{'source': source} for source in sources]}}
    request = urllib.request.Request(settings.PATTIC_BHASHINI_URL, json.dumps(body).encode(), {
        'Content-Type': 'application/json', 'User-Agent': 'translate/1', 'Authorization': settings.PATTIC_BHASHINI_KEY})
    for attempt in range(1, TRIES + 1):
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=TIMEOUT) as response:
                found = [row['target'] for row in json.load(response)['pipelineResponse'][0]['output']]
            if len(found) != len(sources):
                raise ValueError(f'{len(found)} translations for {len(sources)} sentences')
            return [tidy(language, text) for text in found]
        except (OSError, HTTPException, ValueError, LookupError, TypeError) as error:
            refused = isinstance(error, urllib.error.HTTPError) and error.code < 500 and error.code != 429
            if refused or attempt == TRIES:
                raise TranslationError(repr(error)) from error
            time.sleep(2 * attempt)


def batches(sources):
    batch = []
    for source in sources:
        if batch and (len(batch) == BATCH or sum(map(len, batch)) + len(source) > BATCH_CHARACTERS):
            yield batch
            batch = []
        batch.append(source)
    if batch:
        yield batch
