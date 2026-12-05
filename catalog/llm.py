"""Structured extraction of Scheme fields from document text with OpenAI (Responses API), Anthropic (Messages API), or Gemini (generateContent API).

Field rules live in the schema's descriptions, next to the fields; the prompt in Settings → Portal holds the
general instructions.
"""
import hashlib
import json
from collections import deque
from contextlib import contextmanager
from threading import Condition, Lock
import urllib.error
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo
from urllib.parse import quote

from . import choices as c
from .http import cooldown, pace, retry_delay

PROVIDERS = [('openai', 'OpenAI'), ('anthropic', 'Anthropic'), ('gemini', 'Gemini')]

_EXTRACTIONS = Condition()
_active_extractions = 0
_waiting_extractions = deque()


@contextmanager
def extraction_slot(limit):
    """Share capacity fairly so large sources cannot repeatedly bypass waiting calls."""
    global _active_extractions
    with _EXTRACTIONS:
        ticket = object()
        _waiting_extractions.append(ticket)
        _EXTRACTIONS.notify_all()
        try:
            _EXTRACTIONS.wait_for(lambda: _waiting_extractions[0] is ticket and _active_extractions < limit)
        except BaseException:
            _waiting_extractions.remove(ticket)
            _EXTRACTIONS.notify_all()
            raise
        _waiting_extractions.popleft()
        _active_extractions += 1
        _EXTRACTIONS.notify_all()
    try:
        yield
    finally:
        with _EXTRACTIONS:
            _active_extractions -= 1
            _EXTRACTIONS.notify_all()

DEFAULT_PROMPT = '''You extract structured data about one research funding call from the official text of the funder's page.
The text may be noisy (menus, FAQs, forms). Use only what it states about this call, and capture everything it states that fits a field.

- Unknown is not "no": when the text does not state something, return null, an empty list or an empty string. Never guess or use outside knowledge.
- Never derive values: no stipend × duration, no age from "years since PhD", no currency conversion.
- For every fact you extract, add one {field, quote} to quotes: a short excerpt copied verbatim from the text that supports it.
- Description, eligibility and application instructions are Markdown in your own words: paragraphs separated by a blank line, list items starting with "- ", descriptive links as [label](source URL), dates as YYYY-MM-DD where possible, no HTML. The excerpt is plain text. Never comment on the source text or what it lacks.
- Application instructions are a brief, consolidated checklist an applicant can follow at a glance, not a transcript of the form. Use only supplied URLs and source-stated requirements; never invent steps or links.'''


# Flat values with no unions keep the schema small enough for every provider's constrained decoding:
# unknown is "" for strings and enums, null for numbers and booleans.
def optional(schema):
    if 'enum' in schema:
        return {**schema, 'enum': ['', *schema['enum']]}
    return {**schema, 'type': [schema['type'], 'null']}


def enum(choices):
    return {'type': 'string', 'enum': [value for value, _ in choices]}


def array(items):
    return {'type': 'array', 'items': items}


def text(description):
    return {'type': 'string', 'description': description}


def rule(description, schema):
    return {**schema, 'description': description}


