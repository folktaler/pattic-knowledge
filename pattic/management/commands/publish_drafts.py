from collections import Counter

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from wagtail.models import Revision

from pattic.choices import Kind, Status
from pattic.models import Contributor, KnowledgeItem, PublishRun

NEW, WAITING, CONTRIBUTORS = GROUPS = 'New pages', 'Public pages that take their waiting draft', 'Contributors'
MODELS = {model.__name__: model for model in (KnowledgeItem, Contributor)}
# Publishing sets these and a revision does not hold them, so an undo gives them back.
DATES = ('first_published_at', 'last_published_at')


def held(item, draft):
    """Why this record waits for an editor, or ''. draft is its latest one."""
    if item.locked or item.current_workflow_state or item.latest_revision.user_id:
        return 'an editor is working on it'
    if not item.live and item.first_published_at:
        return 'was taken off the site'
    if item.live and not item.live_revision_id:
        return 'public without a revision to go back to'
    if not draft.kind:
        return 'no kind'
    if item.source_review_required:
        return 'a change in the source to check'
    if draft.status == Status.AWAITING_ANSWER:
        return '' if item.live and item.status == draft.status else 'awaiting an answer'
    # A public page may take a draft that lacks what the page lacks too.
    if draft.kind == Kind.QA and not draft.body and (item.body or not item.live):
        return 'Q&A without a short answer'
    if not draft.summary and (item.summary or not item.live):
        return 'no summary'
    # The page of a public record already has the source it was read from. A new one starts with an editor's look at the note.
    return 'has a note' if draft.review_note and not item.live else ''


class Command(BaseCommand):
    help = ('Publish the drafts of automated filling that are complete, and the contributors it added. Prints the counts and changes '
            'nothing without --apply.')

    def add_arguments(self, parser):
        action = parser.add_mutually_exclusive_group()
        action.add_argument('--apply', action='store_true', help='Publish them, and record the run so that it can be undone.')
        action.add_argument('--undo', type=int, metavar='RUN', help='Put back what this run published. Leaves whatever was published again since.')

    def handle(self, apply, undo, **options):
        with transaction.atomic():
            run = self.undo(undo) if undo is not None else self.publish(apply)
        if run:
            cache.clear()  # Pages kept for anonymous readers.
        if apply and run:
            self.stdout.write(f'Published as run {run.pk}. To undo it: python manage.py publish_drafts --undo {run.pk}')

    def publish(self, apply):
        chosen, holding = self.choose()
        for group in GROUPS:
            kinds = Counter(draft.get_kind_display() for _, draft in chosen[group])
            self.stdout.write(f'{group}: {len(chosen[group]):,}')
            for kind, count in kinds.most_common():
                self.stdout.write(f'  {kind}: {count:,}')
        self.stdout.write(f'Held back: {holding.total():,}')
        for reason, count in holding.most_common():
            self.stdout.write(f'  {reason}: {count:,}')
        if not apply:
            self.stdout.write('Nothing was changed. Add --apply to publish.')
            return None
        if not any(chosen.values()):
            return None
        return PublishRun.objects.create(records=[self.release(*pair) for group in GROUPS for pair in chosen[group]])

    def choose(self):
        chosen, holding = {group: [] for group in GROUPS}, Counter()
        for item in KnowledgeItem.objects.filter(has_unpublished_changes=True).exclude(latest_revision=None).select_for_update(
                of=('self',)).select_related('latest_revision').order_by('pk'):
            draft = item.get_latest_revision_as_object()
            if reason := held(item, draft):
                holding[reason] += 1
            else:
                chosen[WAITING if item.live else NEW].append((item, draft))
        for contributor in Contributor.objects.filter(live=False, needs_review=True, first_published_at=None, locked=False).exclude(
                latest_revision=None).select_for_update().order_by('pk'):
            chosen[CONTRIBUTORS].append((contributor, contributor.get_latest_revision_as_object()))
        return chosen, holding

    def release(self, record, draft):
        before = {'model': type(record).__name__, 'id': record.pk, 'live': record.live_revision_id, 'latest': record.latest_revision_id,
                  **{name: str(getattr(record, name) or '') for name in DATES}}
        if isinstance(draft, KnowledgeItem):
            if draft.status == Status.NEEDS_REVIEW:
                draft.status = Status.CURRENT
            # Automated: the wording stays automated filling's own, so a later reading may replace it.
            revision = draft.save_revision(automated=True, clean=False)
        else:
            draft.needs_review = False
            revision = draft.save_revision(clean=False)
        revision.publish()
        return {**before, 'published': revision.pk}

    def undo(self, number):
        run = PublishRun.objects.select_for_update().filter(pk=number).first()
        if run is None:
            raise CommandError(f'There is no run {number}.')
        if run.undone_at:
            raise CommandError(f'Run {number} was undone on {timezone.localtime(run.undone_at):%d %B %Y at %H:%M}.')
        done = Counter()
        for row in run.records:
            done[self.put_back(row)] += 1
        run.undone_at = timezone.now()
        run.save(update_fields=['undone_at'])
        for result, count in done.items():
            self.stdout.write(f'{result}: {count:,}')
        return run

    @staticmethod
    def put_back(row):
        rows = MODELS[row['model']].objects
        record = rows.select_for_update().filter(pk=row['id']).first()
        earlier = Revision.objects.filter(pk=row['live']).first()
        if record is None or record.live_revision_id != row['published'] or row['live'] and not earlier:
            return 'Left alone, because it was published again, taken off or deleted since'
        latest = record.latest_revision_id
        if earlier:
            earlier.publish()
        else:
            record.unpublish()
        if latest == row['published']:
            draft = Revision.objects.get(pk=row['latest'])
            if not earlier:  # Lists of drafts read the table, which publishing had updated.
                draft.as_object().save()
            Revision.objects.filter(pk=latest).delete()
            rows.filter(pk=record.pk).update(latest_revision=draft)
        # Otherwise a later draft waits on top of the one that was published, and both stay.
        rows.filter(pk=record.pk).update(**{name: row[name] or None for name in DATES})
        return 'Back to the earlier page' if earlier else 'Off the site again'
