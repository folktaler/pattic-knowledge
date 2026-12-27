import json
from http.client import HTTPException
from urllib.request import Request

from django.core.management.base import BaseCommand, CommandError

from pattic import documents
from pattic.sources.base import MAX_BYTES, urlopen


def lines(found):
    """Every fact and document as one line, to say what changed."""
    return {*(f'{name}: {found[name]}' for name in ('heading', 'intro', 'statement', 'reports_heading', 'documents_heading')),
            *(': '.join(fact) for fact in found['facts']), *(' '.join(row) for row in found['reports']),
            *(f'{group}: {" ".join(row)}' for group, rows in found['documents'] for row in rows)}


class Command(BaseCommand):
    help = (f'Copy the registration details and documents from {documents.SOURCE} into {documents.FILE.name}, which the site shows. '
            'If they cannot be read, the file stays as it is.')

    def handle(self, **options):
        try:
            with urlopen(Request(documents.SOURCE, headers={'User-Agent': 'Mozilla/5.0 (compatible; knowledge-indexer/1.0)'})) as response:
                found = documents.read(response.read(MAX_BYTES))
        except (OSError, HTTPException, ValueError) as error:
            raise CommandError(f'{documents.SOURCE} could not be read, so nothing was changed: {error}') from error
        before = lines(json.loads(documents.FILE.read_text())) if documents.FILE.exists() else set()
        documents.FILE.write_text(json.dumps(found, ensure_ascii=False, indent=1) + '\n')
        for sign, rows in [('-', before - lines(found)), ('+', lines(found) - before)]:
            for row in sorted(rows):
                self.stdout.write(f'{sign} {row}')
        self.stdout.write(f'{sum(len(rows) for _, rows in found["documents"])} documents and {len(found["reports"])} annual reports')
