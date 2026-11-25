"""Discover calls, extract documented facts and publish validated Wagtail revisions."""

from django.db import transaction
from django.utils import timezone

from . import choices as c, llm
from .adapters import ADAPTERS
from .models import Category, Extraction, Job, Organization, Scheme
from .text import normalize

@transaction.atomic
def ensure_organization(key):
    meta = ADAPTERS[key].organization
    organization, created = Organization.objects.get_or_create(slug=meta['slug'], defaults=meta)
    if created:
        organization.save_revision().publish()
    return organization


def verify(data, text):
    """Unwraps quoted fields, dropping values whose quote is not in the text and combinations the model rejects."""
    source, evidence, notes = normalize(text), {}, []
    for name in llm.QUOTED:
        value, quote = data[name]['value'], data[name]['quote'].strip()
        if value in (None, []):
            pass
        elif quote and normalize(quote) in source:
            evidence[name] = quote
        else:
            notes.append(f'dropped {name}={value!r}: its quote is not in the text')
            value = [] if isinstance(value, list) else None
        data[name] = value
    for rule, countries in [('applicant_rule', 'applicant_countries'), ('work_rule', 'work_countries')]:
        if (data[rule] == c.CountryRule.ANY) != (not data[countries]):
            data[rule], data[countries] = c.CountryRule.ANY, []
    if (data['amount_min'] is not None or data['amount_max'] is not None) and not (data['currency'] and data['amount_period']):
        notes.append('dropped amounts: no currency or period')
        data['amount_min'] = data['amount_max'] = None
    if data['application_fee'] is not None and not data['currency']:
        notes.append('dropped application_fee: no currency')
        data['application_fee'] = None
    return data, evidence, notes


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
def apply(org, call, docs, fields, evidence, settings, version):
    """Apply only changed source facts, leaving other editorial corrections intact."""
    scheme = Scheme.objects.select_for_update().filter(slug=call.slug).first()
    # Automated publication must not overwrite a draft, lock, or editorial withdrawal.
    if scheme and (scheme.locked or scheme.has_unpublished_changes or not scheme.live):
        raise ValueError('Scheme is locked, unpublished, or has draft changes; resolve it in Wagtail before scraping.')
    last = scheme.extractions.first() if scheme else None
    output = {**fields, **call.facts}
    changed = [name for name, value in output.items() if not last or last.output.get(name) != value]
    created = scheme is None
    if created:
        previous = None
        if call.series and call.starts_at:
            previous = Scheme.objects.filter(
                organization=org, slug__startswith=call.series + '-',
                starts_at__lt=call.starts_at).order_by('-starts_at').first()
        scheme = Scheme(organization=org, previous=previous, live=False)
    for name in changed:
        if name == 'tags':
            scheme.tags.set(output[name])
        else:
            setattr(scheme, name, to_model(name, output[name]))
    scheme.last_verified_at = timezone.now()
    revision = None
    if changed:
        # Validate before the initial save too: invalid calls must never become live records.
        if created:
            scheme.full_clean()
            scheme.save()
        revision = scheme.save_revision()
        revision.publish()
    else:
        Scheme.objects.filter(pk=scheme.pk).update(last_verified_at=scheme.last_verified_at)
    # Record new inputs even if the model returned identical fields, so subsequent runs can reuse them.
    if changed or not last or last.prompt_version != version or set(last.documents.all()) != set(docs):
        Extraction.objects.create(
            scheme=scheme, doc_kind=c.DocKind.NEW_CALL, model=settings.model, prompt_version=version,
            output=output, evidence=evidence, status=c.ExtractionStatus.APPLIED,
            applied_revision=revision or scheme.live_revision).documents.set(docs)
    return 'created' if created else 'updated' if changed else 'unchanged'


def prepare(adapter, call, version):
    """Fetch documents and resolve cached extraction data on the calling thread."""
    scheme = Scheme.objects.filter(slug=call.slug).first()
    last = scheme.extractions.first() if scheme else None
    docs = list({doc.pk: doc for doc in (adapter.fetch(url) for url in call.documents)}.values())
    if not docs or not any(doc.text.strip() for doc in docs):
        raise ValueError('Call has no document text.')
    facts = call.facts
    if (last and last.prompt_version == version
            and sorted(d.text for d in docs) == sorted(last.documents.values_list('text', flat=True))
            and all(last.output.get(name) == value for name, value in facts.items())):
        return docs, ({name: value for name, value in last.output.items() if name not in facts}, last.evidence)
    return docs, None


def run(key):
    return ADAPTERS[key](Job.objects.create(adapter=key)).run()
