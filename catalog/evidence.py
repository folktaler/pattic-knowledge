"""Source-grounded evidence checks. Formatting tolerance never changes facts or polarity."""
import html
import re
import unicodedata
from datetime import datetime
from decimal import Decimal

VERSION = 'evidence-3'
SCALES = {'lakh': 100000, 'lac': 100000, 'crore': 10000000, 'cr': 10000000,
          'thousand': 1000, 'million': 1000000, 'billion': 1000000000}
NUMBER = r'\d+(?:,\d{2,3})*(?:\.\d+)?'
MONEY = re.compile(rf'\b({NUMBER})\s*(lakhs?|lacs?|crores?|cr\.?|thousand|million|billion)\b', re.I)
WORDS = dict(zip('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split(), range(20)))
TENS = dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(), range(20, 100, 10)))
CURRENCIES = {'INR': r'₹|\binr\b|\brs\.?|rupees?', 'USD': r'us\s*\$|\busd\b|us dollars?',
              'EUR': r'€|\beur\b|euros?', 'GBP': r'£|\bgbp\b|pounds? sterling'}
SIGNALS = {
    'amount_period': {'per_month': r'per month|monthly|p\s*m', 'per_year': r'per annum|per year|annual|yearly|p\s*a',
                      'total': r'total|entire|project|grant|award|prize|1 time|one time|up to|upto|\bmax\b|maximum|not exceeding'},
    'application_mode': {'nomination': r'nominat', 'invitation': r'invit', 'direct': r'appl|submit|portal|register|proposals?'},
    'covered_costs': {'stipend': r'stipend|salary|fellowship', 'travel': r'travel|airfare|fare',
                      'registration': r'registration|conference fee', 'accommodation': r'accommodat|living|lodg|subsistence',
                      'equipment': r'equipment|instrument', 'consumables': r'consumable|supplies',
                      'personnel': r'personnel|manpower|staff|research fellow|research associate|salary',
                      'overheads': r'overhead|institutional charge', 'other': r'contingenc|other|miscellaneous|publication|patent'},
    'employment_requirement': {'permanent_position': r'permanent|regular position|regular academic|regular research|regular faculty|regular salary',
                               'affiliated_with_eligible_host': r'affiliat|employ|host|institution|working in',
                               'none': r'no employment|not employed|unemployed|employment.*not required'},
    'min_qualification': {0: r'no.*qualification', 1: r'secondary|class 12|class xii',
                          2: r'bachelor|graduate|b\s*tech|b\s*e\b|mbbs', 3: r'master|m\s*tech|m\s*sc|m\s*d\b',
                          4: r'ph\s*d|doctorat'},
}
CRITICAL = {'starts_at', 'ends_at', 'applicant_countries', 'work_countries'}


def canonical(text):
    text = unicodedata.normalize('NFKC', html.unescape(text))
    text = text.replace('\u00ad', '').replace('\u200b', '').replace('\ufeff', '')
    text = re.sub(r'(?<=[a-z])-\s*\n\s*(?=[a-z])', '', text)
    text = text.casefold()
    text = re.sub(r'\[([^\]]+)\]\([^\n]*?\)', r'\1', text)
    text = text.translate(str.maketrans({'’': "'", '‘': "'", '“': '"', '”': '"', '–': '-', '—': '-', '−': '-', '≤': '<=', '≥': '>='}))
    text = re.sub(r'\b(' + '|'.join(TENS) + r')(?:[- ](' + '|'.join(list(WORDS)[1:10]) + r'))?\b',
                  lambda m: str(TENS[m[1]] + WORDS.get(m[2], 0)), text)
    text = re.sub(r'\b(' + '|'.join(WORDS) + r')\b', lambda m: str(WORDS[m[0]]), text)
    text = re.sub(rf'\b({NUMBER})\s*(?:to|-)\s*({NUMBER})\s*(lakhs?|lacs?|crores?|cr|million|thousand|billion)\b',
                  lambda m: f'{m[1]} {m[3]} to {m[2]} {m[3]}', text)
    text = MONEY.sub(lambda m: str(Decimal(m[1].replace(',', '')) * SCALES[m[2].rstrip('.').rstrip('s')]), text)
    text = re.sub(r'(?<=\d),(?=\d)', '', text)
    text = re.sub(r'\b\d+\.\d+\b', lambda m: format(Decimal(m[0]).normalize(), 'f'), text)
    text = re.sub(r'₹|\brs\b\.?\s*|\brupees?\b', ' inr ', text)
    return ' '.join(re.findall(r'\d+(?:\.\d+)?|\w+|[<>=%]', text))


