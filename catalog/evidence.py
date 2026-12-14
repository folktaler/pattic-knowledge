"""Source-grounded evidence checks.

Wording and formats vary too much for strict patterns, so a value is rejected only when it appears in no source
document, or when its quote explicitly contradicts it. Values are looked for in the quote, then the quote's page,
then every document; anything found outside the quote is marked inferred."""
import html
import re
import unicodedata
from datetime import datetime
from decimal import Decimal

VERSION = 'evidence-14'
SCALES = {'lakh': 100000, 'lac': 100000, 'crore': 10000000, 'cr': 10000000,
          'thousand': 1000, 'million': 1000000, 'billion': 1000000000}
NUMBER = r'\d+(?:,\d{2,3})*(?:\.\d+)?'
MONEY = re.compile(rf'\b({NUMBER})\s*(lakhs?|lacs?|crores?|cr\.?|thousand|million|billion)\b', re.I)
WORDS = dict(zip('zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen'.split(), range(20)))
TENS = dict(zip('twenty thirty forty fifty sixty seventy eighty ninety'.split(), range(20, 100, 10)))
# A bare $ or "dollars" supports any dollar currency; the model picks which one from the institution's context.
CURRENCIES = {'INR': r'₹|\binr(?![a-z])|\brs\b|rupees?|\blakhs?\b|\blacs?\b|\bcrores?\b|\bcr\b', 'EUR': r'€|\beur(?![a-z])|euros?',
              'GBP': r'£|\bgbp(?![a-z])|\bpounds?\b', 'JPY': r'¥|\bjpy(?![a-z])|\byen\b', 'CHF': r'\bchf(?![a-z])|swiss francs?',
              **{code: rf'\$|\b{code}(?![a-z])|dollars?' for code in ('USD', 'CAD', 'AUD', 'NZD', 'SGD')}}
DOLLARS = {'USD', 'CAD', 'AUD', 'NZD', 'SGD'}
MONTHS = r'(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?'  # Tolerates misspellings such as "Februrary".
COSTS = {'stipend': r'stipend|salary|fellowship', 'travel': r'travel|airfare|fare', 'registration': r'registration|conference fee',
         'accommodation': r'accommodat|living|lodg|subsistence', 'equipment': r'equipment|instrument', 'consumables': r'consumable|supplies',
         'personnel': r'personnel|manpower|staff|research fellow|research associate|salary', 'overheads': r'overhead|institutional charge',
         'other': r'contingenc|miscellaneous|publication|patent'}
CRITICAL = {'starts_at', 'ends_at'}


def canonical(text):
    text = unicodedata.normalize('NFKC', html.unescape(text))
    text = text.replace('\u00ad', '').replace('\u200b', '').replace('\ufeff', '')
    text = re.sub(r'(?<=[a-z])-\s*\n\s*(?=[a-z])', '', text)
    text = text.casefold()
    text = re.sub(r'(?<=[^\W\d_])(?=\d)|(?<=\d)(?=[^\W\d_])', ' ', text)  # JPY362,000, 5lakh, 20k
    text = re.sub(r'\[([^\]]+)\]\([^\n]*?\)', r'\1', text)
    text = text.translate(str.maketrans({'’': "'", '‘': "'", '“': '"', '”': '"', '–': '-', '—': '-', '−': '-', '≤': '<=', '≥': '>='}))
    text = re.sub(r'\b(' + '|'.join(TENS) + r')(?:[- ](' + '|'.join(list(WORDS)[1:10]) + r'))?\b',
                  lambda m: str(TENS[m[1]] + WORDS.get(m[2], 0)), text)
    text = re.sub(r'\b(' + '|'.join(WORDS) + r')\b', lambda m: str(WORDS[m[0]]), text)
    text = re.sub(r'(?<=\d)[ \u00a0\u202f](?=\d{3}\b)', '', text)
    text = re.sub(r'\b(\d+(?:\.\d+)?) k\b', lambda m: str(Decimal(m[1]) * 1000), text)
    # Currency-qualified M/B are monetary units; bare "2 m" may mean metres.
    text = re.sub(rf'([$€£₹]|\b(?:usd|eur|gbp|inr|cad|aud|chf|sgd)\s*)({NUMBER})\s*(m|bn|b)\b',
                  lambda m: m[1] + str(Decimal(m[2].replace(',', '')) * (1000000 if m[3] == 'm' else 1000000000)), text)
    text = re.sub(rf'\b({NUMBER})\s*(?:to|-)\s*({NUMBER})\s*(lakhs?|lacs?|crores?|cr|million|thousand|billion)\b',
                  lambda m: f'{m[1]} {m[3]} to {m[2]} {m[3]}', text)
    text = MONEY.sub(lambda m: str(Decimal(m[1].replace(',', '')) * SCALES[m[2].rstrip('.').rstrip('s')]), text)
    text = re.sub(r'(?<=\d),(?=\d)', '', text)
    text = re.sub(r'\b\d+\.\d+\b', lambda m: format(Decimal(m[0]).normalize(), 'f'), text)
    text = re.sub(r'₹|\brs\b\.?\s*|\brupees?\b', ' inr ', text)
    return ' '.join(re.findall(r'\d+(?:\.\d+)?|\w+|[<>=%]', text))


