from collections import Counter

from django.core.cache import cache
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from wagtail.models import Revision

from pattic.choices import Kind, Status
from pattic.models import Contributor, JobListing, KnowledgeItem, PublishRun

NEW, WAITING, CONTRIBUTORS, JOBS = GROUPS = 'New pages', 'Public pages that take their waiting draft', 'Contributors', 'Jobs'
MODELS = {model.__name__: model for model in (KnowledgeItem, Contributor, JobListing)}
EDITOR = 'an editor is working on it'
LEFT = f'Left alone for now, because {EDITOR}'
# Publishing sets these and a revision does not hold them, so an undo gives them back.
DATES = ('first_published_at', 'last_published_at')


def with_editor(record):
    return bool(record.locked or record.current_workflow_state)


def kept(item):
    """Why an editor decides about this record or job, whatever its draft says, or ''."""
    if with_editor(item) or item.latest_revision.user_id:
        return EDITOR
    # Automated filling drafts on top of what an editor has saved and not published.
    if item.revisions.filter(pk__gt=item.live_revision_id or 0).exclude(user=None).exists():
        return EDITOR
    if not item.live and item.first_published_at:
        return 'was taken off the site'
    if item.live and not item.live_revision_id:
        return 'public without a revision to go back to'
    return ''


def held(item, draft, named=False):
    """Why this record waits for an editor, or ''. draft is its latest one. named: whoever runs the command asked for this record,
    so it goes without a summary, or with a note."""
    if reason := kept(item):
        return reason
    if not draft.kind:
        return 'no kind'
    if item.source_review_required:
        return 'a change in the source to check'
    if draft.status == Status.AWAITING_ANSWER:
        return '' if item.live and item.status == draft.status else 'awaiting an answer'
    # A public page may take a draft that lacks what the page lacks too.
    if draft.kind == Kind.QA and not draft.body and (item.body or not item.live):
        return 'Q&A without a short answer'
    if named:
        return ''
    if not draft.summary and (item.summary or not item.live):
        return 'no summary'
    # The page of a public record already has the source it was read from. A new one starts with an editor's look at the note.
    return 'has a note' if draft.review_note and not item.live else ''