def locate(quote, documents):
    """Find an ordered excerpt in one document/page; never fuzzy-match changed words."""
    chunks = [canonical(x) for x in re.split(r'\.{3,}|…', quote) if canonical(x)]
    if not chunks:
        return None
    for doc in documents:
        sections = re.split(r'--- Page (\d+) ---', doc.text)
        pages = [(None, sections[0]), *[(int(sections[i]), sections[i + 1]) for i in range(1, len(sections), 2)]]
        for page, text in pages:
            source = canonical(text)
            pos, start = 0, None
            for chunk in chunks:
                hit = (' ' + source + ' ').find(' ' + chunk + ' ', pos)
                if hit < 0:
                    break
                gap = source[pos:hit]
                if start is not None and (len(gap.split()) > 40 or re.search(r'\b(?:\d+|no|not|except|excluding|without)\b', gap)):
                    break
                start = hit if start is None else start
                pos = hit + len(chunk)
            else:
                return {'document': doc.pk, 'url': doc.url, 'page': page, 'method': 'normalized_excerpt',
                        'source_excerpt': source[start:pos]}
    return None


def recover(name, value, quote, documents):
    """Recover paraphrased evidence only where value checks and source context agree."""
    if name not in (set(SIGNALS) | CRITICAL | {'age_min', 'age_max', 'duration_months', 'amount_min', 'amount_max', 'application_fee', 'currency'}):
        return None
    stop = set('the a an of to and or in is are be for with as by this that will which'.split())
    wanted = set(canonical(quote).split()) - stop
    if len(wanted) < 4:
        return None
    polarity = {'no', 'not', 'except', 'excluding', 'without', 'only', 'minimum', 'maximum', 'under', 'over', 'before', 'after', '<', '>'}
    numbers = {x for x in wanted if re.fullmatch(r'\d+(?:\.\d+)?', x)}
    best, score = None, 0.7
    for doc in documents:
        sections = re.split(r'--- Page (\d+) ---', doc.text)
        pages = [(None, sections[0]), *[(int(sections[i]), sections[i + 1]) for i in range(1, len(sections), 2)]]
        for page, source in pages:
            for passage in re.split(r'\n\s*\n|(?<=[.!?])\s+(?=[A-Z])', source):
                tokens = set(canonical(passage).split())
                if len(passage.split()) > 160 or not numbers <= tokens or wanted & polarity != tokens & polarity:
                    continue
                overlap = len(wanted & tokens) / len(wanted)
                if overlap < score or supported(name, value, passage):
                    continue
                if name in ('applicant_countries', 'work_countries') and not re.search(r'citizen|resident|national|researcher|scientist|institution|work|eligible|from', passage, re.I):
                    continue
                best, score = {'document': doc.pk, 'url': doc.url, 'page': page,
                               'method': 'recovered_context', 'source_excerpt': passage.strip()}, overlap
    return best


