"""Machine translations of the records, for their PDFs. Bhashini is asked by translate_records only, never for a visitor: what it
answers is kept in Translation, by the sentence, and a page or a PDF reads it from there."""
import hashlib
import json
import re
import time
import urllib.error
import urllib.request
from collections import Counter
from functools import cache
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
        # The word that Bhashini puts after a date where English has "by" or "on" before it, and the right one. It does not see that {n} is a date.
        'dates': {'by': ('द्वारा', 'तक'), 'on': ('पर', 'को')},
        # Fixed terms: (English, Hindi, what Bhashini may say instead). Wherever the English is in a text, its translation must hold the
        # Hindi, or the record is not offered. The first and the last are patterns; a plural "s" is found too, and the first that fits counts.
        # {n} is a part that is not translated, such as a number. A word with two senses is here only as far as the words around it tell them
        # apart, and the third holds only words that the Hindi can stand for without a change to the rest of the sentence. Those that are
        # also right for another English word are in 'shared'.
        'terms': [
            # Filing and tax
            ('annual return', 'वार्षिक रिटर्न', 'वार्षिक (?:विवरणी|वापसी|प्रतिफल)'),
            (r'return of income|income[ -]tax return', 'आयकर रिटर्न', 'आय की (?:वापसी|विवरणी)|(?:आय|आयकर) (?:विवरणी|वापसी)|आय (?:(?:का|के) )?रिटर्न'),
            # Not what an investment earns, not "in return", and not to send something back.
            (r'(?<!in )(?<!high )(?<!small )(?<!% of )(?<!% of the )(?<!association )(?<!must )(?<!shall )(?<!should )(?<!will )(?<!may )(?<!can )(?<!cannot )(?<!not )'
             r'(?!(?<=to )return\b)return(?!s? (?:earned|to the|of enhanced|any|it|them|all|unused|unspent|unutilised|excess|money|funds)\b|s (?:the|an?)\b)', 'रिटर्न', 'विवरणी'),
            ('due date', 'अंतिम तिथि', '(?:नियत|देय) (?:तिथि|तारीख)|अंतिम तारीख'), ('assessment year', 'निर्धारण वर्ष', '(?:मूल्यांकन|आकलन) वर्ष'),
            ('tax year', 'कर वर्ष', ''), ('financial year', 'वित्तीय वर्ष', 'वित्त वर्ष'), ('assessing officer', 'निर्धारण अधिकारी', '(?:मूल्यांकन|आकलन) अधिकारी'),
            ('assessee', 'निर्धारिती', ''), ('advance tax', 'अग्रिम कर', ''), ('maximum amount not chargeable to tax', 'अधिकतम कर-मुक्त राशि', ''), ('deductor', 'कटौतीकर्ता', 'डिडक्टर'), ('exemption', 'छूट', ''),
            ('deduction', 'कटौती', ''), ('challan', 'चालान', ''), ('invoice(?! to)', 'इनवॉइस', 'बीजक'),
            (r'application(?= of (?:the |that |its )?(?:income|funds)|(?: and| or) accumul| schedule)|(?<=income )application|(?<=85% )application|(?<=deemed )application|'
             r'(?<=deemed to be )application|(?<= as )application', 'उपयोग', ''),
            ('audit', 'लेखापरीक्षा', 'ऑडिट|लेखा[- ]?परीक्षण'), ('auditor(?!s?[ -]general)', 'लेखापरीक्षक', 'ऑडिटर'), ('compliance', 'अनुपालन', ''),
            (r'forms?(?= (?:number )?[\d{])', 'फॉर्म', 'प्रपत्र|फार्म'), (r'sections?(?= (?:numbers?\b|[\d{]))', 'धारा', 'सेक्शन|अनुभाग'), ('sub-?section', 'उप-धारा', 'उप-?अनुभाग'),
            ('proviso', 'परंतुक', 'परन्तुक'),
            ('compounding', 'शमन', 'कंपाउंडिंग'),
            # Registration
            ('provisional registration', 'अनंतिम पंजीकरण', 'अस्थायी पंजीकरण'), ('provisional approval', 'अनंतिम अनुमोदन', 'अस्थायी अनुमोदन|(?:अनंतिम|अस्थायी) मंजूरी'),
            ('registration certificate', 'पंजीकरण प्रमाणपत्र', ''), ('registration', 'पंजीकरण', ''), ('renewal', 'नवीनीकरण', 'नवीकरण'),
            ('prior permission', 'पूर्व अनुमति', ''), ('registrar', 'रजिस्ट्रार', 'पंजीयक|कुलसचिव'),
            # Organisations and their papers
            ('trust deed', 'न्यास विलेख', '(?:ट्रस्ट|न्यास) डीड|ट्रस्ट विलेख'), ('trustee', 'न्यासी', 'ट्रस्टी'), ('(?<!dispute )(?<!grievance )resolution(?! of (?:the |a )?(?:dispute|grievance|complaint))', 'संकल्प', ''),
            ('governing body', 'शासी निकाय', ''), ('general body', 'आम सभा', 'सामान्य (?:निकाय|सभा)|आम निकाय'), ('office bearer', 'पदाधिकारी', ''),
            ('key functionary|key functionaries', 'प्रमुख पदाधिकारी', 'मुख्य पदाधिकारी|(?:मुख्य|प्रमुख) (?:अधिकारी|कार्यकर्ता|कार्यात्मक)'), ('charitable', 'धर्मार्थ', ''),
            ('non-profit organisation', 'गैर-लाभकारी संगठन', ''), (r'(?<!civil )(?<!to )(?<!for )society|societies', 'सोसायटी', 'सोसाइटी'),
            ('memorandum of association', 'संगम ज्ञापन', '(?:संगठन|संघ) (?:के )?ज्ञापन'), ('articles of association', 'संगम अनुच्छेद', ''),
            ('objects(?! (?:of|to))', 'उद्देश्य', ''), ('strike off', 'स्ट्राइक ऑफ', ''),
            # Money given
            ('foreign contribution', 'विदेशी अंशदान', 'विदेशी योगदान'), ('foreign hospitality', 'विदेशी आतिथ्य', ''), ('foreign source', 'विदेशी स्रोत', ''),
            ('anonymous donation', 'अनाम दान', '(?:बेनामी|गुमनाम|अज्ञात) दान'), ('donation', 'दान', ''), ('donor', 'दाता', 'दानदाता|दानकर्ता'),
            ('social stock exchange', 'सोशल स्टॉक एक्सचेंज', 'सामाजिक स्टॉक एक्सचेंज'),
            ('implementing agency|implementing agencies', 'कार्यान्वयन एजेंसी', '(?:कार्यान्वयन करने वाली|लागू करने वाली|कार्यान्वित करने वाली) एजेंसी'),
            ('ongoing project', 'चालू परियोजना', '(?:चल रही|जारी) परियोजना'), ('impact assessment', 'प्रभाव मूल्यांकन', 'प्रभाव (?:आकलन|निर्धारण)'),
            ('administrative expense|administrative expenditure', 'प्रशासनिक व्यय', 'प्रशासनिक खर्च'), ('overhead', 'उपरिव्यय', 'ओवरहेड'),
            ('utilisation certificate', 'उपयोगिता प्रमाणपत्र', 'उपयोग प्रमाण ?पत्र'),
            # Employment
            ('establishment(?!s? of)', 'प्रतिष्ठान', ''),
            ('gratuity', 'ग्रेच्युटी', 'ग्रैच्युटी|ग्रैच्यूटी|आनुतोषिक'), ('provident fund', 'भविष्य निधि', ''), ('pension', 'पेंशन', ''),
            ('wage ceiling', 'वेतन सीमा', 'मजदूरी (?:की )?(?:अधिकतम )?सीमा|वेतन (?:की |की अधिकतम |अधिकतम )सीमा'), ('contract labour', 'ठेका श्रम', '(?:अनुबंध|संविदा) (?:श्रम|श्रमिक)'),
            ('maternity benefit', 'मातृत्व लाभ', 'प्रसूति (?:लाभ|हितलाभ|प्रसुविधा)'), ('maternity leave', 'मातृत्व अवकाश', 'मातृत्व छुट्टी|प्रसूति (?:छुट्टी|अवकाश)'),
            ('employment injury|employment injuries', 'रोजगार चोट', '(?:नौकरी|रोजगार|रोज़गार) (?:की |के दौरान |में )?(?:चोट|क्षति)'),
            # Phrases
            ('in substance', 'वास्तव में', ''), ('prospectively', 'भावी प्रभाव से', ''), (r'(?<=contribution )in kind|(?<=contributions )in kind|(?<=remuneration )in kind', 'वस्तु के रूप में', ''),
        ],
        # What Bhashini may also say for a term, and the English that it is right for: खंड is a section or a clause. It is replaced only in a
        # sentence without that English.
        'shared': {
            'रिटर्न': ('वापसी|प्रतिफल', 'return|refund|back|withdr|repa|reimburse|consideration|yield'), 'निर्धारिती': ('करदाता', 'tax ?payer'),
            'इनवॉइस': ('चालान', 'challan'), 'उपयोग': ('अनुप्रयोग|आवेदन', 'appl'), 'धारा': ('खंड', 'clause|section|part|paragraph|block|segment|volume'),
            'परंतुक': ('प्रावधान|उपबंध', 'provi'), 'शमन': ('चक्रवृद्धि', 'compound|interest'), 'संकल्प': ('प्रस्ताव|समाधान', 'propos|offer|motion|sol|settle|remed|address'),
            'धर्मार्थ': ('परोपकारी', 'philanthrop|benevolen'), 'उद्देश्य': ('वस्तु', 'object|good|item|article|thing|commodit|product|kind'),
            'सोसायटी': ('समाज|समिति|संस्था', 'soci|communit|committee|institut|organi|associat|bod|entit|agenc|establish|foundation|non-?profit|charit'),
            'उपरिव्यय': ('अधिभार', 'surcharge|cess'), 'प्रतिष्ठान': ('स्थापना|संस्थान', 'establish|set|incorporat|form|creat|institut|organi|found'),
            'ग्रेच्युटी': ('उपदान', 'subsid|grant'), 'भावी प्रभाव से': ('संभावित रूप से', 'possib|potential|likel|probab|prospect'),
            'वस्तु के रूप में': ('(?:किसी )?प्रकार (?:में|के|से)', 'kind|type|manner|way|nature|sort|such'),
        },
    },
}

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
OTHER_MARKS = [('<ID{}>', r'<(?:ID|आईडी)\s*(\d+)>'), ('X{}', r'\b(?:X|एक्स) ?(\d+)'), ('"{{{}}}"', r'["“”]?\{(\d+)\}["“”]?')]
LINE = re.compile(r'(\s*(?:(?:[-*+]|(?:\d+|[a-z]|[ivxl]+|[IVXL]+)[.)]|#+)\s+)?)(?:\*\*([^*]+)\*\*(?=$|(?<=:\*\*)))?(.*)')
SENTENCE = re.compile(r'(?<=[.?!])\s+(?=["“‘(\[]?[A-Z\d{]|(?:financial|assessment) year )|(?<=:)\s+')


