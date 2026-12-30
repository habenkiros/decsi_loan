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
        from collateral.aftercare import tick as collateral_tick

        try:
            col = collateral_tick()  # after disbursement: expiry, coverage, revaluation timer
            self.stdout.write(
                f"collateral after disbursement: loans={col['loans']} alerts={col['alerts']} "
                f"revaluations_opened={col['revaluations']}"
            )
        except Exception as exc:  # never stop the loan age alerts
            self.stderr.write(f'collateral after-disbursement check failed: {exc}')
        from loans.cbs_import import process_folder, warn_if_stale

        try:
            got = process_folder()  # CBS loan files dropped in CBS_IMPORT_DIR
            if any(got.values()):
                self.stdout.write(f"cbs import folder: applied={got['applied']} failed={got['failed']} "
                                  f"already_applied={got['duplicates']}")
            if warn_if_stale():
                self.stdout.write('cbs figures are stale: Finance notified')
        except Exception as exc:
            self.stderr.write(f'cbs import folder failed: {exc}')
        from loans.collections_followup import refresh_all, send_due_sms

        try:
            got = refresh_all()  # collections stages, deadlines, promises
            sms = send_due_sms()
            self.stdout.write(f"collections: loans={got['loans']} late={got['late']} sms={sms['sent']}")
        except Exception as exc:
            self.stderr.write(f'collections follow-up failed: {exc}')
        from loans.provisioning import auto_month_end, refresh_all as classify_all

        try:
            got = classify_all()  # loan classification and provision
            self.stdout.write(f"classification: loans={got['loans']} changed={got['changed']} failed={got['failed']}")
            run = auto_month_end()
            if run is not None:
                self.stdout.write(f'month-end provisioning run prepared for {run.period_end}')
        except Exception as exc:
            self.stderr.write(f'classification failed: {exc}')
        from loans.early_warning import refresh_all as warn_all

        try:
            got = warn_all()  # early warning on current loans
            self.stdout.write(f"early warning: loans={got['loans']} flagged={got['flagged']} high={got['high']}")
        except Exception as exc:
            self.stderr.write(f'early warning failed: {exc}')
        from loans.repeat_loans import refresh_all as repeat_refresh

        try:
            got = repeat_refresh()  # repeat loans for good payers
            self.stdout.write(f"repeat loans: checked={got['checked']} eligible={got['eligible']} "
                              f"invited={got['invited']}")
        except Exception as exc:
            self.stderr.write(f'repeat loan check failed: {exc}')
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
