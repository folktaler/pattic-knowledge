"""schema.org JSON-LD, title and description for the knowledge pages. Only stored fields that the page also prints."""
from html import unescape

from django.utils.html import strip_tags

from web.seo import _url, breadcrumbs, site_name  # noqa: F401  (breadcrumbs is used by the views)
from web.templatetags.web import markdown

from . import choices as c


def website(request):
    return {
        '@context': 'https://schema.org', '@type': 'WebSite', 'name': site_name(request), 'url': _url(request, 'home'),
        'potentialAction': {
            '@type': 'SearchAction',
            'target': {'@type': 'EntryPoint', 'urlTemplate': _url(request, 'browse') + '?q={search_term_string}'},
            'query-input': 'required name=search_term_string',
        },
    }


def _credited(request, row):
    return {'@type': 'Organization' if row.kind == c.ContributorKind.ORGANISATION else 'Person', 'name': row.name,
            'url': request.build_absolute_uri(row.get_absolute_url())}


def contributor(request, row, parent):
    data = {'@context': 'https://schema.org', **_credited(request, row)}
    if row.url:
        data['sameAs'] = row.url
    if parent:
        data['parentOrganization' if data['@type'] == 'Organization' else 'affiliation'] = _credited(request, parent)
    return data


def record(request, item):
    """A question is a QAPage, an announcement or concept an Article, a course a Course and a deadline a WebPage: a
    filing date is not a schema.org Event, which has a place, and the page does not print when a course takes place."""
    url = request.build_absolute_uri(item.get_absolute_url())
    credited = [_credited(request, credit.contributor) for credit in item.public_credits]
    area = item.public_law_area
    data = {'@context': 'https://schema.org', 'url': url}
    if area:
        data['about'] = {'@type': 'Thing', 'name': area.name, 'url': request.build_absolute_uri(area.get_absolute_url())}
    if item.kind == c.Kind.QA:
        # The person who asked is never named, so the question is credited to the site, as is an answer without a public credit.
        publisher = {'@type': 'Organization', 'name': site_name(request), 'url': _url(request, 'home')}
        question = {'@type': 'Question', 'name': item.title, 'author': publisher, 'answerCount': 0}
        if item.question:
            question['text'] = item.question
        # A library page has no date of its own for the question or the answer.
        published = item.published_at or item.first_published_at
        asked = item.asked_at or published
        if asked:
            question['datePublished'] = asked.isoformat()
        if item.status != c.Status.AWAITING_ANSWER and (item.body or item.summary):
            answer = {'@type': 'Answer', 'text': unescape(strip_tags(markdown(item.body))).strip() or item.summary, 'url': url,
                      'author': credited or publisher}
            if dates := [date for date in (item.answered_at or published, asked) if date]:
                answer['datePublished'] = max(dates).isoformat()  # Never before the question.
            question.update(answerCount=1, acceptedAnswer=answer)
        return {**data, '@type': 'QAPage', 'mainEntity': question}
    if item.summary:
        data['description'] = item.summary
    if item.kind == c.Kind.COURSE:
        data.update({'@type': 'Course', 'name': item.title})
        if item.handbook:
            data['learningResourceType'] = 'Handbook'
        if credited:
            data['provider'] = credited
        if item.over:
            data['creativeWorkStatus'] = 'Ended'
        return data
    if item.kind == c.Kind.DEADLINE:
        return {**data, '@type': 'WebPage', 'name': item.title}
    data.update({'@type': 'Article', 'headline': item.title})
    if item.published_at:
        data['datePublished'] = item.published_at.isoformat()
    if item.source_updated_at:
        data['dateModified'] = item.source_updated_at.isoformat()
    if credited:
        data['author'] = credited
    return data
