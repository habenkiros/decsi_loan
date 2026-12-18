"""Print the Go-live status checks (same as /hub/ops/) on the server.

    docker compose -f docker-compose.prod.yml exec web python manage.py go_live_check
    ... go_live_check --strict    # exit 1 on any failed blocker or high check

Without --strict it exits 1 only when a blocker fails.
"""

import json

from django.core.management.base import BaseCommand

from loans.ops_status import go_live_summary


class Command(BaseCommand):
    help = 'Show go-live readiness checks (security, license, integrations, backups).'

    def add_arguments(self, parser):
        parser.add_argument('--strict', action='store_true', help='Fail on high checks too.')
        parser.add_argument('--json', action='store_true', help='Print JSON.')

    def handle(self, *args, **opts):
        s = go_live_summary()
        if opts['json']:
            self.stdout.write(json.dumps(s, default=str, indent=2))
        else:
            for c in s['checks']:
                if c['ok']:
                    mark = self.style.SUCCESS('PASS')
                elif c['severity'] in ('blocker', 'high'):
                    mark = self.style.ERROR(c['severity'].upper())
                else:
                    mark = self.style.WARNING('WARN')
                self.stdout.write(f'  {mark:<8} {c["label"]}: {c["detail"]}')
            line = (f'{s["ok_count"]}/{s["total"]} passed · {s["blocker_count"]} blocker(s) · '
                    f'{s["high_count"]} high')
            self.stdout.write(self.style.SUCCESS(f'Ready: {line}') if s['ready'] else self.style.WARNING(line))
        if s['blocker_count'] or (opts['strict'] and s['high_count']):
            raise SystemExit(1)