def date_precision(value, quote):
    date = datetime.fromisoformat(value).date()
    forms = [date.strftime(fmt).casefold() for fmt in ('%d %B %Y', '%d %b %Y', '%B %d %Y', '%b %d %Y', '%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%d.%m.%Y')]
    text = re.sub(r'(\d)(?:st|nd|rd|th)\b', r'\1', quote.casefold())
    clean = lambda s: re.sub(r'\b0+(\d)', r'\1', canonical(s))
    if any(clean(form) in clean(text) for form in forms):
        return 'day'
    # Approximate week references use the first day of the named week.
    weeks = {'first': 1, '1st': 1, 'second': 8, '2nd': 8, 'third': 15, '3rd': 15, 'fourth': 22, '4th': 22}
    month = date.strftime('%B').casefold()
    match = re.search(r'\b(' + '|'.join(weeks) + r')\s+week\s+(?:of\s+)?' + month + r'\s+' + str(date.year) + r'\b', quote.casefold())
    if match and date.day == weeks[match[1]]:
        return 'week_start'
    return None


def supported(name, value, quote):
    """Reject detectable contradictions; a grounded excerpt alone is not semantic proof."""
    text = canonical(quote)
    if name in ('amount_min', 'amount_max', 'age_min', 'age_max'):
        lower = bool(re.search(r'\bminimum\b|at least|not less than|>=', text))
        upper = bool(re.search(r'\bmaximum\b|up to|upto|not exceed|not more than|<=', text))
        if lower and not upper and name.endswith('_max'):
            return 'lower bound does not establish an upper bound'
        if upper and not lower and name.endswith('_min'):
            return 'upper bound does not establish a lower bound'
    if name in ('amount_min', 'amount_max') and (interval := re.search(r'\b(\d+(?:\.\d+)?) to (\d+(?:\.\d+)?)\b', text)):
        bound = Decimal(interval[1 if name.endswith('_min') else 2])
        if Decimal(str(value)) != bound:
            return 'amount does not match the corresponding range bound'
    if name in ('amount_min', 'amount_max', 'application_fee'):
        numbers = {Decimal(m[0]) for m in re.finditer(r'\b\d+(?:\.\d+)?\b', text) if not re.match(r'\s*%', text[m.end():])}
        if Decimal(str(value)) not in numbers:
            if value == 0 and re.search(r'free|no fee|nil', text):
                return ''
            return 'amount is not stated in the evidence (including lakh/crore units)'
        if name != 'application_fee' and re.search(r'\b(?:corpus|outlay|overhead limit|equipment cost|travel allowance|fellowship fee)\b', text):
            return 'evidence may describe a budget or cost head rather than a single award'
    elif name in ('age_min', 'age_max', 'max_years_since_phd', 'duration_months'):
        numbers = {Decimal(m[0]) for m in re.finditer(r'\b\d+\b', text)}
        if name == 'duration_months':
            months = {Decimal(n) * (12 if unit.startswith(('year', 'yr')) else 1)
                      for n, unit in re.findall(r'\b(\d+)\s*(years?|yrs?|months?)\b', text)}
            if Decimal(value) not in months:
                return 'duration is not explicitly supported in months or years'
        elif name in ('age_min', 'age_max') and (bound := re.search(
                (r'(?:under|below|less than|not attained(?: the age of)?)' if name == 'age_max' else r'(?:over|above|older than)')
                + r'\s+(\d+)(?:\s+\1)?(?:\s+years?|$)', text)):
            expected = int(bound[1]) + (-1 if name == 'age_max' else 1)
            if value != expected:
                return f'exclusive age bound implies {expected} completed years'
        elif Decimal(value) not in numbers or not re.search(r'age|years?|yrs?|ph\s*d|doctorat', text):
            return 'numeric eligibility constraint is not supported'
    elif name in ('starts_at', 'ends_at'):
        if not date_precision(value, quote):
            return 'extracted date is not supported by the stated date or week'
    elif name == 'currency':
        pattern = CURRENCIES.get(value, rf'\b{value}\b')
        if not re.search(pattern, quote, re.I):
            indian_unit = re.search(r'\b(?:lakhs?|lacs?|crores?|cr)\b', quote, re.I)
            foreign = re.search(r'[$€£]|\b(?:USD|EUR|GBP|AUD|CAD|SGD|dollars?|euros?|pounds?)\b', quote, re.I)
            if value != 'INR' or not indian_unit or foreign:
                return 'currency is not supported by an explicit currency or unambiguous Indian amount unit'
    elif name in ('applicant_countries', 'work_countries'):
        from .countries import COUNTRIES
        countries = dict(COUNTRIES)
        aliases = {'IN': r'india|indian', 'US': r'united states|usa|u\s*s\s*a|american',
                   'GB': r'united kingdom|british|uk', 'DE': r'german', 'FR': r'france|french',
                   'LA': r'lao|laos', 'VN': r'viet\s*nam|vietnam', 'BN': r'brunei'}
        if any(not re.search(aliases.get(code, re.escape(canonical(countries[code]))), text) for code in value):
            return 'not every country is supported by the evidence'
    elif name == 'requires_endorsement':
        if not re.search(r'endors|forward|recommend|head of|institution.*approv', text):
            return 'endorsement requirement is not explicit'
        negative = bool(re.search(r'\bno\b|\bnot\b|without|optional', text))
        if value == negative:
            return 'endorsement polarity contradicts or is not established by evidence'
    elif name in SIGNALS:
        for item in value if isinstance(value, list) else [value]:
            pattern = SIGNALS[name][item]
            if not re.search(pattern, text):
                return f'evidence does not support {item}'
            if name == 'covered_costs' and re.search(r'(?:no|not|excluding|except|without)\s+(?:\w+\s+){0,3}(?:' + pattern + r')|(?:' + pattern + r')\s+(?:\w+\s+){0,3}(?:not covered|not reimbursed|not permitted)', text):
                return f'evidence excludes {item}'
    return ''


