"""Structured extraction of Scheme fields from document text with OpenAI (Responses API) or Anthropic (Messages API).

Field rules live in the schema's descriptions, next to the fields; the prompt in Settings → System holds the
general instructions.
"""
import hashlib
import json
import urllib.error
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

from . import choices as c
from .http import cooldown, pace, retry_delay

PROVIDERS = [('openai', 'OpenAI'), ('anthropic', 'Anthropic')]

DEFAULT_PROMPT = '''You extract structured data about one research funding call from the official text of the funder's page.
The text may be noisy (menus, FAQs, forms). Use only what it states about this call, and capture everything it states that fits a field.

- Unknown is not "no": when the text does not state something, return null, an empty list or an empty string. Never guess or use outside knowledge.
- Never derive values: no stipend × duration, no age from "years since PhD", no currency conversion.
- For every fact you extract, add one {field, quote} to quotes: a short excerpt copied verbatim from the text that supports it.
- Description, eligibility and application instructions are Markdown in your own words: paragraphs separated by a blank line, list items starting with "- ", descriptive links as [label](source URL), no HTML. The excerpt is plain text. Never comment on the source text or what it lacks.
- Application instructions are an actionable checklist in submission order. Be concise by removing filler, never by omitting required steps, named documents, limits or links. Include the exact source URLs beside the relevant portal, template, form or guidance name as descriptive Markdown links. Use only supplied URLs and source-stated requirements; never invent steps or links.'''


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
        'A self-contained application checklist: terse, specific "- " bullets in submission order, one action per bullet. '
        'Include registration/login and the submission portal URL; exact scheme/menu selection if stated; '
        'profile details; named online fields and their character/word/item limits; every required document '
        'and its direct template/download URL; file formats, sizes and page limits; signatures, institutional '
        'endorsement/forwarding, fees, submission stages and final submission actions, wherever stated. '
        'Attach descriptive Markdown links using exact source URLs to the relevant named action or document, not a generic "see website" bullet. '
        'Read application instructions, document lists and relevant FAQs together. Distinguish application '
        'requirements from post-award duties: EXCLUDE progress reports, reimbursements, instalment releases, '
        'utilization certificates and project closure. Preserve every actionable application detail; no arbitrary '
        'word or bullet limit. Do not invent steps, deadlines or URLs. If the source only links to detailed '
        'instructions, include that precise link without guessing its contents.'),
    'grant_type': enum(c.GrantType.choices),
    'tags': rule('Up to 8 short lowercase themes, eg: artificial intelligence, quantum, climate, renewable energy, '
                 'medical devices. Prefer the existing tags listed in the input.', array({'type': 'string'})),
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
UNQUOTED = [*TEXT_FIELDS, 'grant_type', 'tags', 'categories', 'applicant_rule', 'applicant_countries', 'work_rule', 'work_countries']
QUOTED = [name for name in FIELDS if name not in UNQUOTED]


def schema(categories):
    """The output schema. categories: slugs of the Category rows the model chooses from."""
    fields = {**FIELDS, 'categories': rule('Subject fields the call funds; a broad field when it funds all of it.',
                                           array({'type': 'string', 'enum': categories})),
              'quotes': rule('Evidence for each fact extracted above.', array({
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
    pass


def prompt_version(prompt, schema):
    """Changes with prompts, schemas or evidence checks, so cached extractions are redone."""
    from .evidence import VERSION
    from .text import VERSION as TEXT_VERSION
    return hashlib.sha256((VERSION + TEXT_VERSION + prompt + json.dumps(schema, sort_keys=True)).encode()).hexdigest()[:12]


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
            if attempt == 2:
                raise LLMError(str(e)) from None
        cooldown(url, retry_delay(attempt, retry_headers))


def _openai(secret, model, prompt, schema, text):
    """Returns (the schema-conformant dict for the text, token usage)."""
    result = _post('https://api.openai.com/v1/responses', {
        'model': model, 'instructions': prompt, 'input': text, 'reasoning': {'effort': 'none'},
        'text': {'format': {'type': 'json_schema', 'name': 'scheme', 'schema': schema, 'strict': True}},
    }, {'Authorization': f'Bearer {secret}'})
    if result.get('status') != 'completed':
        raise LLMError(f'{result.get("status")}: {result.get("incomplete_details") or result.get("error")}')
    for item in result['output']:
        for part in item['content'] if item['type'] == 'message' else []:
            if part['type'] == 'refusal':
                raise LLMError(f'Refused: {part["refusal"]}')
            if part['type'] == 'output_text':
                return json.loads(part['text']), result.get('usage') or {}
    raise LLMError('No output text in the response.')


def _anthropic(secret, model, prompt, schema, text):
    """Returns (the schema-conformant dict for the text, token usage)."""
    result = _post('https://api.anthropic.com/v1/messages', {
        'model': model, 'max_tokens': 16000, 'system': prompt, 'messages': [{'role': 'user', 'content': text}],
        'output_config': {'format': {'type': 'json_schema', 'schema': schema}},
    }, {'x-api-key': secret, 'anthropic-version': '2026-10-21'})
    if result.get('stop_reason') != 'end_turn':
        raise LLMError(f'stop_reason {result.get("stop_reason")}: {result.get("stop_details")}')
    for block in result['content']:
        if block['type'] == 'text':
            return json.loads(block['text']), result.get('usage') or {}
    raise LLMError('No output text in the response.')


def extract(provider, secret, model, prompt, schema, text):
    call = {'openai': _openai, 'anthropic': _anthropic}[provider]
    for attempt in range(2):
        try:
            data, usage = call(secret, model, prompt, schema, text)
            return unpack(data), usage
        except json.JSONDecodeError as error:
            if attempt:
                raise LLMError(f'Malformed structured response after retry: {error}') from error