def pages(documents):
    """(document, page number or None, text) for every page of every document."""
    for doc in documents:
        sections = re.split(r'--- Page (\d+) ---', doc.text)
        yield doc, None, sections[0]
        for i in range(1, len(sections), 2):
            yield doc, int(sections[i]), sections[i + 1]


def locate(quote, documents):
    """Find an ordered excerpt in one document/page; never fuzzy-match changed words."""
    chunks = [canonical(x) for x in re.split(r'\.{3,}|…', quote) if canonical(x)]
    if not chunks:
        return None
    for doc, page, text in pages(documents):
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
    """Find a paraphrased quote: the passage sharing most of its words, numbers and negations, and holding the value."""
    stop = set('the a an of to and or in is are be for with as by this that will which'.split())
    wanted = set(canonical(quote).split()) - stop
    if len(wanted) < 4:
        return None
    polarity = {'no', 'not', 'except', 'excluding', 'without'}
    numbers = {x for x in wanted if re.fullmatch(r'\d+(?:\.\d+)?', x)}
    best, score = None, 0.6
    for doc, page, source in pages(documents):
        for passage in re.split(r'\n\s*\n|(?<=[.!?])\s+(?=[A-Z])', source):
            tokens = set(canonical(passage).split())
            if len(passage.split()) > 160 or not numbers <= tokens or wanted & polarity != tokens & polarity:
                continue
            overlap = len(wanted & tokens) / len(wanted)
            if overlap >= score and present(name, value, passage):
                best, score = {'document': doc.pk, 'url': doc.url, 'page': page,
                               'method': 'recovered_context', 'source_excerpt': passage.strip()}, overlap
    return best


def dates(text):
    """{(year or None, month, day or None)} for every date written in common formats."""
    # canonical() separates digits and letters: "5th November" becomes "5 th november".
    text = re.sub(r'(\d)\s*(?:st|nd|rd|th)\b', r'\1', text.casefold())
    french = dict(zip('janvier février fevrier mars avril mai juin juillet août aout septembre octobre novembre décembre decembre'.split(),
                      'jan feb feb mar apr may jun jul aug aug sep oct nov dec dec'.split()))
    text = re.sub(r'\b(' + '|'.join(french) + r')\b', lambda match: french[match[0]], text)
    month = lambda m: 'jan feb mar apr may jun jul aug sep oct nov dec'.split().index(m[:3]) + 1
    year = lambda y: int(y) + (2000 if len(y) == 2 else 0) if y else None
    found = set()
    for d, m, y in re.findall(rf'\b(\d{{1,2}})[\s,.-]*(?:of\s+)?{MONTHS}[\s,.-]*(\d{{4}})?', text):
        found.add((year(y), month(m), int(d)))
    for m, d, y in re.findall(rf'\b{MONTHS}\s*(\d{{1,2}})\b,?\s*(\d{{4}})?', text):
        found.add((year(y), month(m), int(d)))
    for m, y in re.findall(rf'\b{MONTHS},?\s+(\d{{4}})\b', text):
        found.add((int(y), month(m), None))
    # A shared year applies to both ends of a same-year month range.
    # Do not guess the opening year for a range crossing New Year.
    for first, last, y in re.findall(rf'\b{MONTHS}\s*(?:[-–—]|to)\s*{MONTHS},?\s+(\d{{4}})\b', text):
        if month(first) <= month(last):
            found.add((int(y), month(first), None))
    for a, b, y in re.findall(r'\b(\d{1,2})[./-](\d{1,2})[./-](\d{4}|\d{2})\b', text):
        found |= {(year(y), int(b), int(a)), (year(y), int(a), int(b))}  # Day-first or month-first.
    for y, m, d in re.findall(r'\b(\d{4})[./-](\d{1,2})[./-](\d{1,2})\b', text):
        found.add((int(y), int(m), int(d)))
    return found


