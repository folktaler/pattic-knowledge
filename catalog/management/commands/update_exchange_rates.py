from django.core.management.base import BaseCommand, CommandError

from catalog.currency import refresh_rates


class Command(BaseCommand):
    help = 'Update INR conversion rates from the ECB daily XML feed (run twice daily).'

    def handle(self, **options):
        try:
            rates = refresh_rates()
        except Exception as exc:
            raise CommandError(f'Exchange rates unchanged: {exc}') from exc
        self.stdout.write(f'Updated {len(rates.rates)} exchange rates dated {rates.rate_date}.')
