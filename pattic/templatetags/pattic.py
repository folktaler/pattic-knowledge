from django import template
from django.conf import settings
from django.utils import timezone

register = template.Library()

# What the library asks Google Translate for, in its order, without Urdu (the owner's decision). Google does not offer Kashmiri (ks) for web pages, so the
# site does not name it: asking for it again here picks it up in Google's own list if that changes.
REQUESTED = 'hi,en,as,bn,gu,kn,ml,mr,or,pa,te,ta,ks,ne,sa,mni-Mtei'
LANGUAGES = [('hi', 'हिन्दी'), ('en', 'English'), ('as', 'অসমীয়া'), ('bn', 'বাংলা'), ('gu', 'ગુજરાતી'), ('kn', 'ಕನ್ನಡ'),
             ('ml', 'മലയാളം'), ('mr', 'मराठी'), ('or', 'ଓଡ଼ିଆ'), ('pa', 'ਪੰਜਾਬੀ'), ('te', 'తెలుగు'), ('ta', 'தமிழ்'),
             ('ne', 'नेपाली'), ('sa', 'संस्कृतम्'), ('mni-Mtei', 'ꯃꯩꯇꯩꯂꯣꯟ')]
FIRST = ['hi', 'bn', 'ta', 'te', 'ml', 'kn', 'mr', 'gu']  # Named on the card; the rest are in the header's list.
IN_FOOTER = ['hi', 'ta', 'ml', 'bn']


@register.simple_tag
def languages(where=''):
    """[(code, name), ...] for the header list, or the few that the card and the footer name, with how many are left."""
    if not where:
        return LANGUAGES
    names, codes = dict(LANGUAGES), {'card': FIRST, 'footer': IN_FOOTER}[where]
    return {'named': [(code, names[code]) for code in codes], 'more': len(LANGUAGES) - len(codes)}


@register.simple_tag
def requested_languages():
    return REQUESTED


@register.simple_tag
def source_code_url():
    return settings.PATTIC_SOURCE_URL


@register.filter
def days_to(day):
    """Days from today to a date, negative once it has passed. web's days_until takes a datetime."""
    return (day - timezone.localdate()).days if day else None


@register.filter
def kind_class(kind):
    return 'kind kind-' + {'qa': 'qa', 'announcement': 'an', 'deadline': 'dl', 'course': 'co', 'concept': 'cn'}.get(kind, '')
