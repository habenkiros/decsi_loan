from django.core.management.base import BaseCommand

from loans.stage_history import backfill_missing


class Command(BaseCommand):
    help = "Fill estimated stage history for loans' time before the history existed (safe to re-run)."

    def handle(self, *args, **options):
        counts = backfill_missing()
        self.stdout.write(self.style.SUCCESS(f"Filled {counts['loans']} loan(s), {counts['rows']} row(s)."))