# Plain codes, not a ~250-value enum sent with every request; pipeline.verify drops unknown codes.
COUNTRY = {'type': 'string', 'description': 'ISO 3166-1 alpha-2 code'}
DATE = {'type': 'string'}
IST = ZoneInfo('Asia/Kolkata')
TEXT_FIELDS = ['excerpt', 'description', 'eligibility_description', 'application_instructions']
FIELDS = {
    'starts_at': rule('Opening of this application round, ISO 8601 with timezone. Use +05:30 for Indian calls without a stated timezone. Empty for unspecified dates; never use a publication, project or event date.', DATE),
    'ends_at': rule('Final application deadline for this round, ISO 8601 with timezone. Use +05:30 for Indian calls without a stated timezone; 23:59:59 when only the day is stated. Prefer an explicit extension. Empty for rolling/unspecified deadlines; never invent the year or use a project or event date.', DATE),
    'excerpt': text('One short sentence (under 150 characters) on what the scheme is and its purpose, eg: "Funds '
                    'early-career researchers to set up independent research groups." No '
                    'eligibility, amounts, conditions or other details; those belong in other fields.'),
    'description': text('Everything the call offers: aims, scope, support, amounts, duration, selection. As short as '
                        'possible: plain terse sentences, no filler, no repetition, nothing that another field '
                        'already says.'),
    'eligibility_description': text('Who can apply: every condition, limit and relaxation, as terse "- " bullets of '
                                    'a few words each. No filler, no repetition.'),
    'application_instructions': text(
        'How to apply, as a short checklist of "- " bullets in submission order, typically 3 to 6. '
        'Each bullet is one meaningful step (register, prepare, get endorsed, submit), written as a plain instruction. '
        'Consolidate: summarise forms by what they cover (eg: "Fill in personal, academic and employment details"), '
        'never list individual fields; name required documents together in one bullet. '
        'Keep only details that would trip up an applicant: page/word limits, formats, signatures, '
        'institutional forwarding, fees, hard-copy submission. '
        'Link the portal and any templates or guidelines with descriptive Markdown links using exact source URLs. '
        'Exclude anything after submission (selection, award, reporting) and the obvious (eg: "click submit"). '
        'Never invent steps or links; if the source only points elsewhere, link there.'),
    'grant_type': enum(c.GrantType.choices),
    'applicant_type': rule('Who applies: one person, a team, or an institution.', optional(enum(c.ApplicantType.choices))),
    'career_stages': rule('Career stages that may apply, as stated or as the stated eligibility defines them '
                          '(eg: "within 5 years of PhD" is postdoc and early_career_researcher).',
                          array(enum(c.CareerStage.choices))),
    'min_qualification': rule('Minimum degree: 0 none, 1 secondary, 2 bachelors, 3 masters, 4 doctorate.',
                              optional({'type': 'integer'})),
    'age_min': rule('Minimum applicant age for eligibility.', optional({'type': 'integer'})),
    'age_max': rule('Maximum applicant age for eligibility, without relaxations. Not a retirement, superannuation '
                    'or project-continuation age.', optional({'type': 'integer'})),
    'max_years_since_phd': rule('Maximum years since the PhD.', optional({'type': 'integer'})),
    'employment_requirement': rule('permanent_position when a regular or permanent post is required; '
                                   'affiliated_with_eligible_host when any affiliation with an eligible host is '
                                   'enough; none when no employment is needed.',
                                   optional(enum(c.EmploymentRequirement.choices))),
    'restricted_to': rule('Only when the call is exclusively for these groups.', array(enum(c.RestrictedTo.choices))),
    'host_institution_types': rule('Institution types that may host the award.',
                                   array(enum(c.HostInstitutionType.choices))),
    'applicant_rule': enum(c.CountryRule.choices),
    'applicant_countries': rule('Nationality or residence required of applicants, with applicant_rule '
                                '(eg: Indian citizens → only, IN).', array(COUNTRY)),
    'work_rule': enum(c.CountryRule.choices),
    'work_countries': rule('Where the funded work or activity happens, with work_rule (eg: host institution in '
                           'India → only, IN; travel to events abroad → except, IN).', array(COUNTRY)),
    'amount_min': rule('Lowest value of a single award.', optional({'type': 'number'})),
    'amount_max': rule('Highest value of a single award ("up to X"). Not the call\'s total budget and not a cap on '
                       'one cost head (those are covered_costs). Plain number: ₹1.5 crore is 15000000, ₹60 lakh is '
                       '6000000.', optional({'type': 'number'})),
    'currency': rule('Currency of the amounts and the application fee.', optional(enum(c.Currency.choices))),
    'amount_period': rule('What the amounts cover.', optional(enum(c.AmountPeriod.choices))),
    'covered_costs': rule('Costs the award pays for.', array(enum(c.CoveredCost.choices))),
    'application_fee': rule('Fee the applicant pays to apply. Not fees the award reimburses.',
                            optional({'type': 'number'})),
    'duration_months': rule('Duration of the award in months.', optional({'type': 'integer'})),
    'application_mode': optional(enum(c.ApplicationMode.choices)),
    'requires_endorsement': rule('True when the application must be endorsed or forwarded by the head of the '
                                 'institution.', optional({'type': 'boolean'})),
}
# Fields evidence-checked against a verbatim quote. Countries are not: sources are curated for India.
UNQUOTED = [*TEXT_FIELDS, 'grant_type', 'categories', 'applicant_rule', 'applicant_countries', 'work_rule', 'work_countries']
QUOTED = [name for name in FIELDS if name not in UNQUOTED]


def schema():
    """The output schema. Categories are classified separately (catalog.categories)."""
    fields = {**FIELDS, 'subjects': rule(
        'All explicitly stated disciplines, eligible subjects and thrust areas for this call. '
        'Use short source phrases; omit the institution general remit. Empty if unspecified.',
        array({'type': 'string'})), 'quotes': rule('Evidence for each fact extracted above.', array({
                  'type': 'object', 'additionalProperties': False, 'required': ['field', 'quote'],
                  'properties': {'field': {'type': 'string', 'enum': QUOTED}, 'quote': {'type': 'string'}}}))}
    return {'type': 'object', 'additionalProperties': False, 'required': list(fields), 'properties': fields}


