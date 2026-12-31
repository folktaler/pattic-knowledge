"""Machine translations of the records, for their PDFs. Bhashini is asked by translate_records only, never for a visitor: what it
answers is kept in Translation, by the sentence, and a page or a PDF reads it from there."""
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter
from http.client import HTTPException

from django.conf import settings

from .models import Contributor, Translation
from .sources.base import NoRedirect

# Every string that a reader sees and that is not a record's own text. The keys of 'labels' are the words of the English PDF.
# button: the link beside "Download PDF". notice: the first section of the PDF, below the title and the boxes.
LANGUAGES = {
    'hi': {
        'button': 'हिन्दी PDF (मशीनी अनुवाद)',
        'notice': ('मशीनी अनुवाद', 'यह अंग्रेज़ी पाठ का मशीनी अनुवाद है, जो भाषिणी (Bhashini, IndicTrans2) से किया गया है। इसमें गलतियाँ हो सकती हैं। '
                                  'केवल अंग्रेज़ी पाठ ही प्रामाणिक है।'),
        'labels': {
            'Q&A': 'सवाल-जवाब', 'Announcement': 'सूचना', 'Deadline': 'अंतिम तिथि', 'Course': 'कोर्स', 'Concept': 'अवधारणा',
            'Current': 'वर्तमान', 'Awaiting an answer': 'उत्तर की प्रतीक्षा है', 'Superseded by a newer law': 'नए कानून ने इसकी जगह ले ली है', 'Ended': 'समाप्त',
            'PATTIC Forum': 'PATTIC फ़ोरम', 'PATTIC Library': 'PATTIC लाइब्रेरी', 'PATTIC Newsletter': 'PATTIC न्यूज़लेटर', 'PATTIC': 'PATTIC',
            'Due': 'अंतिम तिथि', 'Applies to': 'किन पर लागू', 'Where to file': 'कहाँ दाखिल करें', 'Law': 'कानून', 'Status': 'स्थिति',
            'Answered by': 'उत्तर देने वाले', 'Credit': 'श्रेय', 'Checked {}': '{} को जाँचा गया',
            'No date listed': 'कोई तिथि नहीं दी गई है', 'See the original page': 'मूल पेज देखें', 'Date passed': 'तिथि बीत चुकी है',
            'Question': 'प्रश्न', 'Short answer': 'संक्षिप्त उत्तर', 'In plain words': 'सरल शब्दों में', 'Summary': 'सारांश', 'Due dates': 'अंतिम तिथियाँ',
            'Details': 'विवरण', 'Related': 'संबंधित', 'Date': 'तिथि', 'For': 'किसके लिए',
            'Law area': 'कानून का क्षेत्र', 'Sections cited': 'उद्धृत धाराएँ', 'Asked': 'पूछा गया', 'Answered': 'उत्तर दिया गया', 'Published': 'प्रकाशित',
            'Original last updated': 'मूल पेज का पिछला अपडेट',
            ', due {}': ', अंतिम तिथि {}', ' (date passed)': ' (तिथि बीत चुकी है)', ' (ended)': ' (समाप्त)',
            'Source: ': 'स्रोत: ', 'Read the latest version at ': 'नवीनतम अंग्रेज़ी पाठ यहाँ पढ़ें: ', 'PDF made {}': 'PDF {} को बनाया गया',
            'This content is for educational purposes. Laws change. Check the source and consult a qualified professional for your own case.':
                'यह सामग्री केवल शैक्षिक उद्देश्य के लिए है। कानून बदलते रहते हैं। स्रोत देखें और अपने मामले के लिए किसी योग्य पेशेवर से सलाह लें।',
        },
        'months': ['जनवरी', 'फ़रवरी', 'मार्च', 'अप्रैल', 'मई', 'जून', 'जुलाई', 'अगस्त', 'सितंबर', 'अक्टूबर', 'नवंबर', 'दिसंबर'],
        'units': {'lakh': 'लाख', 'crore': 'करोड़', 'thousand': 'हज़ार'},
    },
}

TIMEOUT, TRIES = 60, 4
BATCH, BATCH_CHARACTERS = 24, 6000  # What one request may hold.

# Abbreviations that the model garbles or that look like the end of a sentence.
WRITTEN_OUT = [(re.compile(pattern), text) for pattern, text in [
    (r'\bw\.e\.f\.', 'with effect from'), (r'\be\.?g\.[:,]?', 'for example'), (r'\bi\.e\.,?', 'that is'),
    (r'\b(?:S|Sl|Sr)\. ?[Nn]o(s?)\.', r'serial number\1'), (r'\b[Nn]o(s?)\. ?(?=\d)', r'number\1 '), (r'\bF\.?Y\.? ?(?=\d)', 'financial year '),
    (r'\bA\.?Y\.? ?(?=\d)', 'assessment year '), (r'\b[Ss]ec\. ?(?=\d)', 'section '), (r'\bForm(?=\d)', 'Form '), (r'\bvs?\. ', 'versus '),
    # It takes "under" before an amount for "under" a law.
    (r'\b(U|u)nder (?=₹|Rs\b|INR\b)', 'below ')]]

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
OTHER_MARK = '<ID{}>', re.compile(r'<(?:ID|आईडी)\s*(\d+)>')  # The model's own. It keeps some that it loses in braces.
LINE = re.compile(r'(\s*(?:(?:[-*+]|\d+[.)]|#+)\s+)?)(?:\*\*([^*]+)\*\*(?=$|(?<=:\*\*)))?(.*)')
SENTENCE = re.compile(r'(?<=[.?!])\s+(?=["“‘(\[]?[A-Z\d{])|(?<=:)\s+')


