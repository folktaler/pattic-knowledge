import time

from django.core.management.base import BaseCommand
from django.db import DatabaseError, connection

from catalog import choices as c, jobserver
from catalog.models import WorkerRun


class Command(BaseCommand):
    help = 'Create, watch and destroy job server droplets (Settings → Job server). Run one on the website host.'

    def handle(self, **options):
        with connection.cursor() as cursor:
            # Waits while another controller is running, so only one ever acts.
            cursor.execute('SELECT pg_advisory_lock(%s)', [jobserver.CONTROLLER_LOCK])
        last_error = None
        while True:
            try:
                jobserver.reconcile()
                last_error = None
            except DatabaseError:
                raise  # Exit; the supervisor restarts with a fresh connection and lock.
            except Exception as error:
                # Configuration and DigitalOcean errors are retried on the next pass; report each once.
                if str(error) != last_error:
                    last_error = str(error)
                    self.stderr.write(f'Job server: {error!r}')
                    if run := WorkerRun.objects.exclude(status=c.WorkerStatus.DONE).first():
                        run.write(f'Error: {error}')
            time.sleep(20)
