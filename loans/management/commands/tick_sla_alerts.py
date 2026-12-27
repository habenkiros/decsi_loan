from django.core.management.base import BaseCommand

from loans.loan_age import tick_loan_age_alerts


class Command(BaseCommand):
    help = 'Loan age alerts: refresh stage clocks, alert on overdue stages, escalate long-overdue ones.'

    def handle(self, *args, **options):
        from loans.stage_history import backfill_once

        filled = backfill_once()  # first run after deploy: history for older loans, before clocks move
        if filled:
            self.stdout.write(f"stage history filled for {filled['loans']} loan(s), {filled['rows']} row(s)")
        counts = tick_loan_age_alerts()
        from loans.daily_digest import send_daily_digests

        sent = send_daily_digests()  # once a day, after the send hour (Settings → Daily digest)
        if sent['sent'] or sent['empty']:
            self.stdout.write(f"daily digest: sent={sent['sent']} nothing_to_send={sent['empty']}")
        self.stdout.write(
            f"clocks_updated={counts['clocks_updated']} "
            f"overdue={counts['overdue']} escalated={counts['escalated']}"
        )
        if counts['overdue'] or counts['escalated']:
            self.stdout.write(self.style.SUCCESS(
                f"Created {counts['overdue'] + counts['escalated']} notification(s)."
            ))
        else:
            self.stdout.write('No new loan age notifications.')
