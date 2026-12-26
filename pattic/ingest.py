"""Turn source items into drafts: LLM step, evidence check, unpublished revision. Nothing here publishes."""
import hashlib
import json
import re
from collections import Counter

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.text import slugify

from catalog import llm
from catalog.evidence import canonical

from . import extract, privacy, questions
from .choices import NO_KIND, ContributorKind, Kind, Outcome, Source, Status
from .evidence import Checker, passage
from .models import Contributor, Credit, DueDate, JobListing, KnowledgeItem, LawArea, SourceRecord, value
from .sources.base import Item
from .sources.jobs import JOB

# Forum accounts that never get a credit: the one that relays anonymous questions, and the software's own.
UNCREDITED = {privacy.RELAY, 'system', 'discobot'}
UNTITLED = 'Anonymous question'
PUBLISHER = 'PATTIC'  # Credited for a library page or newsletter that names no author.
# The publisher again: "Source: Library, ...".
OWN_NAMES = {'library', 'team pattic', 'pattic team', 'the pattic team', 'pattic library', 'pattic forum', 'pattic newsletter'}
HONORIFICS = {'adv', 'ca', 'cs', 'dr', 'mr', 'mrs', 'ms', 'prof', 'shri', 'smt'}
# What the model words or chooses. It stays as it is while the source's own text does.
WORDING = {'title', 'summary', 'question', 'body', 'law_area', 'sections_cited', 'applies_to', 'portal'}
ANSWERED = {'credits', 'answered_at'}  # Whose posts are behind the wording, and when: they stay or go with it.
ABOUT_WORDING = ('title to check', 'credit to check', 'a reply is not credited')  # Notes that stay with it too.
TITLE_LENGTH = 90  # Of a question.
COMPANY_FORMS = {'inc', 'limited', 'llp', 'ltd', 'private', 'pvt'}


class Locked(Exception):
    """An editor has locked the record or sent it for review."""


def fingerprint(item):
    """Changes with anything the draft is made from, and with the source's own update time."""
    return hashlib.sha256(json.dumps(
        [item.updated_at, item.title, item.source_url, item.published_at, item.category, item.tags, item.text, item.kind,
         item.options, item.review, item.data], default=str).encode()).hexdigest()


def name_key(name):
    """Compares names without case, punctuation, a title such as CA or Dr, or a company form such as LLP."""
    words = canonical(name.replace('_', ' ').replace('.', ' ')).split()
    while len(words) > 1 and words[0] in HONORIFICS:
        words.pop(0)
    while len(words) > 1 and words[-1] in COMPANY_FORMS:
        words.pop()
    return ' '.join(words)


def known_contributor(name):
    key = name_key(name)
    return next((known for known in Contributor.objects.order_by('pk')
                 if key in {name_key(each) for each in [known.name, *known.aliases]}), None)


def contributor(name, kind, username='', notes=None):
    """The contributor with this forum account or name. One that is not in the list yet is added unpublished, for an
    editor to check. Two members can show the same name, so a match on a member's name alone adds a note."""
    if username:
        for known in Contributor.objects.order_by('pk'):
            if username.casefold() in {alias.casefold() for alias in known.aliases}:
                return known
    if not username and name_key(name) in OWN_NAMES:
        name, kind = PUBLISHER, ContributorKind.ORGANISATION
    if known := known_contributor(name):
        if username:
            notes.append(f'credit to check: forum account {username} matched {known.name} by display name only')
        return known
    slug = unique_slug(Contributor, '-'.join(re.findall(r'[a-z0-9]+', slugify(name))) or 'contributor', 100)
    added = Contributor(name=name[:255], aliases=[username] if username else [], kind=kind, slug=slug, needs_review=True, live=False)
    added.full_clean()
    added.save()
    added.save_revision()
    return added


def unique_slug(model, slug, length):
    slug, base, number = slug[:length].strip('-'), slug, 1
    while model.objects.filter(slug=slug).exists():
        number += 1
        slug = f'{base[:length - len(str(number)) - 1].strip("-")}-{number}'
    return slug