def unpack(data):
    """Model output → internal shape: each quoted field as {value, quote}, unknown as None, dates timezone-aware."""
    quotes = {}
    for item in data.pop('quotes', []):
        quotes.setdefault(item['field'], item['quote'])
    for name in QUOTED:
        value = None if data[name] == '' else data[name]
        if name in ('starts_at', 'ends_at') and value is not None:
            try:
                date = datetime.fromisoformat(value)
                value = (date if date.tzinfo else date.replace(tzinfo=IST)).isoformat()
            except ValueError:
                value = None
        if name == 'min_qualification' and value not in c.Qualification.values:
            value = None
        data[name] = {'value': value, 'quote': quotes.get(name, '') if value is not None else ''}
    return data


class LLMError(Exception):
    def __init__(self, message, usage=None):
        super().__init__(message)
        self.usage = usage or {}


def response_usage(result, provider):
    if provider == 'gemini':
        usage = result.get('usageMetadata') or {}
        cached = usage.get('cachedContentTokenCount') or 0
        return {
            'input_tokens': (usage.get('promptTokenCount') or 0) - cached,
            'cache_read_tokens': cached, 'cache_write_tokens': 0,
            # Gemini bills thinking as output; retain it in cost/usage reporting.
            'output_tokens': (usage.get('candidatesTokenCount') or 0) + (usage.get('thoughtsTokenCount') or 0),
        }
    usage = result.get('usage') or {}
    cached = ((usage.get('input_tokens_details') or {}).get('cached_tokens') or 0) if provider == 'openai' else 0
    return {
        'input_tokens': (usage.get('input_tokens') or 0) - cached,
        'cache_read_tokens': cached if provider == 'openai' else usage.get('cache_read_input_tokens') or 0,
        'cache_write_tokens': usage.get('cache_creation_input_tokens') or 0,
        'output_tokens': usage.get('output_tokens') or 0,
    }


def prompt_version(prompt, schema):
    """Versions applied results; evidence changes replay cached raw LLM responses."""
    from .evidence import VERSION
    return hashlib.sha256((VERSION + prompt + json.dumps(schema, sort_keys=True)).encode()).hexdigest()[:12]


def _post(url, body, headers):
    """POST JSON with bounded retries on rate limits, server errors and network failures."""
    request = urllib.request.Request(url, data=json.dumps(body).encode(), headers={'Content-Type': 'application/json', **headers})
    for attempt in range(3):
        pace(url)
        retry_headers = None
        try:
            with urllib.request.urlopen(request, timeout=600) as response:
                return json.load(response)
        except urllib.error.HTTPError as e:
            retry_headers = e.headers
            if e.code == 429 or e.code >= 500:
                cooldown(url, retry_delay(attempt, retry_headers))
            if (e.code != 429 and e.code < 500) or attempt == 2:
                raise LLMError(f'HTTP {e.code}: {e.read()[:500].decode(errors="replace")}') from None
        except (urllib.error.URLError, TimeoutError) as e:
            if isinstance(e, TimeoutError) or isinstance(getattr(e, 'reason', None), TimeoutError) or attempt == 2:
                raise LLMError(str(e)) from None
        cooldown(url, retry_delay(attempt, retry_headers))


def _openai(secret, model, prompt, schema, text):
    """Returns (the schema-conformant dict for the text, token usage)."""
    result = _post('https://api.openai.com/v1/responses', {
        'model': model, 'instructions': prompt, 'input': text, 'reasoning': {'effort': 'none'},
        'text': {'format': {'type': 'json_schema', 'name': 'scheme', 'schema': schema, 'strict': True}},
    }, {'Authorization': f'Bearer {secret}'})
    usage = response_usage(result, 'openai')
    if result.get('status') != 'completed':
        raise LLMError(f'{result.get("status")}: {result.get("incomplete_details") or result.get("error")}', usage)
    for item in result['output']:
        for part in item['content'] if item['type'] == 'message' else []:
            if part['type'] == 'refusal':
                raise LLMError(f'Refused: {part["refusal"]}', usage)
            if part['type'] == 'output_text':
                return decode(part['text'], usage)
    raise LLMError('No output text in the response.', usage)


