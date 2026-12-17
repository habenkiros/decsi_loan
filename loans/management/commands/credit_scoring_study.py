"""Run the Phase 6 credit scoring study (spike) and write its outputs.

    python manage.py credit_scoring_study --out /app/backups/scoring_study

Writes, into --out:
- study_dataset.csv   de-identified rows (pseudonymous ids; no names, phones or loan numbers)
- study_results.json  metrics and verdict
- study_results.md    short readable report
Prints the verdict. Changes nothing in the database; the scorecard stays in production.
"""

import csv
import json
from pathlib import Path

from django.core.management.base import BaseCommand

from loans.scoring_study import render_markdown, run_study


class Command(BaseCommand):
    help = 'Credit scoring study: backtest the scorecard and (with enough data) a logistic-regression challenger.'

    def add_arguments(self, parser):
        parser.add_argument('--out', help='Folder for the dataset and report. Omit to print the report only.')

    def handle(self, *args, **opts):
        result = run_study()
        report = render_markdown(result)
        out = opts.get('out')
        if out:
            folder = Path(out)
            folder.mkdir(parents=True, exist_ok=True)
            rows = result['rows']
            fields = sorted({k for r in rows for k in r}, key=lambda k: (k not in ('id', 'disbursed_month'), k))
            with open(folder / 'study_dataset.csv', 'w', newline='', encoding='utf-8') as fh:
                writer = csv.DictWriter(fh, fieldnames=fields)
                writer.writeheader()
                writer.writerows(rows)
            summary = {k: v for k, v in result.items() if k != 'rows'}
            (folder / 'study_results.json').write_text(json.dumps(summary, indent=2, default=str), encoding='utf-8')
            (folder / 'study_results.md').write_text(report, encoding='utf-8')
            self.stdout.write(f'Wrote {len(rows)} rows and the report to {folder}')
        else:
            self.stdout.write(report)
        self.stdout.write(self.style.SUCCESS(f'Verdict: {result["verdict"]}'))
