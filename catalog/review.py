"""Held source evidence uses the normal Scheme draft and publication lifecycle."""
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Exists, F, OuterRef, Q


def pending_extractions():
    from .models import Extraction
    newer = Extraction.objects.filter(scheme_id=OuterRef('scheme_id'), status='applied').filter(
        Q(created_at__gt=OuterRef('created_at')) |
        Q(created_at=OuterRef('created_at'), pk__gt=OuterRef('pk')))
    # A published editorial revision acknowledges evidence that existed when it was saved.
    # Saving a draft, or publishing an older scheduled revision, cannot clear newer holds.
    return (Extraction.objects.filter(status='needs_source', scheme__isnull=False)
            .filter(Q(scheme__live_revision__isnull=True) | Q(created_at__gt=F('scheme__live_revision__created_at')))
            .filter(~Exists(newer)))


def pending_schemes(queryset):
    pending = pending_extractions().filter(scheme_id=OuterRef('pk'))
    return queryset.alias(held_evidence=Exists(pending)).filter(
        Q(held_evidence=True) | Q(source_review_required=True) | Q(has_unpublished_changes=True))


@transaction.atomic
def attach_held(extraction, organization):
    """Give a new held call an editable draft; never overwrite an existing scheme."""
    from .models import Scheme
    from .pipeline import to_model
    output = extraction.output
    slug = output.get('slug')
    if not slug or not output.get('name'):
        raise ValueError('Held extraction has no call identity.')
    scheme = Scheme.objects.select_for_update().filter(slug=slug).first()
    if scheme is None:
        scheme = Scheme(organization=organization, slug=slug, name=output['name'], live=False)
        # Use verified/normalized output, not the raw LLM response. Invalid fields remain
        # unset for the editor; they must pass the normal form validation before publication.
        from .editorial import FIELDS_MANAGED
        for name in FIELDS_MANAGED:
            if name not in output or name in ('categories', 'name'):
                continue
            field = Scheme._meta.get_field(name)
            try:
                value = to_model(name, output[name])
                field.clean(value, scheme)
            except (ValueError, TypeError, ValidationError):
                continue
            setattr(scheme, name, value)
        scheme.save()
        if output.get('categories'):
            scheme.categories.set(to_model('categories', output['categories']))
        # Wagtail permits incomplete drafts; the editor must satisfy normal form
        # validation before publishing. A missing grant type must not hide the call.
        scheme.save_revision(automated=True, clean=False)
    if extraction.scheme_id != scheme.pk:
        extraction.scheme = scheme
        extraction.save(update_fields=['scheme'])
    return scheme


def bulk_review(scheme, action, user, commit=False):
    """Plan, or with `commit` apply, a bulk "approve" or "dismiss" for one scheme.

    Approve publishes the latest draft, taking the source's values for protected fields
    it disagrees with. Dismiss keeps the current values and clears the source-change flag.
    Returns a summary of what happens; raises ValueError with the reason to skip.
    """
    from .editorial import FUNDING
    from .pipeline import to_model
    if commit:
        scheme = type(scheme).objects.select_for_update().get(pk=scheme.pk)
    # Rejected evidence needs per-field correction and full form validation in the editor.
    if scheme.pending_evidence.exists():
        raise ValueError('held source evidence; correct the rejected fields in the editor')
    if scheme.locked and scheme.locked_by_id != user.pk:
        raise ValueError('locked by another editor')
    if action == 'dismiss':
        if not scheme.source_review_required:
            raise ValueError('no source changes to dismiss')
        if scheme.has_unpublished_changes:
            raise ValueError('has an unpublished draft; approve or edit it')
        draft, (_, differences) = scheme, scheme.source_differences()
        summary = f'keep current {", ".join(d[1] for d in differences)}' if differences else 'clear the flag'
    else:
        if not scheme.has_unpublished_changes and not scheme.source_review_required:
            raise ValueError('nothing to approve')
        draft = scheme.get_latest_revision_as_object()
        source, differences = draft.source_differences() if scheme.source_review_required else (None, [])
        accepted = {name for name, *_ in differences}
        if accepted & FUNDING:
            accepted |= FUNDING & source.output.keys()  # Never pair an old amount with a new currency.
        for name in accepted:
            value = to_model(name, source.output[name])
            if name == 'categories':
                draft.categories.set(value)
            else:
                setattr(draft, name, value)
        summary = 'publish the draft' if scheme.has_unpublished_changes else 'publish'
        if differences:
            summary += f', taking source {", ".join(d[1] for d in differences)}'
    draft.source_review_required = False
    try:
        draft.full_clean()
    except ValidationError as e:
        raise ValueError('invalid: ' + '; '.join(f'{k}: {" ".join(v)}' for k, v in e.message_dict.items())) from e
    if commit:
        draft.save_revision(user=user).publish(user=user)
    return summary