def _anthropic(secret, model, prompt, schema, text):
    """Returns (the schema-conformant dict for the text, token usage)."""
    result = _post('https://api.anthropic.com/v1/messages', {
        # The system prompt is identical across a run's calls, so it is cached and billed at the cache-read rate.
        'model': model, 'max_tokens': 16000,
        'system': [{'type': 'text', 'text': prompt, 'cache_control': {'type': 'ephemeral'}}], 'messages': [{'role': 'user', 'content': text}],
        'output_config': {'format': {'type': 'json_schema', 'schema': schema}},
    }, {'x-api-key': secret, 'anthropic-version': '2026-10-21'})
    usage = response_usage(result, 'anthropic')
    if result.get('stop_reason') != 'end_turn':
        raise LLMError(f'stop_reason {result.get("stop_reason")}: {result.get("stop_details")}', usage)
    for block in result['content']:
        if block['type'] == 'text':
            return decode(block['text'], usage)
    raise LLMError('No output text in the response.', usage)


def _gemini(secret, model, prompt, schema, text):
    """Use the same JSON schema and prompts as the other providers."""
    model = quote(model.removeprefix('models/'), safe='')
    config = {'responseMimeType': 'application/json', 'responseJsonSchema': schema, 'maxOutputTokens': 16000}
    if model.startswith(('gemini-3', 'gemini-4')):
        # Extraction and classification do not need the model's default deep
        # reasoning, which can exhaust the output allowance before producing JSON.
        config['thinkingConfig'] = {'thinkingLevel': 'low'}
    result = _post(f'https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent', {
        'systemInstruction': {'parts': [{'text': prompt}]},
        'contents': [{'role': 'user', 'parts': [{'text': text}]}],
        'generationConfig': config,
    }, {'x-goog-api-key': secret})
    usage = response_usage(result, 'gemini')
    candidates = result.get('candidates') or []
    if not candidates:
        raise LLMError(f'No Gemini candidate: {result.get("promptFeedback")}', usage)
    candidate = candidates[0]
    if candidate.get('finishReason') != 'STOP':
        raise LLMError(f'Gemini finishReason: {candidate.get("finishReason")}', usage)
    output = ''.join(part.get('text', '') for part in candidate.get('content', {}).get('parts', [])
                     if not part.get('thought'))
    if not output:
        raise LLMError('No output text in the Gemini response.', usage)
    return decode(output, usage)


# Bound the entire semantic payload, including schema and prompt. UTF-8 bytes are
# a deliberately conservative token proxy, rather than assuming English chars/token.
MAX_REQUEST_BYTES = 250_000  # Allows audited larger source budgets plus schema, prompt and UTF-8 overhead.
_LOCKS = [Lock() for _ in range(64)]


def decode(text, usage):
    try:
        return json.loads(text), usage
    except json.JSONDecodeError as error:
        error.usage = usage
        raise


def complete(provider, secret, model, prompt, schema, text, *, cache=False, force=False):
    """Cache successful raw responses before any downstream work; retain retry usage."""
    payload = json.dumps([provider, model, prompt, schema, text], ensure_ascii=False, sort_keys=True)
    if len(payload.encode()) > MAX_REQUEST_BYTES:
        raise LLMError(f'LLM request exceeds the {MAX_REQUEST_BYTES:,}-byte input budget.')
    key = hashlib.sha256(payload.encode()).hexdigest()
    # Coalesce identical requests from this process's extraction workers.
    with _LOCKS[int(key[:2], 16) % len(_LOCKS)]:
        if cache:
            from .models import LLMRequest
            if not force:
                saved = LLMRequest.objects.filter(fingerprint=key, output__isnull=False).first()
                if saved:
                    return saved.output, {}
        call = {'openai': _openai, 'anthropic': _anthropic, 'gemini': _gemini}[provider]
        total = {}
        for attempt in range(2):
            try:
                data, usage = call(secret, model, prompt, schema, text)
            except (json.JSONDecodeError, LLMError) as error:
                usage = getattr(error, 'usage', {})
                if cache:
                    LLMRequest.objects.create(fingerprint=key, output=None, usage=usage)
                for name, value in usage.items():
                    total[name] = total.get(name, 0) + value
                if isinstance(error, LLMError):
                    raise
                if attempt:
                    raise LLMError(f'Malformed structured response after retry: {error}') from error
            else:
                if cache:
                    LLMRequest.objects.create(fingerprint=key, output=data, usage=usage)
                for name, value in usage.items():
                    total[name] = total.get(name, 0) + value
                return data, total


def extract(provider, secret, model, prompt, schema, text, **options):
    """Returns (unpacked fields, usage)."""
    data, usage = complete(provider, secret, model, prompt, schema, text, **options)
    return unpack(data), usage
