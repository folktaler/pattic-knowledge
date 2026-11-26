"""Field ownership shared by Wagtail revisions and scraper publication."""
from .llm import FIELDS

FIELDS_MANAGED = (*FIELDS, 'categories', 'name', 'official_url', 'source_url', 'application_url')
FUNDING = {'amount_min', 'amount_max', 'currency', 'amount_period', 'application_fee'}


def protect(names):
    names = set(names)
    if names & FUNDING:
        names |= FUNDING
    return sorted(names)


def comparable(result):
    if isinstance(result, str):
        return result.replace('\r\n', '\n').replace('\r', '\n')
    return sorted(result) if isinstance(result, list) else result


def value(scheme, name):
    if name == 'tags':
        return sorted(scheme.tags.names())
    if name == 'categories':
        return sorted(category.slug for category in scheme.categories.all())
    return comparable(getattr(scheme, name))


def proposed_value(scheme, name, proposed):
    if name in ('tags', 'categories'):
        return sorted(proposed)
    field = scheme._meta.get_field(name)
    if proposed is None and not field.null:
        proposed = ''
    result = field.to_python(str(proposed) if isinstance(proposed, float) else proposed)
    return comparable(result)
