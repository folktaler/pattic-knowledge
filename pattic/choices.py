from django.db import models


class Kind(models.TextChoices):
    QA = 'qa', 'Q&A'
    ANNOUNCEMENT = 'announcement', 'Announcement'
    DEADLINE = 'deadline', 'Deadline'
    COURSE = 'course', 'Course'
    CONCEPT = 'concept', 'Concept'


class Source(models.TextChoices):
    FORUM = 'forum', 'Forum'
    LIBRARY = 'library', 'Library'
    NEWSLETTER = 'newsletter', 'Newsletter'


class Status(models.TextChoices):
    CURRENT = 'current', 'Current'
    AWAITING_ANSWER = 'awaiting_answer', 'Awaiting answer'
    SUPERSEDED = 'superseded', 'Superseded'
    NEEDS_REVIEW = 'needs_review', 'Needs review'