def authors(item, credits, found):
    """Whoever is credited for the item, or else the publisher. Nobody is credited for a forum post without an answer, or
    while an editor has to check the names that the model found and the evidence did not support."""
    if credits or found or item.source not in (Source.LIBRARY, Source.NEWSLETTER):
        return credits
    return [contributor(PUBLISHER, ContributorKind.ORGANISATION)]


def spaced(markdown):
    """With an empty line between a paragraph and the list under it: without one the site prints a single paragraph."""
    return re.sub(r'^(?![ \t]|[-*+][ \t]|\d{1,2}\.[ \t])(.*\S.*)\n(?=(?:[-*+]|\d{1,2}\.)[ \t])', r'\1\n\n', markdown, flags=re.M)


def source_text(item):
    """What the model reads and what its facts are checked against."""
    return '\n\n'.join(part for part in (item.title, item.category, item.text) if part)


class Ingest:
    def __init__(self, adapter, *, force=False):
        self.adapter, self.force = adapter, force
        self.counts, self.usage = Counter(), Counter()
        self.notes, self.review = [], []  # (source ID, title, note), to print at the end.

    def ask(self, model, prompt, schema, content, spent):
        data, usage = None, {}
        try:
            data, usage = extract.ask(settings, model, prompt, schema, content)
        except llm.LLMError as error:
            usage = error.usage
            raise
        finally:
            self.counts['LLM calls' if data is None or usage else 'LLM answers reused'] += 1
            self.usage.update(usage)
            spent.append({'model': model, **usage})
        return data

    def unchanged(self, item):
        record = SourceRecord.objects.filter(source=item.source, source_id=item.source_id).first()
        return not self.force and record is not None and record.fingerprint == fingerprint(item)

    def process(self, item):
        """Returns whether the item was new or changed."""
        if self.unchanged(item):
            self.counts['unchanged'] += 1
            return False
        if item.kind == JOB and closed(item) and not JobListing.objects.filter(source_id=item.source_id).exists():
            self.counts['closing date passed'] += 1
            return False
        handler = self.job if item.kind == JOB else self.faq if item.kind == Kind.QA and item.html else \
            self.calendar if item.kind == Kind.DEADLINE else self.single
        try:
            handler(item)
        except Locked:
            # Not recorded, so the next run tries again.
            self.counts['locked by an editor'] += 1
        return True

    def finish(self, item, outcome, spent, checker=None, reason='', notes=()):
        notes = [*(checker.notes if checker else []), *notes]
        SourceRecord.objects.update_or_create(source=item.source, source_id=item.source_id, defaults={
            'title': item.title, 'source_url': item.source_url, 'source_updated_at': item.updated_at,
            'fingerprint': fingerprint(item), 'outcome': outcome, 'reason': reason, 'notes': notes,
            'evidence': checker.evidence if checker else {}, 'usage': spent})
        self.counts[Outcome(outcome).label.lower()] += 1
        self.notes += [(item.source_id, item.title, note) for note in notes]
        if outcome == Outcome.REVIEW:
            self.review.append((item.source_id, item.title, reason))

    # Knowledge records

    def single(self, item):
        """One source item, one record."""
        spent, kind, reason = [], item.kind, item.review
        if item.options:
            answer = self.ask(settings.PATTIC_CLASSIFY_MODEL, extract.CLASSIFY, extract.classify_schema(item.options),
                              f'Kinds: {", ".join(item.options)}\n\n{source_text(item)}', spent)
            kind, reason = (answer['kind'], '') if answer['kind'] != NO_KIND else ('', answer['reason'])
        self.draft(item, kind, spent, reason=reason)

    def draft(self, item, kind, spent, reason='', credits=(), found=()):
        """credits and found: the contributors of the whole page, checked and as the model gave them."""
        areas = list(LawArea.objects.all())
        text = source_text(item)
        checker = Checker(text)
        anonymous = privacy.is_anonymous(item)
        prompt, schema = ((extract.ANONYMOUS, extract.anonymous_schema(areas, kind)) if anonymous else
                          (extract.EXTRACT, extract.extract_schema(areas, kind)))
        answer = self.ask(settings.PATTIC_EXTRACT_MODEL, prompt, schema, f'Kind: {kind or "not known"}\n\n{text}', spent)
        fallback, identity, askers = item.title, None, set()
        if anonymous:
            identity = privacy.Identity(item, answer['identifying'])
            fallback = self.anonymise(answer, item, identity, checker)
            # The member who asked may join the topic later under their own name; crediting them would name them.
            askers = {post.username for post in item.posts.values() if identity.named_in(post.author)}
        posts = self.used_posts(item, kind, answer['posts'], checker)
        # A forum answer is credited to whoever replied, not to names within the reply. A record nobody has placed yet
        # is credited to nobody: its posts may be greetings.
        named = [] if not kind or (item.posts and kind == Kind.QA) else checker.contributors(answer['contributors'])
        waiting = bool(item.posts) and kind == Kind.QA and not posts
        values = {
            'kind': kind, 'title': checker.prose('title', answer['title'])[:500] or fallback,
            'summary': checker.prose('summary', answer['summary']),
            'question': checker.prose('question', answer['question']) if kind == Kind.QA else '',
            'body': spaced(checker.prose('short answer', answer['short_answer'], markdown=True)) if kind == Kind.QA and not waiting else '',
            'sections_cited': checker.sections(answer['sections']),
            'law_area': next((area for area in areas if area.slug == answer['law_area']), None),
            'status': Status.AWAITING_ANSWER if waiting else Status.NEEDS_REVIEW,
            'source_url': item.source_url, 'published_at': item.published_at,
            'asked_at': item.asked_at if kind == Kind.QA else None,
            'answered_at': (item.answered_at or max((post.created_at for post in posts), default=None))
            if kind == Kind.QA else None}
        if any(post.username in askers for post in posts):
            checker.notes.append('a reply is not credited: its author could be the member who asked')
        if kind == Kind.QA and values['title'] != UNTITLED and not (values['title'].endswith('?') and len(values['title']) <= TITLE_LENGTH):
            checker.notes.append(f'title to check: it should be one question of up to {TITLE_LENGTH} characters')
        checker.evidence['posts'] = answer['posts']
        if identity:
            checker.evidence['identifying'] = identity.types()
            checker.notes, reason = [identity.redact(note) for note in checker.notes], identity.redact(reason)
        with transaction.atomic():
            unsure = []
            people = {post.username: post.author for post in posts if kind and post.username not in UNCREDITED | askers}
            values['credits'] = [*(contributor(name, ContributorKind.PERSON, username, unsure) for username, name in people.items()),
                                 *(contributor(entry['name'], entry['kind']) for entry in [*credits, *named])]
            if kind:
                values['credits'] = authors(item, values['credits'], [*found, *answer['contributors']])
            checker.notes += [identity.redact(note) for note in unsure] if identity else unsure

            def identifies(record):
                """Whether an earlier reading's draft names the asker, as this one now knows."""
                return any(map(identity.named_in, [record.title, record.summary, record.question, record.body, *record.sections_cited])) or any(
                    {name.casefold() for name in askers} & {alias.casefold() for alias in credit.contributor.aliases} or identity.named_in(credit.contributor.name) for credit in record.credits.all())
            self.save(item, item.source_id, values, [*([reason] if reason else []), *checker.notes], [text], checker.refused,
                      identifies if identity else None)
            self.flag_missing(item, [item.source_id])  # What an earlier reading had split it into.
            self.finish(item, Outcome.DRAFTED if kind else Outcome.REVIEW, spent, checker, reason)

    @staticmethod
    def anonymise(answer, item, identity, checker):
        """Empty whatever still identifies the asker. Returns the title to use if the drafted one is refused."""
        for name in ('title', 'summary', 'question', 'short_answer'):
            if identity.named_in(answer.get(name, '')):
                checker.notes.append(f'{name.replace("_", " ")} refused: it could identify the member who asked')
                checker.refused.append((name.replace('_', ' '), answer[name]))
                answer[name] = ''
        for name, field in (('sections', 'section'), ('contributors', 'name')):
            checker.refused += [(field, entry[field].strip()) for entry in answer[name] if identity.named_in(entry[field])]
            answer[name] = [entry for entry in answer[name] if not identity.named_in(entry[field])]
        return UNTITLED if identity.named_in(item.title) else item.title

    @staticmethod
    def used_posts(item, kind, numbers, checker):
        """The posts behind the summary and the short answer, in order. An accepted answer always counts."""
        for number in set(numbers) - set(item.posts):
            checker.reject('post', number, 'no post with this number')
        return [post for number, post in sorted(item.posts.items())
                if number in numbers or (kind == Kind.QA and post.accepted)]

    def faq(self, page):
        """A library FAQ page: one record for each question, linked to its heading."""
        spent = []
        text, headings = questions.cut(page.html, page.source_url, self.adapter.markdown)
        checker = Checker(source_text(page))
        answer = self.ask(settings.PATTIC_CLASSIFY_MODEL, extract.SPLIT, extract.SPLIT_SCHEMA,
                          f'Book: {page.category}\nPage: {page.title}\n\n{text}', spent)
        found = sorted(set(answer['questions']) & set(headings))
        if not found:
            return self.draft(page, '', spent, reason='No questions were found on this FAQ page.')
        credits = checker.contributors(answer['contributors'])
        kept, locked = [], False
        for number in found:
            heading = headings[number]
            question = Item(
                source=page.source, source_id=f'{page.source_id}#{heading.anchor}', kind=Kind.QA,
                title=questions.without_number(heading.title), source_url=questions.link(page.source_url, heading.anchor),
                updated_at=page.updated_at, published_at=page.published_at, category=f'{page.category}\n{page.title}',
                text=questions.section(headings, number, set(found)), data={'credits': credits})
            kept.append(question.source_id)
            if self.unchanged(question):
                self.counts['unchanged'] += 1
                continue
            try:
                self.draft(question, Kind.QA, [], credits=credits, found=answer['contributors'])
            except Locked:
                self.counts['locked by an editor'] += 1
                locked = True
        numbered = {number for number, heading in headings.items() if questions.QUESTION.match(heading.title)}
        with transaction.atomic():
            self.flag_missing(page, kept)
            if locked:  # The page is read again next time.
                return
            self.finish(page, Outcome.SPLIT, spent, checker, reason=f'{len(found)} questions', notes=[
                f'numbered heading not read as a question: {headings[number].title}' for number in sorted(numbered - set(found))])

    def calendar(self, item):
        """A compliance calendar: one record for each filing, with all its dates."""
        spent, areas, locked = [], list(LawArea.objects.all()), False
        text = source_text(item)
        checker = Checker(text)
        # A filing is known by its name, so the last reading's names keep its record when the page is read again.
        last = SourceRecord.objects.filter(source=item.source, source_id=item.source_id).first()
        names = '\n'.join(name for name, found in last.evidence.get('due_dates', {}).items()
                          if any(entry['status'] != 'rejected' for entry in found)) if last else ''
        answer = self.ask(settings.PATTIC_EXTRACT_MODEL, extract.DEADLINES, extract.deadlines_schema(areas),
                          f'{text}\n\nNames used before:\n{names}' if names else text, spent)
        credits = checker.contributors(answer['contributors'])
        with transaction.atomic():
            credits = authors(item, [contributor(entry['name'], entry['kind']) for entry in credits], answer['contributors'])
            kept = set()
            for filing in answer['filings']:
                before, refused, name = len(checker.notes), len(checker.refused), filing['name'].strip()
                due_dates = checker.due_dates(name, filing['due_dates'])
                source_id = f'{item.source_id}#{slugify(name)}'[:255]
                if not due_dates or source_id in kept:
                    checker.reject('filing', name, 'listed twice' if source_id in kept else 'no date left')
                    continue
                values = {
                    'kind': Kind.DEADLINE, 'title': checker.prose('title', filing['title'])[:500] or name,
                    'summary': checker.prose('summary', filing['summary']),
                    'law_area': next((area for area in areas if area.slug == filing['law_area']), None),
                    'sections_cited': checker.sections(filing['sections'], name), 'status': Status.NEEDS_REVIEW,
                    'applies_to': checker.quoted('applies_to', filing['applies_to'], filing['applies_to_quote']),
                    'portal': checker.portal(filing['portal'])[:500], 'due_dates': due_dates, 'credits': credits,
                    'source_url': item.source_url, 'published_at': item.published_at}
                kept.add(source_id)
                try:
                    # The page, or what it says of this filing: a change to another filing is no change to this one.
                    stated = [[due for due, _ in due_dates], filing['applies_to_quote'], values['portal'], values['sections_cited'],
                              passage(name, [each['name'].strip() for each in answer['filings']], text)]
                    self.save(item, source_id, values, checker.notes[before:], [text, str(stated)], checker.refused[refused:])
                except Locked:
                    self.counts['locked by an editor'] += 1
                    locked = True
            if not kept:
                raise ValueError('No filing with a date was found on the calendar.')
            self.flag_missing(item, kept)
            if not locked:  # Otherwise the page is read again next time.
                self.finish(item, Outcome.SPLIT, spent, checker, reason=f'{len(kept)} filings')

    def flag_missing(self, item, kept):
        """Records from an earlier reading that the page no longer yields wait for an editor's decision."""
        for record in KnowledgeItem.objects.filter(
                Q(source_id=item.source_id) | Q(source_id__startswith=f'{item.source_id}#'), source=item.source).exclude(source_id__in=kept):
            if not record.source_values.get('missing'):  # Once: an editor may have decided to keep it.
                KnowledgeItem.objects.filter(pk=record.pk).update(
                    source_review_required=True, source_values={**record.source_values, 'missing': True})
                self.counts['no longer on the page'] += 1

    @staticmethod
    def outdated(values, last, refused):
        """Whether the last wording holds something that this reading refused, or lacks a summary or an answer that it has."""
        names = {'body' if name == 'short answer' else name for name, _ in refused} & WORDING
        sections = {value for name, value in refused if name == 'section'}
        return (any(last.get(name) and last[name] != values.get(name) for name in names) or
                bool(sections & set(last.get('sections_cited') or [])) or
                any(values.get(name) and not last.get(name) for name in ('summary', 'body')))

    def save(self, item, source_id, values, notes, texts, refused=(), identifies=None):
        """Write a draft on top of the latest one, leaving protected fields alone. While one of the texts the record is made
        from is the same, its wording stays too, with its credits, unless the run is forced: a new prompt or law area is no
        news from the source. A refusal always wins, though: then the whole of the new reading replaces the last one."""
        note, texts = '\n'.join(notes), [hashlib.sha256(text.encode()).hexdigest() for text in texts]
        values = {**values, 'credits': list(dict.fromkeys(values['credits']))}
        existing = KnowledgeItem.objects.select_for_update().filter(source=item.source, source_id=source_id).first()
        if existing is None:
            record = KnowledgeItem(source=item.source, source_id=source_id, live=False, review_note=note,
                                   source_updated_at=item.updated_at)
            for name, new in values.items():
                assign(record, name, new)
                record.source_values[name] = plain(value(record, name))
            record.source_values['texts'] = texts
            try:
                record.clean()
            except ValidationError:  # No Latin letters in the title.
                record.slug = slugify(f'{item.source}-{source_id}').replace('_', '-')
            record.slug = unique_slug(KnowledgeItem, record.slug, 200)
            record.full_clean(exclude=['kind'])
            record.save()
            record.save_revision(automated=True, clean=False)
            self.counts['records created'] += 1
            return record
        if existing.locked or existing.current_workflow_state:
            raise Locked
        record = existing.get_latest_revision_as_object()
        candidate, last = KnowledgeItem(), existing.source_values
        if (not self.force and set(texts) & set(last.get('texts', [])) and all(last.get(name) == values[name] for name in ('kind', 'status'))
                and not self.outdated(values, last, refused) and not (identifies and identifies(record))):
            values = {name: new for name, new in values.items() if name not in WORDING or not last.get(name)}
            if texts[0] in last['texts']:  # A changed page can name another author.
                values = {name: new for name, new in values.items() if name not in ANSWERED or name not in last}
                note = '\n'.join([line for line in notes if not line.startswith(ABOUT_WORDING)] +
                                 [line for line in record.review_note.splitlines() if line.startswith(ABOUT_WORDING)])
        # Without protected fields, a flag can only mean that the source had dropped this record, and here it is again.
        review, seen, changed = existing.source_review_required and bool(record.protected_fields), {}, False
        for name, new in values.items():
            assign(candidate, name, new)
            seen[name] = plain(value(candidate, name))
            if value(candidate, name) == value(record, name):
                continue
            if name in record.protected_fields:
                # An editor's wording always differs from the source's. Only a new value there is news.
                # A field that an earlier reading did not have yet counts as empty.
                review = review or (seen[name] or None) != (last.get(name) or None)
                continue
            assign(record, name, new)
            changed = True
        if changed or record.review_note != note:
            record.review_note, record.source_updated_at = note, item.updated_at
            record.full_clean(exclude=['kind'])
            record.save_revision(automated=True, clean=False)
            self.counts['records updated'] += 1
        KnowledgeItem.objects.filter(pk=record.pk).update(
            source_review_required=review, source_values={**last, **seen, 'texts': texts, 'missing': False})
        return record

    # Jobs

    def job(self, item):
        spent, reason = [], ''
        existing = JobListing.objects.filter(source_id=item.source_id).first()
        feed = {**item.data, 'title': item.title, 'source_url': item.source_url, 'published_at': item.published_at,
                'source_updated_at': item.updated_at}
        checker, area = Checker(source_text(item)), existing.area if existing else ''
        if not existing:  # Once listed, the area is the editor's.
            answer = self.ask(settings.PATTIC_CLASSIFY_MODEL, extract.RELEVANCE, extract.RELEVANCE_SCHEMA, source_text(item), spent)
            area = answer['area']
            checker.evidence['area'] = answer
            if area and not checker.has(answer['quote']):
                checker.reject('area', area, f'quote not found in the source: {answer["quote"]!r}')
                area, reason = '', 'It may be a finance job, but the quote given for that is not in the advert.'
        if existing and existing.closes_at != feed['closes_at']:  # The feed decides, also for a published or locked job.
            JobListing.objects.filter(pk=existing.pk).update(closes_at=feed['closes_at'])
        with transaction.atomic():
            if area:
                self.save_job(item, area, feed)
            self.finish(item, Outcome.DRAFTED if area else Outcome.REVIEW if reason else Outcome.NOT_RELEVANT, spent, checker, reason)

    def save_job(self, item, area, feed):
        existing = JobListing.objects.select_for_update().filter(source_id=item.source_id).first()
        if existing is None:
            record = JobListing(source_id=item.source_id, area=area, live=False, **feed)
            record.full_clean()
            record.save()
        else:
            if existing.locked or existing.current_workflow_state:
                raise Locked
            record = existing.get_latest_revision_as_object()
            if all(getattr(record, name) == new for name, new in feed.items()):
                return
            for name, new in feed.items():
                setattr(record, name, new)
            record.full_clean()
        record.save_revision(clean=False)
        self.counts['records updated' if existing else 'records created'] += 1

    def follow_feed(self, listed):
        """Drop jobs that left the feed, and take back any that returned."""
        self.counts['jobs that left the feed'] += JobListing.objects.filter(left_feed_at=None).exclude(
            source_id__in=listed).update(left_feed_at=timezone.now())
        JobListing.objects.filter(source_id__in=listed).exclude(left_feed_at=None).update(left_feed_at=None)


def closed(item):
    return item.data['closes_at'] is not None and item.data['closes_at'] <= timezone.now()


def plain(new):
    """As a JSON field gives it back."""
    return json.loads(json.dumps(new, cls=DjangoJSONEncoder))


def assign(record, name, new):
    if name == 'credits':
        record.credits = [Credit(contributor=each, sort_order=n) for n, each in enumerate(new)]
    elif name == 'due_dates':
        record.due_dates = [DueDate(due_on=due, label=label, sort_order=n) for n, (due, label) in enumerate(new)]
    else:
        setattr(record, name, new)
