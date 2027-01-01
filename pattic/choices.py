from django.db import models


class Kind(models.TextChoices):
    QA = 'qa', 'Q&A'
    ANNOUNCEMENT = 'announcement', 'Announcement'
    DEADLINE = 'deadline', 'Deadline'
    COURSE = 'course', 'Course'
    CONCEPT = 'concept', 'Concept'


# Where each kind's list lives. Its records are below it, eg: /answers/can-a-trust-run-a-school/.
KIND_PATHS = {Kind.QA: 'answers', Kind.ANNOUNCEMENT: 'updates', Kind.DEADLINE: 'deadlines', Kind.COURSE: 'courses',
              Kind.CONCEPT: 'concepts'}
NO_KIND = 'none'  # Offered to the LLM step, and to the admin filter, for records that wait on the review list.


class Source(models.TextChoices):
    FORUM = 'forum', 'Forum'
    LIBRARY = 'library', 'Library'
    NEWSLETTER = 'newsletter', 'Newsletter'
    TEAM = 'team', 'PATTIC team'  # Written in Wagtail, as the answer to a reader's question.


class ContributorKind(models.TextChoices):
    ORGANISATION = 'organisation', 'Organisation'
    PERSON = 'person', 'Person'


class JobArea(models.TextChoices):
    FINANCE = 'finance', 'Finance'
    ACCOUNTS = 'accounts', 'Accounts'
    AUDIT = 'audit', 'Audit'
    COMPLIANCE = 'compliance', 'Compliance'
    GRANTS = 'grants_management', 'Grants management'


class Outcome(models.TextChoices):
    """What became of a source record the last time it was read."""
    DRAFTED = 'drafted', 'Drafted'
    REVIEW = 'review', 'On the review list'
    SPLIT = 'split', 'Split into several records'
    NOT_RELEVANT = 'not_relevant', 'Not a finance job'


class QuestionStatus(models.TextChoices):
    """Where a reader's question stands. Worked out by public.with_status, not stored."""
    NEW = 'new', 'New'
    ANSWERING = 'answering', 'Being answered'
    PUBLISHED = 'published', 'Published'
    CLOSED = 'closed', 'Closed'


class Status(models.TextChoices):
    CURRENT = 'current', 'Current'
    AWAITING_ANSWER = 'awaiting_answer', 'Awaiting answer'
    SUPERSEDED = 'superseded', 'Superseded'
    NEEDS_REVIEW = 'needs_review', 'Needs review'
