"""Discover calls, extract documented facts and publish validated Wagtail revisions."""

import re

from django.db import transaction
from django.utils import timezone

from . import choices as c, evidence as evidence_check
from .adapters import ADAPTERS
from .models import Category, Extraction, Job, Organization, Scheme


class WithdrawnCall(ValueError):
    pass


@transaction.atomic
def ensure_organization(key):
    meta = ADAPTERS[key].organization
    organization, created = Organization.objects.get_or_create(slug=meta['slug'], defaults=meta)
    if created:
        organization.save_revision().publish()
    return organization


def verify(data, documents, organization=None):
    geography = ({'country': organization.country, 'name': organization.name}
                 if organization and organization.type == c.OrganizationType.SUBNATIONAL_GOVT else None)
    fields, evidence, notes = evidence_check.check(data, documents, geography)
    for rule, countries in [('applicant_rule', 'applicant_countries'), ('work_rule', 'work_countries')]:
        if (fields[rule] == c.CountryRule.ANY) != (not fields[countries]):
            if evidence[countries]['status'] != 'rejected':
                evidence[countries].update(status='rejected', reason='country rule and countries disagree')
            notes.append(f'evidence rejected {countries}: country rule and countries disagree')
    for name in ('amount_min', 'amount_max', 'application_fee'):
        if fields[name] is not None and (not fields['currency'] or (name != 'application_fee' and not fields['amount_period'])):
            evidence[name].update(status='rejected', reason='missing supported currency or amount period')
            notes.append(f'evidence rejected {name}: missing supported currency or amount period')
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
def apply(org, call, docs, fields, evidence, settings, version, raw_output=None):
    """Apply only changed source facts, leaving other editorial corrections intact."""
    scheme = Scheme.objects.select_for_update().filter(slug=call.slug).first()
    # Automated publication must not overwrite a draft, lock, or editorial withdrawal.
    if scheme and (scheme.locked or scheme.has_unpublished_changes or not scheme.live):
        raise ValueError('Scheme is locked, unpublished, or has draft changes; resolve it in Wagtail before scraping.')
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
            output=output, evidence=evidence, raw_output=raw_output or {}, status=c.ExtractionStatus.APPLIED,
            applied_revision=revision or scheme.live_revision).documents.set(docs)
    return 'created' if created else 'updated' if changed else 'unchanged'


def prepare(adapter, call, version):
    """Fetch documents and resolve cached extraction data on the calling thread."""
    scheme = Scheme.objects.filter(slug=call.slug).first()
    last = scheme.extractions.filter(status=c.ExtractionStatus.APPLIED).first() if scheme else None
    docs = list({doc.pk: doc for doc in adapter.documents(call)}.values())
    if any(re.search(r'\bthis scheme is discontinued\b', doc.text, re.I) for doc in docs):
        raise WithdrawnCall('The source explicitly says this scheme is discontinued.')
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
