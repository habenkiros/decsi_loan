"""Check (and optionally apply) a CBS loan file from the command line.

    python manage.py import_cbs_file /path/loans.csv            # check only, nothing saved
    python manage.py import_cbs_file /path/loans.csv --apply    # check and apply
    python manage.py import_cbs_file --folder                   # process CBS_IMPORT_DIR now
"""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils.dateparse import parse_date

from loans import cbs_import as ci
from loans.models import CbsImportBatch


class Command(BaseCommand):
    help = 'Check or apply a CBS loan file (see the CBS loan file page).'

    def add_arguments(self, parser):
        parser.add_argument('path', nargs='?')
        parser.add_argument('--apply', action='store_true', help='Apply after checking.')
        parser.add_argument('--as-of', default='', help='Date of the figures if the file has no date column.')
        parser.add_argument('--folder', action='store_true', help='Process the CBS_IMPORT_DIR folder now.')

    def handle(self, *args, **opts):
        if opts['folder']:
            self.stdout.write(str(ci.process_folder()))
            return
        if not opts['path']:
            raise CommandError('Give the file path, or --folder.')
        path = Path(opts['path'])
        if not path.is_file():
            raise CommandError(f'No such file: {path}')
        batch = ci.create_batch(path.read_bytes(), path.name, None, as_of=parse_date(opts['as_of'] or ''),
                                source=CbsImportBatch.SOURCE_UPLOAD)
        if batch.status == CbsImportBatch.STATUS_FAILED:
            raise CommandError(batch.error)
        c = batch.preview['counts']
        self.stdout.write(f"batch {batch.pk}: rows={c['rows']} matched={c['matched']} changed={c['changed']} "
                          f"worse={c['worse']} closed={c['closed']} unknown={c['unknown']} bad={c['bad']} "
                          f"older={c['older']} missing={c['missing']} mismatches={c['mismatches']}")
        if not opts['apply']:
            self.stdout.write('Checked only. Apply it on the CBS loan file page, or run again with --apply.')
            return
        s = ci.apply_batch(batch, None)
        self.stdout.write(self.style.SUCCESS(f'Applied: {s}'))
