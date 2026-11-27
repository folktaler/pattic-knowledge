"""Daily ECB reference rates, stored as decimal strings in INR per currency unit."""
from datetime import date
from decimal import Decimal
from urllib.request import urlopen
from xml.etree import ElementTree

from django.db import transaction
from django.db.models import Case, DecimalField, F, Value, When
from django.utils import timezone

from .choices import Currency
from .models import ExchangeRates

FEED = 'https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml'
NS = {'ecb': 'http://www.ecb.int/vocabulary/2002-08-01/eurofxref'}


def refresh_rates():
    with urlopen(FEED, timeout=30) as response:
        root = ElementTree.fromstring(response.read())
    day = root.find('.//ecb:Cube[@time]', NS)
    if day is None:
        raise ValueError('ECB feed has no dated rates')
    rate_date = date.fromisoformat(day.attrib['time'])
    if rate_date > timezone.now().date():
        raise ValueError('ECB rate date is in the future')
    quotes = {'EUR': Decimal(1)}
    for row in day.findall('ecb:Cube', NS):
        value = Decimal(row.attrib['rate'])
        if not value.is_finite() or value <= 0:
            raise ValueError('ECB feed contains an invalid rate')
        quotes[row.attrib['currency']] = value
    if missing := set(Currency.values) - quotes.keys():
        raise ValueError(f'ECB feed is missing currencies: {", ".join(sorted(missing))}')
    rates = {code: str(quotes['INR'] / value) for code, value in quotes.items()}
    settings = ExchangeRates.load()
    with transaction.atomic():
        settings = ExchangeRates.objects.select_for_update().get(pk=settings.pk)
        if settings.rate_date and rate_date < settings.rate_date:
            raise ValueError('ECB feed is older than the saved rates')
        settings.rates = rates
        settings.rate_date = rate_date
        settings.fetched_at = timezone.now()
        settings.save(update_fields=['rates', 'rate_date', 'fetched_at'])
    return settings


def current_rates():
    return {code: Decimal(value) for code, value in {**ExchangeRates.load().rates, 'INR': '1'}.items()}


def input_rate(currency, rates):
    if currency not in Currency.values or currency not in rates:
        raise ValueError('Currency is unsupported or its exchange rate is unavailable.')
    return rates[currency]


def with_inr_amount(queryset, rates=None):
    rates = current_rates() if rates is None else rates
    rate = Case(*[When(currency=code, then=Value(value)) for code, value in rates.items()],
                output_field=DecimalField())
    return queryset.annotate(amount_inr=F('amount_max') * rate)
