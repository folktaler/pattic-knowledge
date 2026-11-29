"""Discover calls, extract documented facts and publish validated Wagtail revisions."""

import re

from django.db import transaction
from django.utils import timezone

from . import choices as c, evidence as evidence_check
from .health import SourceError
from .adapters import ADAPTERS
from .countries import COUNTRIES
from .editorial import value as current_value, proposed_value
from .models import Category, Extraction, Job, Organization, Scheme
from .text import within_budget

CODES = {code for code, _ in COUNTRIES}


class WithdrawnCall(ValueError):
    pass


@transaction.atomic
def ensure_organization(key):
    meta = ADAPTERS[key].organization
    organization, created = Organization.objects.get_or_create(slug=meta['slug'], defaults=meta)
    if created:
        organization.save_revision().publish()
    return organization


def verify(data, documents):
    # Before c557530 countries used the quoted-field shape. Rechecking those
    # immutable outputs must preserve their lists, not iterate the wrapper keys.
    data = dict(data)
    data.pop('subjects', None)  # Extraction-only input to categorization.
    for name in ('applicant_countries', 'work_countries'):
        if isinstance(data.get(name), dict):
            data[name] = data[name].get('value') or []
    fields, evidence, notes = evidence_check.check(data, documents)
    for rule, countries in [('applicant_rule', 'applicant_countries'), ('work_rule', 'work_countries')]:
        fields[countries] = list(dict.fromkeys(code.strip().upper() for code in fields[countries] if code.strip().upper() in CODES))
        if not fields[countries]:
            fields[rule] = c.CountryRule.ANY
        elif fields[rule] == c.CountryRule.ANY:
            fields[countries] = []
    if (fields['amount_min'] is not None or fields['amount_max'] is not None) and not fields['amount_period']:
        fields['amount_period'] = c.AmountPeriod.TOTAL
        notes.append('amount period not stated; assuming total')
    for name in ('amount_min', 'amount_max', 'application_fee'):
        if fields[name] is not None and not fields['currency']:
            evidence[name].update(status='rejected', reason='no currency in the sources')
            notes.append(f'evidence rejected {name}: no currency in the sources')
            fields[name] = None
    return fields, evidence, notes


def to_model(name, value):
    """Use the model's own conversions; only relations need special handling."""
    if name == 'categories':
        return list(Category.objects.filter(slug__in=value))
    field = Scheme._meta.get_field(name)
    if value is None and not field.null:
        value = ''
    # DecimalField's float conversion preserves binary rounding artifacts.
    return field.to_python(str(value) if isinstance(value, float) else value)


