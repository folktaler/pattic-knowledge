import re
from urllib.parse import urlsplit

from django import template
from django.conf import settings
from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.safestring import mark_safe

from pattic import menu, newsletter
from pattic.models import SearchText

register = template.Library()

# What the library asks Google Translate for, in its order, without Urdu (the owner's decision). Google does not offer Kashmiri (ks) for web pages, so the
# site does not name it: asking for it again here picks it up in Google's own list if that changes.
REQUESTED = 'hi,en,as,bn,gu,kn,ml,mr,or,pa,te,ta,ks,ne,sa,mni-Mtei'
LANGUAGES = [('hi', 'हिन्दी'), ('en', 'English'), ('as', 'অসমীয়া'), ('bn', 'বাংলা'), ('gu', 'ગુજરાતી'), ('kn', 'ಕನ್ನಡ'),
             ('ml', 'മലയാളം'), ('mr', 'मराठी'), ('or', 'ଓଡ଼ିଆ'), ('pa', 'ਪੰਜਾਬੀ'), ('te', 'తెలుగు'), ('ta', 'தமிழ்'),
             ('ne', 'नेपाली'), ('sa', 'संस्कृतम्'), ('mni-Mtei', 'ꯃꯩꯇꯩꯂꯣꯟ')]
FIRST = ['hi', 'bn', 'ta', 'te', 'ml', 'kn', 'mr', 'gu']  # Named on the card; the rest are in the header's list.
IN_FOOTER = ['hi', 'ta', 'ml', 'bn']

WEB_LINK = re.compile(r'<a(?P<before>\s[^>]*?)?\shref="(?P<url>https?://(?P<host>[^"/?#]+)[^"]*)"(?P<after>[^>]*)>(?P<text>.*?)</a>', re.I | re.S)
REL = re.compile(r'\srel="([^"]*)"')


@register.simple_tag
def languages(where=''):
    """[(code, name), ...] for the header list, or the few that the card and the footer name, with how many are left."""
    if not where:
        return LANGUAGES
    names, codes = dict(LANGUAGES), {'card': FIRST, 'footer': IN_FOOTER}[where]
    return {'named': [(code, names[code]) for code in codes], 'more': len(LANGUAGES) - len(codes)}


@register.simple_tag(takes_context=True)
def site_menus(context):
    """The links of the header's menus, with this page marked in them."""
    request = context.get('request')
    return menu.groups(request.path if request else '', context.get('nav_path') or '')


@register.simple_tag
def lucide(name, extra=''):
    """An icon of templates/pattic/lucide/. It only decorates the word beside it, so screen readers pass over it."""
    svg = render_to_string(f'pattic/lucide/{name}.svg')
    return mark_safe(svg[svg.index('<svg'):].replace('class="', f'aria-hidden="true" class="{extra} ' if extra else 'aria-hidden="true" class="', 1).strip())


@register.simple_tag
def requested_languages():
    return REQUESTED


@register.simple_tag
def source_code_url():
    return settings.PATTIC_SOURCE_URL


@register.simple_tag(takes_context=True)
def search_text(context):
    """What an editor or write_search_fields gave a page that is not a record. Not for a search, a filter or a later page of a list."""
    request = context.get('request')
    return None if request is None or request.GET or 'item' in context else SearchText.objects.filter(path=request.path).first()


@register.simple_tag
def turnstile_site_key():
    return newsletter.site_key()


@register.simple_tag
def plausible_domain():
    return settings.PATTIC_PLAUSIBLE_DOMAIN


@register.filter
def days_to(day):
    """Days from today to a date, negative once it has passed. web's days_until takes a datetime."""
    return (day - timezone.localdate()).days if day else None


@register.filter
def kind_class(kind):
    return 'kind kind-' + {'qa': 'qa', 'announcement': 'an', 'deadline': 'dl', 'course': 'co', 'concept': 'cn'}.get(kind, '')


@register.filter
def new_tab(html, host):
    """Every link of a finished page that leaves this site opens in a new tab and says so: those in the templates, in the menus
    that editors fill, and in the text of records, which India Grants' markdown and Django's urlize turn into links."""
    from pattic.urls import is_ours  # The views that it lists load these filters.

    def leaving(link):
        # The official host is also Ghost's.
        if link['host'].lower() == host.lower() and (not settings.PATTIC_PUBLIC_HOST or is_ours(urlsplit(link['url']).path)):
            return link[0]
        attributes = (link['before'] or '') + link['after']
        rel = [word for found in REL.findall(attributes) for word in found.split() if word != 'noopener']
        return (f'<a href="{link["url"]}"{REL.sub("", attributes)} target="_blank" rel="{" ".join([*rel, "noopener"])}">{link["text"]}'
                '<span class="visually-hidden"> (opens in a new tab)</span></a>')
    return mark_safe(WEB_LINK.sub(leaving, html))
