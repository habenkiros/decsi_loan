from django.core.management.base import BaseCommand

from loans.sla_notify import tick_sla_alerts


class Command(BaseCommand):
    help = 'Create in-app/email notifications for aging appraisal and committee SLA files.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=50)

    def handle(self, *args, **options):
        created = tick_sla_alerts(limit=options['limit'])
        total = sum(created.values())
        self.stdout.write(
            f"aging_appraisal={created['aging_appraisal']} "
            f"committee_sla={created['committee_sla']} total={total}"
        )
        if total:
            self.stdout.write(self.style.SUCCESS(f'Created {total} notification(s).'))
        else:
            self.stdout.write('No new SLA notifications.')
