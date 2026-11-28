"""ANRF (formerly SERB) on anrfonline.in.

Rounds and their dates come from the schedule data behind the homepage's Ongoing/Upcoming/Closed tables. Each
scheme has one page reused for every round, describing the latest one, so only the latest round per scheme is
returned: older rounds keep what was extracted while they were current.
"""
import json
from datetime import datetime
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from django.utils.text import slugify

from .base import Adapter, Call
from .indian import A, E, H, M, N, S

BASE = 'https://anrfonline.in/ANRF/'
DATED = BASE + 'resources/app_srv/serb/gl/jssrc/schemeinterval.js'
ROLLING = BASE + 'resources/app_srv/serb/gl/jssrc/schemeintervalnew.js'
IST = ZoneInfo('Asia/Kolkata')
# Schedule links that redirect to the homepage, with the pages the homepage menu links to.
LINKS = {'MRE': '/ANRF/mahare_anrf', 'MLD': '/ANRF/lpf_anrf'}
# Standing schemes whose pages are absent from both schedule feeds: code → (name, page).
PROGRAMMES = {
    'POWER': ('SERB-POWER Fellowship and Research Grant', '/ANRF/serbPowerInstructions'),
    'SPT': ('SERB-POWER Translation Grant', '/ANRF/Spt'),
    'SPM': ('SERB-POWER Mobility', '/ANRF/Spm'),
    'TARE': ('Teachers Associateship for Research Excellence (TARE)', '/ANRF/Tare'),
    'VAJRA': ('Visiting Advanced Joint Research Faculty (VAJRA)', '/ANRF/vajra'),
    'OVDF': ('Overseas Visiting Doctoral Fellowship', '/ANRF/ovdf'),
    'STAR': ('SERB Science and Technology Award for Research (SERB-STAR)', '/ANRF/Star'),
    'SUPRA': ('Scientific and Useful Profound Research Advancement (SUPRA)', '/ANRF/Supra'),
    'EMEQ': ('Empowerment and Equity Opportunities for Excellence in Science (EMEQ)', '/ANRF/Weaker_section'),
    'IRHPA': ('Intensification of Research in High Priority Areas (IRHPA)', '/ANRF/Irhpa_Instruction'),
    'WEG': ('SERB Women Excellence Research Grant', '/ANRF/Women_excellence'),
    'USERS': ('Utilisation of the Scientific Expertise of Retired Scientists (USERS)', '/ANRF/users'),
}


class ANRF(Adapter):
    base_url = BASE
    fields = (N, E, M, A, S)
    field_rules = ((r'convergence', (N, E, M, A, S, H)),)
    organization = {
        'name': 'Anusandhan National Research Foundation (ANRF)',
        'slug': 'anrf',
        'aliases': ['ANRF', 'SERB', 'Science and Engineering Research Board'],
        'type': 'national_govt',
        'country': 'IN',
        'url': 'https://anrfonline.in',
        'description': 'Statutory body under the Department of Science and Technology that funds research in '
                       'science, engineering, mathematics and the social sciences in India. It replaced the Science '
                       'and Engineering Research Board (SERB) in 2024.',
    }

    def calls(self):
        latest = {}
        for name, code, start, end, page in rows(self.fetch(DATED)):
            if code not in latest or date(start) > latest[code].starts_at:
                latest[code] = call(name, code, page, date(start), date(end))
        rolling = [call(name, code, page) for name, code, page in rows(self.fetch(ROLLING))]
        rolling += [call(name, code, page) for code, (name, page) in PROGRAMMES.items()]
        return [*latest.values(), *rolling]

    def to_text(self, body, content_type, url=''):
        """Drops the sentence restating today's date and the event window it implies (ITS, SSY), so those pages
        aren't re-extracted daily."""
        text = super().to_text(body, content_type, url)
        return '\n\n'.join(paragraph for paragraph in text.split('\n\n')
                            if not paragraph.startswith('Today on '))


def rows(doc):
    """`var x = {"items": [{"1": [...]}, ...]}` → [[...], ...]"""
    data = json.loads(doc.text[doc.text.index('{'):].strip().rstrip(';'))
    return [row for item in data['items'] for row in item.values()]


def call(name, code, page, starts_at=None, ends_at=None):
    series, page = f'anrf-{slugify(code)}', LINKS.get(code, page)
    return Call(
        name=' '.join(name.replace('​', '').split()),
        slug=f'{series}-{starts_at:%Y-%m}' if starts_at else series,
        series=series, starts_at=starts_at, ends_at=ends_at,
        official_url=urljoin(BASE, page.split('?')[0]),
        source_url='https://anrfonline.in/ANRF/HomePage',
        application_url='https://anrfonline.in/',
        documents=[urljoin(BASE, page)],
    )


def date(value):
    return datetime.strptime(value.replace('-', '/'), '%Y/%m/%d %H:%M:%S').replace(tzinfo=IST)