# The endings of a Hindi plural, and which one a word takes by its last letter.
PLURAL = {**dict.fromkeys(['ों', 'ओं', 'यों'], {'ी': 'ियों', 'ि': 'यों', 'ा': 'ओं', '': 'ों'}),
          **dict.fromkeys(['याँ', 'यां', 'एँ', 'एं'], {'ी': 'ियाँ', 'ि': 'याँ', 'ा': 'एँ', '': ''})}
TERMS = {language: (re.compile(rf'(?<![\w-])(?:{"|".join(f"({pattern})" for pattern, *_ in strings["terms"])})(?:s|es)?(?![\w-])', re.I),
                    strings['terms']) for language, strings in LANGUAGES.items()}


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
def written(term):
    """Finds a term as a word of its own: दान is not in अनुदान. Its last vowel sign may change with the grammar, it may have a plural ending,
    and a compound may be written with a space, a hyphen or neither."""
    letters = [letter for word in re.split(r'[\s-]', term) for letter in [*word[:-1], '[ािीे]' if word[-1] in 'ािीे' else word[-1]]]
    return re.compile(rf'(?<![ऀ-ॣ]){"[ -]?".join(letters)}(?:{"|".join(PLURAL)}|ें|ो)?(?![ऀ-ॣ])')


def lost_terms(language, source, text):
    """{term: how many times it is missing}. The longest first, so that a term within another is not counted for both."""
    lost = {}
    for term, times in sorted(Counter(terms(language, source)).items(), key=lambda row: -len(row[0])):
        text, found = written(term).subn(' ', text, count=times)
        if found < times:
            lost[term] = times - found
    return lost


