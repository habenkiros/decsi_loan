from django.core.management.base import BaseCommand

from loans.loan_age import tick_loan_age_alerts


class Command(BaseCommand):
    help = 'Loan age alerts: refresh stage clocks, alert on overdue stages, escalate long-overdue ones.'

    def handle(self, *args, **options):
        counts = tick_loan_age_alerts()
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
