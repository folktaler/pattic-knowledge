"""Turn source items into drafts: LLM step, evidence check, unpublished revision. Nothing here publishes."""
import hashlib
import json
import re
from collections import Counter
from datetime import date
from functools import cache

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
from .evidence import VERSION, Checker
from .models import Contributor, Credit, DueDate, JobListing, KnowledgeItem, LawArea, SourceRecord, value
from .privacy import name_key
from .sources.base import Item
from .sources.jobs import JOB

# Forum accounts that never get a credit: the one that relays anonymous questions, and the software's own.
UNCREDITED = {privacy.RELAY, 'system', 'discobot'}
UNTITLED = 'Anonymous question'
PUBLISHER = 'PATTIC'  # Credited for a library page or newsletter that names no author.
# The publisher again: "Source: Library, ...".
OWN_NAMES = {'library', 'team pattic', 'pattic team', 'the pattic team', 'pattic library', 'pattic forum', 'pattic newsletter'}
# Government departments are named in the text and never credited. Only names that leave no doubt: "Prison Ministry India"
# is a non-profit.
GOVERNMENT = re.compile(
    r'(?:the )?(?:(?:union|central|state|indian) )?(?:'
    r'(?:government|govt) of |'
    r'ministry of (?:labour|labor|employment|home|finance|corporate|law|electronics|education|health|women|social|external|rural|skill|micro)\b|'
    r'(?:labour|labor|home|finance|law|education|health) ministry\b|'
    r'(?:income tax|labour|labor|revenue) department\b|department of (?:income tax|labour|labor|revenue)\b|'
    r'central board of (?:direct|indirect) taxes\b|registrar of companies\b|'
    r'employees provident fund organi[sz]ation\b|employees state insurance corporation\b|'
    r'(?:cbdt|cbic|mole|mha|epfo|esic)$)')
# Treated as a department for now, by the owner's decision of 27 December 2026: the Institute of Chartered Accountants of India,
# with every organisation that has its name in its own. A person who gives it as their body is still credited. To credit it again,
# remove this and its use in creditable, and raise VERSION.
ICAI = re.compile(r'\b(?:icai|institute of chartered accountants of india)\b')
SOURCE_FACTS = ('source_url', 'published_at', 'asked_at')  # Given by the source. The rest of a record is a reading of its text.
TITLE_LENGTH = 90  # Of a question.


class Locked(Exception):
    """An editor has locked the record or sent it for review."""


def digest(*parts):
    return hashlib.sha256(json.dumps(parts, default=str).encode()).hexdigest()


def fingerprint(item):
    """Changes with anything the draft is made from, with the source's own update time, and with the rules for reading it."""
    return digest(VERSION, item.updated_at, item.title, item.source_url, item.published_at, item.category, item.tags, item.text, item.kind,
                  item.options, item.review, item.data)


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


def is_government(name):
    return bool(GOVERNMENT.match(canonical(re.sub(r"['’]", '', name))))


def creditable(found):
    """Without government departments and ICAI, which the text names and nobody credits."""
    return [entry for entry in found if not is_government(entry['name']) and
            not (entry['kind'] == ContributorKind.ORGANISATION and ICAI.search(canonical(entry['name'])))]


def unique_slug(model, slug, length):
    slug, base, number = slug[:length].strip('-'), slug, 1
    while model.objects.filter(slug=slug).exists():
        number += 1
        slug = f'{base[:length - len(str(number)) - 1].strip("-")}-{number}'
    return slug