class Command(BaseCommand):
    help = ('Publish the drafts of automated filling that are complete, the contributors it added and the jobs that are open. Prints the counts and changes '
            'nothing without --apply.')

    def add_arguments(self, parser):
        parser.add_argument('--include', nargs='+', action='extend', default=[], metavar='SOURCE_ID',
                            help='Also publish these records, eg: book-5, although they have a note or no summary.')
        action = parser.add_mutually_exclusive_group()
        action.add_argument('--apply', action='store_true', help='Publish them, and record the run so that it can be undone.')
        action.add_argument('--undo', type=int, metavar='RUN', help='Put back what this run published. Leaves whatever was published again since.')

    def handle(self, apply, undo, include, **options):
        if undo is not None and include:
            raise CommandError('--include has no use with --undo, which puts back a whole run.')
        with transaction.atomic():
            run = self.undo(undo) if undo is not None else self.publish(apply, set(include))
        if run:
            cache.clear()  # Pages kept for anonymous readers.
        if apply and run:
            self.stdout.write(f'Published as run {run.pk}. To undo it: python manage.py publish_drafts --undo {run.pk}')

    def publish(self, apply, include):
        chosen, holding = self.choose(include)
        for group in GROUPS:
            kinds = Counter(draft.get_area_display() if group == JOBS else draft.get_kind_display() for _, draft in chosen[group])
            self.stdout.write(f'{group}: {len(chosen[group]):,}')
            for kind, count in kinds.most_common():
                self.stdout.write(f'  {kind}: {count:,}')
        for item, draft in chosen[NEW] + chosen[WAITING]:
            if item.source_id in include:
                self.stdout.write(f'Included: {item.source_id}, {draft.title}')
        self.stdout.write(f'Held back: {holding.total():,}')
        for reason, count in holding.most_common():
            self.stdout.write(f'  {reason}: {count:,}')
        if not apply:
            self.stdout.write('Nothing was changed. Add --apply to publish.')
            return None
        if not any(chosen.values()):
            return None
        return PublishRun.objects.create(records=[self.release(*pair) for group in GROUPS for pair in chosen[group]])

    def choose(self, include):
        chosen, holding, left = {group: [] for group in GROUPS}, Counter(), {name: 'no draft with this source ID' for name in include}
        for item in KnowledgeItem.objects.filter(has_unpublished_changes=True).exclude(latest_revision=None).select_for_update(
                of=('self',)).select_related('latest_revision').order_by('pk'):
            draft = item.get_latest_revision_as_object()
            reason = held(item, draft, item.source_id in include)
            if item.source_id in include:
                left[item.source_id] = reason
            if reason:
                holding[reason] += 1
            else:
                chosen[WAITING if item.live else NEW].append((item, draft))
        if left := {name: reason for name, reason in left.items() if reason}:
            raise CommandError(f'Nothing was changed. Cannot include {"; ".join(f"{name}: {reason}" for name, reason in sorted(left.items()))}.')
        for contributor in Contributor.objects.filter(live=False, needs_review=True, first_published_at=None).exclude(
                latest_revision=None).select_for_update(of=('self',)).select_related('latest_revision').order_by('pk'):
            if with_editor(contributor) or contributor.latest_revision.user_id:
                holding[EDITOR] += 1
            else:
                chosen[CONTRIBUTORS].append((contributor, contributor.get_latest_revision_as_object()))
        # The feed owns a job, so there is nothing else to check. One that is over is left as it is.
        for job in JobListing.objects.filter(Q(closes_at=None) | Q(closes_at__gt=timezone.now()), has_unpublished_changes=True, left_feed_at=None).exclude(
                latest_revision=None).select_for_update(of=('self',)).select_related('latest_revision').order_by('pk'):
            if reason := kept(job):
                holding[reason] += 1
            else:
                chosen[JOBS].append((job, job.get_latest_revision_as_object()))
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
            if isinstance(draft, Contributor):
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
        # The later run published on top of this one. Undone first, it gives back the pages that this one then takes back.
        ours = {(row['model'], row['id']) for row in run.records}
        for later in PublishRun.objects.filter(pk__gt=number, undone_at=None).order_by('-pk'):
            if ours & {(row['model'], row['id']) for row in later.records}:
                raise CommandError(f'Undo run {later.pk} first: it published some of the same records after run {number}. Nothing was changed.')
        done = Counter()
        for row in run.records:
            done[self.put_back(row)] += 1
        for result, count in done.items():
            self.stdout.write(f'{result}: {count:,}')
        if done[LEFT]:
            self.stdout.write(f'Run {number} can be undone again once the editor has finished.')
        else:
            run.undone_at = timezone.now()
            run.save(update_fields=['undone_at'])
        return run

    @staticmethod
    def put_back(row):
        rows = MODELS[row['model']].objects
        record = rows.select_for_update().filter(pk=row['id']).first()
        earlier = Revision.objects.filter(pk=row['live']).first()
        if record is None or record.live_revision_id != row['published'] or row['live'] and not earlier:
            return 'Left alone, because it was published again, taken off or deleted since'
        if with_editor(record):  # Publishing would end the editor's request for review.
            return LEFT
        latest, draft = record.latest_revision_id, Revision.objects.filter(pk=row['latest']).first()
        flags = {'source_review_required': record.source_review_required} if isinstance(record, KnowledgeItem) else {}
        if earlier:
            earlier.publish()
        else:
            record.unpublish()
        if latest == row['published'] and draft:  # Without its draft the published wording stays, as the draft.
            if not earlier:  # Lists of drafts read the table, which publishing had updated.
                draft.as_object().save()
            Revision.objects.filter(pk=latest).delete()
            rows.filter(pk=record.pk).update(latest_revision=draft)
        elif latest == row['published'] and not earlier and not isinstance(record, JobListing):  # A person has to look at it again, as release() no longer asks for.
            name, value = ('status', Status.NEEDS_REVIEW) if flags else ('needs_review', True)
            published = Revision.objects.get(pk=latest)
            Revision.objects.filter(pk=latest).update(content={**published.content, name: value})
            rows.filter(pk=record.pk).update(**{name: value})
        elif not earlier and flags:  # A later draft waits on top of the one that was published. Both stay, and the lists show the later one.
            record.get_latest_revision_as_object().save(update_fields=['kind', 'title', 'status', 'law_area'])
        # What the source has changed since is still to check.
        rows.filter(pk=record.pk).update(**flags, **{name: row[name] or None for name in DATES})
        return 'Back to the earlier page' if earlier else 'Off the site again'