def date_precision(value, text):
    date = datetime.fromisoformat(value).date()
    found = dates(text)
    if (date.year, date.month, date.day) in found:
        return 'day'
    # Approximate week references use the first day of the named week.
    weeks = {'first': 1, '1st': 1, 'second': 8, '2nd': 8, 'third': 15, '3rd': 15, 'fourth': 22, '4th': 22}
    match = re.search(r'\b(' + '|'.join(weeks) + r')\s+week\s+(?:of\s+)?' + date.strftime('%B').casefold() + r',?\s+' + str(date.year), text.casefold())
    if match and date.day == weeks[match[1]]:
        return 'week_start'
    if (None, date.month, date.day) in found:
        return 'day_without_year'
    if (date.year, date.month, None) in found:
        return 'month'
    return None


def numbers(text):
    """Numbers in the text, also read with European thousands separators (1.500 €) and table units ("in lakhs")."""
    found = {Decimal(n.replace('.', '')) for n in re.findall(r'\b\d{1,3}(?:\.\d{3})+\b', text)}
    text = canonical(text)
    found |= {Decimal(m[0]) for m in re.finditer(r'\b\d+(?:\.\d+)?\b', text) if not text.startswith(' %', m.end())}
    for unit in set(re.findall(r'\bin (lakh|crore|thousand|million)s?\b', text)):
        found |= {n * SCALES[unit] for n in found}
    return found


def present(name, value, text):
    """Whether the value is written in the text. Fields without a checkable form are always present."""
    if name in ('amount_min', 'amount_max', 'application_fee'):
        # "Less than ₹8 crore" can be extracted as 79999999.
        return bool({Decimal(str(value)), Decimal(str(value)) + 1} & numbers(text)) or (value == 0 and bool(re.search(r'free|no fee|nil|no charge', text, re.I)))
    if name in ('age_min', 'age_max', 'max_years_since_phd'):
        return bool({Decimal(value), Decimal(value) + 1, Decimal(value) - 1} & numbers(text))  # Exclusive bounds.
    if name == 'duration_months':
        stated = re.findall(r'\b(\d+(?:\.\d+)?)\s*(years?|yrs?|months?)\b', canonical(text))
        return Decimal(value) in ({Decimal(n) * (1 if unit.startswith('month') else 12) for n, unit in stated} if stated else numbers(text))
    if name in ('starts_at', 'ends_at'):
        return bool(date_precision(value, text))
    if name == 'currency':
        return bool(re.search(CURRENCIES.get(value, rf'\b{value}(?![a-z])'), text, re.I))
    return True


def contradicts(name, value, quote):
    """Explicit contradictions in the quote itself."""
    text = canonical(quote)
    if name in ('amount_min', 'amount_max'):
        lower = re.search(r'\bminimum\b|at least|not less than|upwards of|>=', text)
        upper = re.search(r'\bmaximum\b|up to|upto|not exceed|not more than|<=', text)
        if name == 'amount_max' and lower and not upper:
            return 'the quote states a lower bound, not a maximum'
        if name == 'amount_min' and upper and not lower:
            return 'the quote states an upper bound, not a minimum'
    if name == 'currency':
        others = [code for code, pattern in CURRENCIES.items() if code != value and re.search(pattern, quote, re.I)]
        if others and not present(name, value, quote) and not (value in DOLLARS and set(others) <= DOLLARS):
            return f'the quote states {others[0]}'
    if name == 'requires_endorsement':
        negated = re.search(r'not required|not necessary|not needed|optional|no need|need not|not mandatory', text)
        required = re.search(r'\bmust\b|(?<!not )(?<!need )(?:required|mandatory|necessary|compulsory)|will not be (?:considered|accepted|entertained|reviewed|taken up|processed)|'
                             r'(?:liable to be|will be) rejected', text)
        required = required and re.search(r'endors|forward|recommend|head of|competent authority', text)
        if value and negated and not required:
            return 'the quote says endorsement is not required'
        if value is False and required and not negated:
            return 'the quote says endorsement is required'
    return ''


