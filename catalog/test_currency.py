from datetime import date
from decimal import Decimal
from io import BytesIO
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from catalog.choices import Currency
from catalog.currency import refresh_rates, with_inr_amount
from catalog.models import ExchangeRates, Organization, Scheme


def feed(day='2026-01-05', **overrides):
    rates = {code: '2' for code in Currency.values if code != 'EUR'}
    rates.update(INR='100', JPY='200')
    rates.update(overrides)
    rows = ''.join(f'<Cube currency="{code}" rate="{value}"/>' for code, value in rates.items())
    return f'<Envelope xmlns="http://www.ecb.int/vocabulary/2002-08-01/eurofxref"><Cube><Cube time="{day}">{rows}</Cube></Cube></Envelope>'.encode()


class ExchangeRateTests(TestCase):
    def fetch(self, data):
        with patch('catalog.currency.urlopen', return_value=BytesIO(data)):
            return refresh_rates()

    def test_cross_rates_and_repeated_fetch(self):
        settings = self.fetch(feed())
        self.assertEqual(settings.rate_date, date(2026, 1, 5))
        self.assertEqual(Decimal(settings.rates['USD']), Decimal('50'))
        self.assertEqual(Decimal(settings.rates['EUR']), Decimal('100'))
        self.assertEqual(Decimal(settings.rates['JPY']), Decimal('0.5'))
        self.assertEqual(Decimal(settings.rates['INR']), Decimal('1'))
        self.fetch(feed())
        self.assertEqual(ExchangeRates.objects.count(), 1)

    def test_bad_or_older_feed_preserves_snapshot(self):
        original = self.fetch(feed())
        for data in [b'broken', feed(USD='0'), feed(USD='NaN'), feed(day='2026-01-04'),
                     feed().replace(b'currency="INR"', b'currency="XXX"')]:
            with self.subTest(data=data), patch('catalog.currency.urlopen', return_value=BytesIO(data)):
                with self.assertRaises(CommandError):
                    call_command('update_exchange_rates')
            saved = ExchangeRates.objects.get()
            self.assertEqual(saved.rates, original.rates)
            self.assertEqual(saved.fetched_at, original.fetched_at)
        with patch('catalog.currency.urlopen', side_effect=TimeoutError):
            with self.assertRaises(CommandError):
                call_command('update_exchange_rates')
        self.assertEqual(ExchangeRates.objects.get().fetched_at, original.fetched_at)

    def test_web_api_and_detail_use_current_rates(self):
        self.fetch(feed())
        org = Organization.objects.create(name='Council', slug='council')
        foreign = Scheme.objects.create(name='Dollar award', slug='dollar', organization=org,
            currency='USD', amount_min=50, amount_max=100, amount_period='per_year')
        Scheme.objects.create(name='Rupee award', slug='rupee', organization=org,
            currency='INR', amount_max=4000, amount_period='total')
        Scheme.objects.create(name='Unknown', slug='unknown', organization=org, currency='XXX', amount_max=1)
        Scheme.objects.create(name='No maximum', slug='no-max', organization=org, currency='USD', amount_min=1)
        for path in ['/grants/?min=4500&max=5500', '/api/grants/?min=4500&max=5500']:
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            if path.startswith('/api/'):
                self.assertEqual([row['slug'] for row in response.json()['results']], ['dollar'])
            else:
                self.assertContains(response, 'Dollar award')
                self.assertNotContains(response, 'Rupee award')
        data = self.client.get('/api/grants/?sort=amount').json()
        self.assertEqual([r['slug'] for r in data['results']][:2], ['dollar', 'rupee'])
        detail = self.client.get(foreign.get_absolute_url())
        self.assertContains(detail, '$50 – $100 / year')
        self.assertContains(detail, 'Approx. ₹2,500 – ₹5,000 / year')
        self.assertNotContains(detail, '5 Jan 2026')
        self.assertNotContains(detail, 'ECB reference rates')
        self.fetch(feed(INR='120'))
        self.assertEqual(with_inr_amount(Scheme.objects.all()).get(pk=foreign.pk).amount_inr, Decimal('6000'))
        self.assertEqual(self.client.get('/api/grants/?min=4500&max=5500').json()['total'], 0)

    def test_inr_works_before_first_fetch(self):
        org = Organization.objects.create(name='Council', slug='council')
        scheme = Scheme.objects.create(name='Award', slug='award', organization=org, currency='INR', amount_max=100)
        self.assertEqual(with_inr_amount(Scheme.objects.all()).get(pk=scheme.pk).amount_inr, Decimal('100'))

    def test_input_currency_filters_awards_in_every_currency(self):
        self.fetch(feed())
        org = Organization.objects.create(name='Council', slug='council')
        for currency, maximum in [('USD', 100), ('EUR', 50), ('INR', 5000)]:
            Scheme.objects.create(name=f'{currency} award', slug=currency.lower(), organization=org,
                                  currency=currency, amount_max=maximum)
        Scheme.objects.create(name='Smaller award', slug='smaller', organization=org, currency='INR', amount_max=100)
        for currency, bound in [('USD', 100), ('EUR', 50), ('INR', 5000)]:
            query = f'?currency={currency}&min={bound}&max={bound}&sort=amount'
            response = self.client.get('/grants/' + query)
            self.assertEqual(response.status_code, 200)
            self.assertEqual({s.slug for s in response.context['results']}, {'usd', 'eur', 'inr'})
            self.assertContains(response, f'value="{currency}" selected')
            self.assertNotContains(response, 'ECB reference rates')
            data = self.client.get('/api/grants/' + query).json()
            self.assertEqual({s['slug'] for s in data['results']}, {'usd', 'eur', 'inr'})
        for path in ['/grants/', '/api/grants/']:
            self.assertEqual(self.client.get(path + '?currency=XXX&min=100').status_code, 400)
            ExchangeRates.objects.update(rates={})
            self.assertEqual(self.client.get(path + '?currency=USD&min=100').status_code, 400)