def problem(language, source, text):
    """What a translation lost of the source, or added to it. '' if every number and placeholder is there once, and every fixed term, and no
    English is left."""
    if (before := Counter(PLACEHOLDER.findall(source))) != (after := Counter(PLACEHOLDER.findall(text))):
        return f'names or codes: {sum(before.values())} in English, {sum(after.values())} in the translation'
    if (before := numbers(source)) != (after := numbers(text)):
        return f'numbers missing: {", ".join(before - after) or "none"}; added: {", ".join(after - before) or "none"}'
    if missing := lost_terms(language, source, text):
        return f'fixed terms missing: {", ".join(missing)}'
    words, own = (PLACEHOLDER.sub(' ', part) for part in [text, source])
    if re.search('[A-Za-z]{2,}', words) or not re.search('[ऀ-ॣ]', words) and re.search(r'\b(?!(?:the|an?)\b)[a-z]{2,}', own, re.I):
        return 'not translated'
    return '' if text.strip() else 'empty'


class Words:
    """The words of a PDF in one language. text and markdown give the kept translation. A text with a sentence that has none, or one that
    lost a number, stays in English, and the sentence is added to `missing`."""
    def __init__(self, language):
        self.language, self.strings = language, LANGUAGES[language]
        names = sorted(filter(None, Contributor.objects.values_list('name', flat=True)), key=len, reverse=True)
        known = rf'(?<!\w)(?:{"|".join(map(re.escape, names))})(?!\w)|' if names else ''
        self.fixed = re.compile(rf'(?P<address>{ADDRESS})|{PLACEHOLDER.pattern}|(?P<name>{known}{LAW}|{NAME})|(?P<date>{DATE})|(?P<money>{MONEY})|(?P<code>{CODES})')
        self.dated = re.compile(rf'{"|".join(self.strings["months"])}|^[\d./-]+$')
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
        pieces = re.split(f'({ADDRESS})', text.strip())
        for pattern, full in WRITTEN_OUT:
            pieces[::2] = [pattern.sub(full, piece) for piece in pieces[::2]]
        parts = []

        def hide(match):
            parts.append(self.printed(match))
            return f'{{{len(parts)}}}'
        rows = []
        for sentence in SENTENCE.split(self.fixed.sub(hide, ''.join(pieces))):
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
            for number, part in enumerate(held, 1):
                if self.dated.search(part) and (before := re.search(rf'\b(by|on) \{{{number}\}}', source, re.I)):
                    wrong, right = self.strings['dates'][before[1].lower()]
                    found = re.sub(rf'(\{{{number}\}}) {wrong}(?![ऀ-ॣ])', rf'\1 {right}', found)
            found = re.sub(r'(?<=[ऀ-ॣ])\.$', '।', found)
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


