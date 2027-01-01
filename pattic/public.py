"""What the public site, its API, its MCP tools and the sitemap may show. They all read records through here."""
from django.db.models import Case, CharField, Count, F, Max, Min, Prefetch, Q, Value, When
from django.db.models.functions import Coalesce
from django.utils import timezone

from . import choices as c
from .models import Contributor, Credit, DueDate, KnowledgeItem, LawArea

# A record waits for an editor while it has no kind or its status is "Needs review", even if it was published.
STATUSES = [c.Status.CURRENT, c.Status.AWAITING_ANSWER, c.Status.SUPERSEDED]
# What a page lists until the reader chooses other statuses.
DEFAULT_STATUSES = [c.Status.CURRENT, c.Status.AWAITING_ANSWER]

# Only a record's own page prints the full text, which can be as long as a book. source_values holds another copy of it.
LONG = ('full_text', 'source_values')


def with_status(questions):
    """Readers' questions, each with its `status`, which follows the record that answers it."""
    answered = items().exclude(status=c.Status.AWAITING_ANSWER).order_by().values('pk')
    return questions.annotate(status=Case(
        When(item__in=answered, then=Value(c.QuestionStatus.PUBLISHED)), When(closed=True, then=Value(c.QuestionStatus.CLOSED)),
        When(item__isnull=False, then=Value(c.QuestionStatus.ANSWERING)), default=Value(c.QuestionStatus.NEW), output_field=CharField()))


def contributors():
    return Contributor.objects.filter(live=True, needs_review=False)


def law_areas():
    return LawArea.objects.filter(live=True)


def items():
    return KnowledgeItem.objects.filter(live=True, kind__in=c.Kind.values, status__in=STATUSES).defer(*LONG)


def due_dates(rows):
    """The due dates of rows, each with its record and the record's law area."""
    return DueDate.objects.filter(item__in=rows).select_related('item__law_area').defer(*(f'item__{name}' for name in LONG))


def with_details(rows):
    """rows with what a list row or page prints: the law area, public credits, and the due dates around today."""
    today = timezone.localdate()
    return rows.select_related('law_area').prefetch_related(
        Prefetch('credits', Credit.objects.filter(contributor__in=contributors()).select_related('contributor'),
                 to_attr='public_credits'),
        Prefetch('due_dates', DueDate.objects.order_by('due_on', 'label'), to_attr='all_due_dates'),
    ).annotate(next_due=Min('due_dates__due_on', filter=Q(due_dates__due_on__gte=today)),
               last_due=Max('due_dates__due_on'))


def newest(rows):
    """By KnowledgeItem.shown_date."""
    updated = Case(When(source=c.Source.LIBRARY, then=F('source_updated_at')))
    return rows.annotate(shown_at=Coalesce(updated, *KnowledgeItem.DATES)).order_by(F('shown_at').desc(nulls_last=True), '-pk')


def over_last(rows):
    """The newest first, with the courses and webinars that are over after all others. As KnowledgeItem.over."""
    over = Case(When(kind=c.Kind.COURSE, ends_on__lt=timezone.localdate(), then=Value(1)), default=Value(0))
    return newest(rows).order_by(over, F('shown_at').desc(nulls_last=True), '-pk')


def by_due_date(rows):
    """Next due first; those with only past dates follow, the latest first. rows come from with_details."""
    return rows.order_by(Case(When(next_due=None, then=Value(1)), default=Value(0)), 'next_due', '-last_due', 'title', 'pk')


def with_counts(rows, path, statuses):
    """Law areas or contributors with `count`, the number of public records with these statuses on the given relation."""
    q = Q(**{f'{path}live': True, f'{path}kind__in': c.Kind.values, f'{path}status__in': statuses})
    return rows.annotate(count=Count(path.removesuffix('__') + '__pk', filter=q, distinct=True))