def excluded(cost, quote):
    pattern = COSTS.get(cost, re.escape(cost))
    return re.search(rf'(?:no|not|excluding|except|without)\s+(?:\w+\s+){{0,3}}(?:{pattern})|'
                     rf'(?:{pattern})\w*\s+(?:\w+\s+){{0,3}}(?:not covered|not reimbursed|not permitted|not allowed)', canonical(quote))


def check(data, documents):
    from . import llm
    everything = '\n\n'.join(doc.text for doc in documents)
    fields, evidence, notes = dict(data), {}, []
    for name in llm.QUOTED:
        value, quote = data[name]['value'], data[name]['quote'].strip()
        record = {'value': value, 'quote': quote, 'status': 'unspecified'}
        if value is not None and value != []:
            match = (locate(quote, documents) or recover(name, value, quote, documents)) if quote else None
            record.update(match or {})
            excerpt = match['source_excerpt'] if match else quote
            reason = contradicts(name, value, excerpt)
            if name == 'covered_costs':
                kept = [cost for cost in value if not excluded(cost, excerpt)]
                if kept != value:
                    notes.append(f'evidence excludes covered_costs {sorted(set(value) - set(kept))!r}')
                    value = kept
            page = next((text for doc, number, text in pages(documents)
                         if match and doc.pk == match['document'] and number == match['page']), '')
            scope = next((scope for scope, text in (('quote', excerpt if match else ''), ('page', page), ('documents', everything))
                          if present(name, value, text)), None)
            if not reason and scope is None:
                reason = 'value not found in any source document'
            record.update(status='rejected' if reason else 'supported' if scope == 'quote' else 'inferred', reason=reason)
            if record['status'] == 'inferred':
                record['inference'] = f'value found in the {scope}' + ('' if match else '; quote not found verbatim')
            if not reason and name in ('starts_at', 'ends_at'):
                record['precision'] = date_precision(value, {'quote': excerpt, 'page': page}.get(scope, everything))
                if record['precision'] != 'day':
                    record.update(status='inferred', inference=record.get('inference', f"approximate date ({record['precision']})"))
            if reason:
                notes.append(f'evidence rejected {name}={value!r}: {reason}')
                value = [] if isinstance(value, list) else None
        fields[name], evidence[name] = value, record
    if fields['currency'] is None and any(fields[name] is not None for name in ('amount_min', 'amount_max', 'application_fee')):
        # Use the only currency the sources mention; a bare $ cannot tell which dollar.
        mentioned = {code if code not in DOLLARS else '$' for code, pattern in CURRENCIES.items() if re.search(pattern, everything, re.I)}
        if len(mentioned) == 1 and '$' not in mentioned:
            fields['currency'] = mentioned.pop()
            evidence['currency'].update(value=fields['currency'], status='inferred', inference='the only currency in the source documents')
    # An absent deadline is displayed as rolling. A closed heading on the call
    # page must not silently become a rolling call; attachments may describe old
    # rounds, so only inspect the primary document for this explicit notice.
    closed = re.search(
        r'\b(?:applications?|nominations?|proposals?)(?: (?:window|round|period|deadline|submissions))?'
        r'(?: for[^\n.!?]+?)?[\s:*|]+(?:(?:are|is|now|currently)\s+)*closed\b'
        r'|\b(?:not|no longer)\s+(?:currently\s+)?accepting\s+(?:unsolicited\s+)?(?:applications?|nominations?|proposals?)\b'
        r'|\b(?:applications?|nominations?|proposals?)\s+no longer (?:being )?accepted\b'
        r'|\b(?:this grant|grant cycle)\s+has (?:now )?closed\b'
        r'|^[ \t|]*Online application[\s|]+Currently closed\b'
        r'|^[ \t#*]*(?:Application )?Status[\s:*]+Closed\b',
        documents[0].text, re.I | re.M) if documents else None
    future_start = (fields['starts_at'] and
                    datetime.fromisoformat(fields['starts_at']).date() > datetime.now().astimezone().date())
    if fields['ends_at'] is None and closed and not future_start:
        quote = closed[0].strip(' \t#*_')
        reason = 'the call page says applications are closed but no supported deadline is available'
        evidence['ends_at'].update(status='rejected', reason=reason, quote=quote,
                                   document=documents[0].pk, url=documents[0].url)
        notes.append(f'evidence rejected ends_at: {reason}')
    return fields, evidence, notes