def give_slug(record, identity=None):
    """A new address from the title, or from the source ID if the title has no Latin letters or names an anonymous asker."""
    by_source = slugify(f'{record.source}-{record.source_id}').replace('_', '-')
    record.slug = ''
    try:
        record.clean()
    except ValidationError:
        record.slug = by_source
    if identity and identity.in_slug(record.slug):
        record.slug = by_source
    record.slug = unique_slug(KnowledgeItem, record.slug, 200)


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
    def __init__(self, adapter, *, force=False, not_asker=(), asker=()):
        """not_asker: details that an earlier reading wrongly took for the asker's. The topics that are read remember them.
        asker: details that are the asker's after all, also when no reading lists them."""
        self.adapter, self.force, self.not_asker, self.asker = adapter, force, not_asker, asker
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

    def deleted(self, item):
        """Whether somebody deleted the record of this item. It is not created again, also when the source changes."""
        if gone := SourceRecord.objects.filter(source=item.source, source_id=item.source_id, deleted=True).update(fingerprint=fingerprint(item)):
            self.counts['deleted by an editor'] += 1
        return bool(gone)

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
        if self.deleted(item):
            return
        spent, kind, reason = [], item.kind, item.review
        if item.options:
            answer = self.ask(settings.PATTIC_CLASSIFY_MODEL, extract.CLASSIFY, extract.classify_schema(item.options),
                              f'Kinds: {", ".join(item.options)}\n\n{source_text(item)}', spent)
            kind, reason = (answer['kind'], '') if answer['kind'] != NO_KIND else ('', answer['reason'])
        self.draft(item, kind, spent, reason=reason)

    def draft(self, item, kind, spent, reason=''):
        if self.deleted(item):
            return
        areas = list(LawArea.objects.all())
        text = source_text(item)
        checker = Checker(text)
        anonymous = privacy.is_anonymous(item)
        prompt, schema = ((extract.ANONYMOUS, extract.anonymous_schema(areas, kind)) if anonymous else
                          (extract.EXTRACT, extract.extract_schema(areas, kind)))
        answer = self.ask(settings.PATTIC_EXTRACT_MODEL, prompt, schema, f'Kind: {kind or "not known"}\n\n{text}', spent)
        answer['contributors'] = creditable(answer['contributors'])
        fallback, identity, askers = item.title, None, set()
        if anonymous:
            # What an earlier reading found still identifies the asker, whether or not this one lists it, unless it was cleared.
            earlier = SourceRecord.objects.filter(source=item.source, source_id=item.source_id).first()
            evidence = earlier.evidence if earlier else {}
            asker = set(map(privacy.name_key, self.asker))
            cleared = checker.evidence['not_asker'] = sorted(detail for detail in {*evidence.get('not_asker', []), *self.not_asker}
                                                             if privacy.name_key(detail) not in asker)
            known = [*evidence.get('details', []), *({'detail': detail, 'type': 'person'} for detail in self.asker)]
            identity = privacy.Identity(item, answer['identifying'], known, cleared)
            fallback = self.anonymise(answer, item, identity, checker)
            # The member who asked may join the topic later under their own name; crediting them would name them.
            askers = {post.username for post in item.posts.values() if identity.is_asker(post.author, post.username)}
        posts = self.used_posts(item, kind, answer['posts'], checker)
        # A forum answer is credited to whoever replied, not to names within the reply. A record nobody has placed yet
        # is credited to nobody: its posts may be greetings.
        named = [] if not kind or (item.posts and kind == Kind.QA) else checker.contributors(answer['contributors'])
        waiting = bool(item.posts) and kind == Kind.QA and not posts
        title = checker.prose('title', answer['title'])[:500]
        values = {
            'kind': kind, 'title': title or fallback,
            'summary': checker.prose('summary', answer['summary']),
            'question': checker.prose('question', answer['question']) if kind == Kind.QA else '',
            'body': spaced(checker.prose('short answer', answer['short_answer'], markdown=True)) if kind == Kind.QA and not waiting else '',
            'sections_cited': checker.sections(answer['sections']),
            'law_area': next((area for area in areas if area.slug == answer['law_area']), None),
            'status': Status.AWAITING_ANSWER if waiting else Status.NEEDS_REVIEW,
            'source_url': item.source_url, 'published_at': item.published_at,
            'asked_at': item.asked_at if kind == Kind.QA else None,
            'answered_at': (item.answered_at or max((post.created_at for post in posts), default=None))
            if kind == Kind.QA else None,
            'ends_on': self.last_day(item, checker, spent) if kind == Kind.COURSE else None,
            **{name: item.data[name] for name in ['full_text'] if name in item.data}}
        if kind == Kind.QA and values['title'] != UNTITLED and not (values['title'].endswith('?') and len(values['title']) <= TITLE_LENGTH):
            checker.notes.append(f'title to check: it should be one question of up to {TITLE_LENGTH} characters')
        checker.evidence['posts'] = answer['posts']
        if identity:
            checker.evidence['identifying'] = identity.types()
            checker.evidence['details'] = [{'detail': detail, 'type': each} for detail, each in identity.details.items()]
            checker.notes, reason = [identity.redact(note) for note in checker.notes], identity.redact(reason)
        # An anonymous topic always takes its new reading, so that nothing which names the asker stays.
        reading = '' if identity else digest(VERSION, item.kind, item.options, item.review, text, item.posts, item.answered_at, item.data.get('page'),
                                               *filter(None, [item.data.get('full_text')]))
        with transaction.atomic():
            people = {post.username: post.author for post in posts if kind and post.username not in UNCREDITED | askers}
            credits, hidden = [], any(post.username in askers for post in posts)
            wanted = [*((name, ContributorKind.PERSON, username) for username, name in people.items()),
                      *((entry['name'], entry['kind'], '') for entry in [*item.data.get('credits', []), *named])]
            # Nobody is added to the contributors for a reading that is not taken.
            for name, each, username in [] if self.holds(item.source, item.source_id, reading) else wanted:
                unsure = []
                known = contributor(name, each, username, unsure)
                if identity and identity.is_asker(known.name, *known.aliases):
                    hidden = True
                    continue
                credits.append(known)
                checker.notes += [identity.redact(note) for note in unsure] if identity else unsure
            if hidden:
                checker.notes.append('a reply is not credited: its author could be the member who asked')
            values['credits'] = authors(item, credits, item.data.get('found') or answer['contributors']) if kind else credits
            self.save(item, item.source_id, values, [*([reason] if reason else []), *checker.notes], reading,
                      bool(title) and not item.data.get('refused'), identity)
            self.flag_missing(item, [item.source_id])  # What an earlier reading had split it into.
            self.finish(item, Outcome.DRAFTED if kind else Outcome.REVIEW, spent, checker, reason)

    def last_day(self, item, checker, spent):
        """A call of its own: asked together with the rest, every record would be worded anew."""
        posted = timezone.localdate(item.published_at or item.updated_at)
        found = self.ask(settings.PATTIC_EXTRACT_MODEL, extract.COURSE_DATES, extract.COURSE_DATES_SCHEMA,
                         f'Posted on {posted}\n\n{source_text(item)}', spent)
        return checker.last_day(found, posted)

    @staticmethod
    def anonymise(answer, item, identity, checker):
        """Empty whatever still identifies the asker. Returns the title to use if the drafted one is refused."""
        for name in ('title', 'summary', 'question', 'short_answer'):
            if identity.named_in(answer.get(name, '')):
                checker.notes.append(f'{name.replace("_", " ")} refused: it could identify the member who asked')
                answer[name] = ''
        answer['sections'] = [entry for entry in answer['sections'] if not identity.named_in(entry['section'])]
        answer['contributors'] = [entry for entry in answer['contributors'] if not identity.is_asker(entry['name'])]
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
        named = creditable(answer['contributors'])
        credits = checker.contributors(named)
        # The contributors of the whole page, whether it named any and whether one was refused. An author can be named anywhere on
        # the page, so its whole text counts as what a question is read from.
        data = {'credits': [{'name': entry['name'], 'kind': entry['kind']} for entry in credits], 'found': bool(named),
                'refused': len(credits) < len(named), 'page': digest(source_text(page))}
        kept, locked = [], False
        for number in found:
            heading = headings[number]
            question = Item(
                source=page.source, source_id=f'{page.source_id}#{heading.anchor}', kind=Kind.QA,
                title=questions.without_number(heading.title), source_url=questions.link(page.source_url, heading.anchor),
                updated_at=page.updated_at, published_at=page.published_at, category=f'{page.category}\n{page.title}',
                text=questions.section(headings, number, set(found)), data=data)
            kept.append(question.source_id)
            if self.unchanged(question):
                self.counts['unchanged'] += 1
                continue
            try:
                self.draft(question, Kind.QA, [])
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
        named = creditable(answer['contributors'])
        supported, reading = checker.contributors(named), digest(VERSION, text)
        # Only once a deadline takes this reading: nobody is added to the contributors for one that is not taken.
        credits = cache(lambda: authors(item, [contributor(entry['name'], entry['kind']) for entry in supported], named))
        with transaction.atomic():
            kept = set()
            for filing in answer['filings']:
                before, name = len(checker.notes), filing['name'].strip()
                due_dates = checker.due_dates(name, filing['due_dates'])
                source_id = f'{item.source_id}#{slugify(name)}'[:255]
                if not due_dates or source_id in kept:
                    checker.reject('filing', name, 'listed twice' if source_id in kept else 'no date left')
                    continue
                if SourceRecord.objects.filter(source=item.source, source_id=source_id, deleted=True).exists():
                    self.counts['deleted by an editor'] += 1
                    kept.add(source_id)
                    continue
                title = checker.prose('title', filing['title'])[:500]
                values = {
                    'kind': Kind.DEADLINE, 'title': title or name,
                    'summary': checker.prose('summary', filing['summary']),
                    'law_area': next((area for area in areas if area.slug == filing['law_area']), None),
                    'sections_cited': checker.sections(filing['sections'], name), 'status': Status.NEEDS_REVIEW,
                    'applies_to': checker.quoted('applies_to', filing['applies_to'], filing['applies_to_quote']),
                    'portal': checker.portal(filing['portal'])[:500], 'due_dates': due_dates,
                    'credits': [] if self.holds(item.source, source_id, reading) else credits(),
                    'source_url': item.source_url, 'published_at': item.published_at}
                kept.add(source_id)
                try:
                    self.save(item, source_id, values, checker.notes[before:], reading,
                              bool(title) and len(supported) == len(named))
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
            self.flag(record, 'no longer on the page')

    def flag_gone(self, source, read):
        """Records that automated filling wrote and whose page, book, topic or newsletter was deleted or hidden.

        That a complete run did not find it proves little: a list can come back short, or move while it is read. So the
        source is asked about each one, and unless every answer is clear nothing is flagged."""
        if not read:
            return
        missing = {}
        for record in KnowledgeItem.objects.filter(source=source).exclude(source_id='').exclude(source_values={}).defer('full_text'):
            source_id = record.source_id.split('#')[0]  # A question or deadline goes with its page.
            if source_id not in read and not record.source_values.get('missing'):
                missing.setdefault(source_id, []).append(record)
        gone = [source_id for source_id, records in missing.items() if self.adapter.is_gone(source_id, records[0].source_url)]
        for source_id in gone:
            for record in missing[source_id]:
                # If it comes back it is read again, also when nothing in it changed.
                SourceRecord.objects.filter(source=source, source_id__in=[source_id, record.source_id]).update(fingerprint='')
                self.flag(record, 'no longer public in the source')
                self.notes.append((record.source_id, record.title, 'no longer public in the source'))

    def flag(self, record, reason):
        if record.source_values.get('missing'):  # Once: an editor may have decided to keep it.
            return False
        KnowledgeItem.objects.filter(pk=record.pk).update(
            source_review_required=True, source_values={**record.source_values, 'missing': True})
        self.counts[reason] += 1
        return True

    def holds(self, source, source_id, reading):
        """Whether the record keeps its last reading, because the source and the rules are what they were then."""
        return not self.force and bool(reading) and KnowledgeItem.objects.filter(
            source=source, source_id=source_id, source_values__reading=reading).exists()

    def save(self, item, source_id, values, notes, reading='', complete=True, identity=None):
        """Write a draft on top of the latest one, leaving protected fields alone.

        reading: a digest of everything in the source that the record is read from, and nothing that the model returned. The last
        reading stays as a whole, wording, credits, dates and notes, while this is the same, unless the run is forced: a new
        prompt or law area is no news from the source. Only a reading that is complete and left nothing for an editor to check is
        remembered, so any other one is replaced as a whole."""
        note, values = '\n'.join(notes), {**values, 'credits': list(dict.fromkeys(values['credits']))}
        # Without an answer a question is not complete: a later reading may find one.
        complete = complete and not notes and values['kind'] and values['summary'] and (values['kind'] != Kind.QA or values['body'])
        settled = reading if complete else ''
        existing = KnowledgeItem.objects.select_for_update().filter(source=item.source, source_id=source_id).first()
        if existing is None:
            record = KnowledgeItem(source=item.source, source_id=source_id, live=False, review_note=note,
                                   source_updated_at=item.updated_at)
            for name, new in values.items():
                assign(record, name, new)
                record.source_values[name] = plain(value(record, name))
            record.source_values['reading'] = settled
            give_slug(record, identity)
            record.full_clean(exclude=['kind'])
            record.save()
            record.save_revision(automated=True, clean=False)
            self.counts['records created'] += 1
            return record
        if existing.locked or existing.current_workflow_state:
            raise Locked
        record = existing.get_latest_revision_as_object()
        candidate, last = KnowledgeItem(), existing.source_values
        if self.holds(item.source, source_id, reading):
            # A field that an editor changed and then gave back takes its value from the last reading again.
            given_back = [name for name in values if name in last and name not in record.protected_fields and plain(value(record, name)) != last[name]]
            values = {**{name: restored(name, last[name]) for name in given_back}, **{name: values[name] for name in SOURCE_FACTS if name in values}}
            if 'asked_at' in values:  # By the kind that stays, not the one just returned.
                values['asked_at'] = item.asked_at if last['kind'] == Kind.QA else None
            note, settled = record.review_note, reading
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
        address = {}
        if identity:
            if not existing.live and identity.in_slug(record.slug):
                give_slug(record, identity)
                address, changed = {'slug': record.slug}, True
            # What an editor wrote, and what is published, is for an editor to change.
            if identity.in_record(record) or existing.live and identity.in_record(existing):
                note, review = '\n'.join(filter(None, [note, 'identity to check: the record could identify the member who asked'])), True
        if changed or record.review_note != note:
            record.review_note, record.source_updated_at = note, item.updated_at
            record.full_clean(exclude=['kind'])
            record.save_revision(automated=True, clean=False)
            self.counts['records updated'] += 1
        KnowledgeItem.objects.filter(pk=record.pk).update(
            source_review_required=review, source_values={**last, **seen, 'reading': settled, 'missing': False}, **address)
        return record

    # Jobs

    def job(self, item):
        if self.deleted(item):
            return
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


def restored(name, saved):
    """A value for assign, from what plain made of it."""
    if name == 'credits':
        found = Contributor.objects.in_bulk(saved)
        return [found[pk] for pk in saved if pk in found]
    if name == 'due_dates':
        return [(date.fromisoformat(due), label) for due, label in saved]
    if name == 'law_area':
        return LawArea.objects.filter(pk=saved).first()
    return KnowledgeItem._meta.get_field(name).to_python(saved)


def assign(record, name, new):
    if name == 'credits':
        record.credits = [Credit(contributor=each, sort_order=n) for n, each in enumerate(new)]
    elif name == 'due_dates':
        record.due_dates = [DueDate(due_on=due, label=label, sort_order=n) for n, (due, label) in enumerate(new)]
    else:
        setattr(record, name, new)