def words(language, item, related=()):
    """The words for a record's PDF, or None while a sentence of the record has no translation that keeps every number."""
    found = Words(language)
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
        shared, right_for = LANGUAGES[language]['shared'].get(term, ('', ''))
        rest = pattern.sub(lambda match: '' if rows[match.lastindex - 1][1] == term else match[0], source)
        others = '|'.join(filter(None, [others, '' if re.search(rf'\b(?:{right_for})', rest, re.I) else shared]))
        if not others:
            continue
        other = re.compile(rf'(?<![ऀ-ॣ])(?:{others.replace("ी", "[ीि]")})({"|".join(PLURAL)})?(?![ऀ-ॣ])')
        if len(other.findall(text)) <= lost_terms(language, source, text).get(term, 0):
            text = other.sub(lambda match: term + PLURAL[match[1]].get(term[-1], PLURAL[match[1]]['']) if match[1] else term, text)
            text = re.sub('ी(?=ि)', '', text)
    return text


def translate(language, sources):
    """{source: translation}. Those that lost something are sent again: with the terms they lost in the other language already, then also
    with other placeholders."""
    pattern, rows = TERMS[language]

    def hinted(source):
        lost = lost_terms(language, source, found[source])
        return pattern.sub(lambda match: term if (term := rows[match.lastindex - 1][1]) in lost else match[0], source)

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