@transaction.atomic
def apply(org, call, docs, fields, evidence, settings, version, raw_output=None, usage=None):
    """Apply only changed source facts, leaving other editorial corrections intact."""
    scheme = Scheme.objects.select_for_update().filter(slug=call.slug).first()
    # Automated publication must not overwrite a draft, lock, or editorial withdrawal.
    if scheme and (scheme.locked or scheme.has_unpublished_changes or not scheme.live):
        raise SourceError('editorial', 'Scheme is locked, unpublished, or has draft changes; resolve it in Wagtail before scraping.', call.official_url, 'publication')
    last = scheme.extractions.filter(status=c.ExtractionStatus.APPLIED).first() if scheme else None
    output = {**fields, **call.facts}
    if last:
        retained = {name for name, record in evidence.items()
                    if isinstance(record, dict) and record.get('status') == 'rejected'}
        funding = {'amount_min', 'amount_max', 'currency', 'amount_period', 'application_fee'}
        if retained & funding:
            retained |= funding  # Never pair an old amount with a new currency or period.
        for name in retained & last.output.keys() - call.facts.keys():
            output[name] = last.output[name]
            evidence.setdefault(name, {})['retained_previous'] = last.output[name]
    created = scheme is None
    if created:
        previous = None
        if call.series and call.starts_at:
            previous = Scheme.objects.filter(
                organization=org, slug__startswith=call.series + '-',
                starts_at__lt=call.starts_at).order_by('-starts_at').first()
        scheme = Scheme(organization=org, previous=previous, live=False)
    protected = set(scheme.protected_fields)
    changed = [name for name, value in output.items() if name not in protected and
               (created or current_value(scheme, name) != proposed_value(scheme, name, value))]
    source_changed = bool(last and (
        sorted(d.text for d in docs) != sorted(last.documents.values_list('text', flat=True)) or
        any(last.output.get(name) != value for name, value in call.facts.items())))
    needs_review = bool(protected and source_changed) or scheme.source_review_required
    review_changed = needs_review != scheme.source_review_required
    scheme.source_review_required = needs_review
    for name in changed:
        setattr(scheme, name, to_model(name, output[name]))
    scheme.last_verified_at = timezone.now()
    revision = None
    if changed or review_changed:
        # Validate before the initial save too: invalid calls must never become live records.
        if created:
            scheme.full_clean()
            scheme.save()
        revision = scheme.save_revision(automated=True)
        revision.publish()
    else:
        Scheme.objects.filter(pk=scheme.pk).update(last_verified_at=scheme.last_verified_at)
    # Record new inputs even if the model returned identical fields, so subsequent runs can reuse them.
    # API attempts and usage are recorded separately in LLMRequest.
    if (usage or not last or output != last.output or evidence != last.evidence
            or (raw_output is not None and raw_output != last.raw_output)
            or last.prompt_version != version or set(last.documents.all()) != set(docs)):
        Extraction.objects.create(
            scheme=scheme, doc_kind=c.DocKind.NEW_CALL, model=settings.model, prompt_version=version,
            output=output, evidence=evidence, raw_output=raw_output if raw_output is not None else (last.raw_output if last else {}),
            status=c.ExtractionStatus.APPLIED,
            applied_revision=revision or scheme.live_revision, **(usage or {})).documents.set(docs)
    return 'created' if created else 'updated' if changed or review_changed else 'unchanged'


def prepare(adapter, call, version):
    """Fetch documents and resolve cached extraction data on the calling thread."""
    scheme = Scheme.objects.filter(slug=call.slug).first()
    if scheme and (scheme.locked or scheme.has_unpublished_changes or not scheme.live):
        raise SourceError('editorial', 'Scheme is locked, unpublished, or has draft changes; resolve it in Wagtail before scraping.', call.official_url, 'publication')
    last = scheme.extractions.filter(status=c.ExtractionStatus.APPLIED).first() if scheme else None
    docs = list({doc.pk: doc for doc in adapter.documents(call)}.values())
    docs, dropped = within_budget(docs, limit=adapter.context_limit)
    for doc in dropped:
        adapter.job.write(f'{call.slug}: left out {doc.url} ({len(doc.text):,} chars) to stay within the LLM input budget')
    withdrawn = (r'\bthis (?:scheme|program(?:me)?|award|honou?r|fellowship|grant) '
                 r'(?:is discontinued|has been (?:retired|discontinued))\b')
    if any(re.search(withdrawn, doc.text, re.I) for doc in docs):
        raise WithdrawnCall('The source explicitly says this programme is discontinued or retired.')
    if not docs or not any(doc.text.strip() for doc in docs):
        raise SourceError('empty_text', 'Call has no document text.', call.official_url, 'parse')
    facts = call.facts
    if (not adapter.llm_only and last and last.prompt_version == version
            and sorted(d.text for d in docs) == sorted(last.documents.values_list('text', flat=True))
            and all(last.output.get(name) == value for name, value in facts.items())):
        return docs, ({name: value for name, value in last.output.items() if name not in facts}, last.evidence)
    return docs, None


def run(key):
    from .jobs import enqueue, execute_next
    job, _ = enqueue(key)
    result = execute_next(job.pk)
    if result is None:
        job.refresh_from_db()
    return result or job