class TranslationError(Exception):
    """No answer from Bhashini."""


def key(source):
    return hashlib.sha256(source.encode()).hexdigest()


def numbers(text):
    # int() reads the digits of every script. A number that is grouped anew, eg: 1,00,000 for 100,000, counts as changed.
    return Counter(str(int(number)) for number in re.findall(r'\d+', re.sub(r'(?<=\d):00\b', '', PLACEHOLDER.sub(' ', text))))


def problem(source, text):
    """What a translation lost of the source, or added to it. '' if every number and placeholder is there once."""
    if (before := Counter(PLACEHOLDER.findall(source))) != (after := Counter(PLACEHOLDER.findall(text))):
        return f'names or codes: {sum(before.values())} in English, {sum(after.values())} in the translation'
    if (before := numbers(source)) != (after := numbers(text)):
        return f'numbers missing: {", ".join(before - after) or "none"}; added: {", ".join(after - before) or "none"}'
    return '' if text.strip() else 'empty'


class Words:
    """The words of a PDF in one language. text and markdown give the kept translation. A text with a sentence that has none, or one that
    lost a number, stays in English, and the sentence is added to `missing`."""
    def __init__(self, language):
        self.language, self.strings = language, LANGUAGES[language]
        names = sorted(filter(None, Contributor.objects.values_list('name', flat=True)), key=len, reverse=True)
        known = rf'(?<!\w)(?:{"|".join(map(re.escape, names))})(?!\w)|' if names else ''
        self.fixed = re.compile(f'(?P<address>{ADDRESS})|(?P<name>{known}{LAW}|{NAME})|(?P<date>{DATE})|(?P<money>{MONEY})|(?P<code>{CODES})')
        self.known, self.missing = {}, set()

    def label(self, text, *values):
        return self.strings['labels'][text].format(*values)

    def day(self, text):
        """A date with its month in this language. The day and the year stay as they are."""
        text = re.sub(r'(?<=\d)(?:st|nd|rd|th)\b', '', text)
        return re.sub(rf'{MONTH}\b|{SHORT}', lambda match: self.strings['months'][
            next(at for at, month in enumerate(MONTHS) if month.startswith(match[0][:3]))], text)

    def printed(self, match):
        """What stands in the translation for a part that is not translated."""
        if match['date']:
            return self.day(match[0])
        if match['money']:
            return re.sub(r'(lakh|crore|thousand)s?$', lambda unit: self.strings['units'][unit[1].lower()], match[0], flags=re.I)
        # A plural "s" has no place in the other language.
        return re.sub(r'(?<=[A-Z])s$', '', match[0]) if match['code'] else match[0]

    def masked(self, text):
        """[(sentence as it is sent, what its placeholders stand for), ...]"""
        for pattern, full in WRITTEN_OUT:
            text = pattern.sub(full, text)
        parts = []

        def hide(match):
            parts.append(self.printed(match))
            return f'{{{len(parts)}}}'
        rows = []
        for sentence in SENTENCE.split(self.fixed.sub(hide, text.strip())):
            # Numbered anew in each sentence, so that the same sentence is the same string wherever it stands.
            held = [parts[int(found[1:-1]) - 1] for found in PLACEHOLDER.findall(sentence)]
            order = iter(range(1, len(held) + 1))
            rows.append((PLACEHOLDER.sub(lambda _: f'{{{next(order)}}}', sentence), held))
        return rows

    def text(self, text):
        done, whole = [], True
        for source, held in self.masked(text or ''):
            # Sent without its colon, which comes back as the vowel sign that looks like one.
            source, colon = (source[:-1], ':') if source.endswith(':') else (source, '')
            found = source
            if re.search(r'[A-Za-z]', PLACEHOLDER.sub('', source)):
                if source not in self.known:
                    self.missing.add(source)
                    whole = False
                found = self.known.get(source, source)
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
        rows = Translation.objects.filter(language=self.language, key__in=[key(source) for source in self.missing])
        self.known.update({row.source: row.text for row in rows if not problem(row.source, row.text)})
        self.missing = set()


def words(language, item, related=()):
    """The words for a record's PDF, or None while a sentence of the record has no translation that keeps every number."""
    found = Words(language)
    found.read(item)
    for row in related:
        found.text(row.title)  # One without a translation stays in English.
    found.load()
    found.read(item)
    return None if found.missing else found


def translate(language, sources):
    """{source: translation}. Those that lost something are sent once more, with other placeholders."""
    found = dict(zip(sources, ask(language, sources)))
    mark, back = OTHER_MARK
    if again := [source for source in sources if PLACEHOLDER.search(source) and problem(source, found[source])]:
        for source, text in zip(again, ask(language, [PLACEHOLDER.sub(lambda match: mark.format(match[0][1:-1]), source) for source in again])):
            if not problem(source, text := back.sub(r'{\1}', text)):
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
            return found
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