def check(data, documents, geography=None):
    from . import llm
    fields, evidence, notes = dict(data), {}, []
    for name in llm.QUOTED:
        value, quote = data[name]['value'], data[name]['quote'].strip()
        record = {'value': value, 'quote': quote, 'status': 'unspecified'}
        if value is not None and value != []:
            match = locate(quote, documents) or recover(name, value, quote, documents)
            supporting_text = match['source_excerpt'] if match and match['method'] == 'recovered_context' else quote
            reason = supported(name, value, supporting_text) if match else 'evidence excerpt not found in a single source page'
            record.update(match or {})
            if (match and reason and name in ('applicant_countries', 'work_countries') and geography
                    and value == [geography['country']] and re.search(r'\bstates?\b|tamil nadu|kerala|karnataka|gujarat', canonical(quote))):
                reason = ''
                record['inference'] = 'Local state reference in ' + geography['name'] + ' (' + geography['country'] + ')'

            record.update(status='rejected' if reason else 'inferred' if 'inference' in record else 'supported', reason=reason)
            if not reason and name == 'currency' and value == 'INR' and not re.search(CURRENCIES['INR'], quote, re.I):
                record.update(status='inferred', inference='INR from an Indian amount unit without a conflicting currency')
            if not reason and name in ('starts_at', 'ends_at'):
                record['precision'] = date_precision(value, supporting_text)
                if record['precision'] == 'week_start':
                    record['status'] = 'inferred'
            if match and reason and isinstance(value, list) and name not in CRITICAL:
                accepted = [item for item in value if not supported(name, [item], supporting_text)]
                if accepted:
                    record.update(status='partial', accepted=accepted)
                    notes.append(f'evidence partially supports {name}: {accepted!r}')
                    fields[name], evidence[name] = accepted, record
                    continue
            if reason:
                notes.append(f'evidence rejected {name}={value!r}: {reason}')
                value = [] if isinstance(value, list) else None
        fields[name], evidence[name] = value, record
    return fields, evidence, notes
