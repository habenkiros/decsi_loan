"""Check CBS (Temenos) cutover readiness for this environment.

    python manage.py cbs_cutover_check                      # settings only, target auto-detected
    python manage.py cbs_cutover_check --target live --customer 1001234
    python manage.py cbs_cutover_check --target live --customer 1001234 --book-test
    python manage.py cbs_cutover_check --target mock --customer 1001234   # non-prod: mock still works
    python manage.py cbs_cutover_check --target manual --customer 2000050041  # DECSI today: customer API only

--book-test books a 1 ETB test disbursement. It refuses unless the CBS host name looks like a
test system (test, uat, sandbox, staging, ...) or --i-know-this-is-a-test-cbs is given.
Exit code 1 when a blocker or high check fails.
"""

import json

from django.core.management.base import BaseCommand, CommandError

from loans import cbs_cutover as cc


class Command(BaseCommand):
    help = 'Check CBS cutover settings, and optionally probe customer lookup and a test booking.'

    def add_arguments(self, parser):
        parser.add_argument('--target', choices=list(cc.TARGETS),
                            help='manual (customer API only; DECSI today), live (full CBS APIs) or mock '
                                 '(local/demo). Default: detect from settings.')
        parser.add_argument('--customer', help='CBS customer number to look up (a test customer).')
        parser.add_argument('--book-test', action='store_true', help='Book a 1 ETB test disbursement.')
        parser.add_argument('--i-know-this-is-a-test-cbs', action='store_true', dest='force_test',
                            help='Allow --book-test when the host name does not look like a test CBS.')
        parser.add_argument('--json', action='store_true', help='Print results as JSON.')

    def handle(self, *args, **opts):
        target = opts.get('target') or cc.detect_target()
        rows = cc.config_checks(target)
        settings_ok = cc.summary(rows)['ok']

        customer = (opts.get('customer') or '').strip()
        if opts.get('book_test') and not customer:
            raise CommandError('--book-test needs --customer (a test customer number).')
        if customer:
            rows += cc.probe_customer(customer, target)
        if opts.get('book_test'):
            if target == cc.TARGET_MANUAL:
                raise CommandError('--book-test is not available in manual mode: there is no CBS booking API.')
            if target == cc.TARGET_LIVE and not settings_ok:
                rows.append(cc._row('probe_booking', 'Test disbursement booking', False,
                                    'Skipped: fix the settings checks first.', 'blocker'))
            elif target == cc.TARGET_LIVE and not (cc.host_looks_like_test() or opts.get('force_test')):
                raise CommandError(
                    f'CBS host "{cc.cbs_host()}" does not look like a test system. '
                    'Booking a test loan on production CBS is refused. '
                    'Use --i-know-this-is-a-test-cbs only for a confirmed test CBS.'
                )
            else:
                rows.append(cc.probe_booking(customer, target))

        result = cc.summary(rows)
        if opts.get('json'):
            self.stdout.write(json.dumps({'target': target, **{k: v for k, v in result.items() if k != 'failed'}},
                                         default=str, indent=2))
        else:
            self.stdout.write(f'CBS cutover check — target: {target}' + (f' ({cc.cbs_host()})' if cc.cbs_host() else ''))
            for r in rows:
                mark = self.style.SUCCESS('PASS') if r['ok'] else (
                    self.style.ERROR('FAIL') if r['severity'] in ('blocker', 'high') else self.style.WARNING('WARN'))
                self.stdout.write(f'  {mark}  {r["label"]}: {r["detail"]}')
            line = f'{result["passed"]}/{result["total"]} passed'
            self.stdout.write(self.style.SUCCESS(f'Ready: {line}') if result['ok'] else self.style.ERROR(f'Not ready: {line}'))
        if not result['ok']:
            raise SystemExit(1)
