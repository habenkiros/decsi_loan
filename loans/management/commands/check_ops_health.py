"""Hourly server health check: database, backups, disk space, license.

    python manage.py check_ops_health            # print the report
    python manage.py check_ops_health --alert    # also email ADMINS when something is wrong

Exits 1 when any check fails, so it also works from cron or a monitor.
Alert emails repeat at most every OPS_ALERT_REPEAT_HOURS (default 12) while the
same problems last, and are sent again at once when the set of problems changes.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional, Tuple

from django.conf import settings
from django.core.mail import mail_admins
from django.core.management.base import BaseCommand, CommandError
from django.db import connection

LICENSE_WARN_DAYS = 14


def check_database() -> Optional[str]:
    try:
        connection.ensure_connection()
        with connection.cursor() as cursor:
            cursor.execute('SELECT 1')
            cursor.fetchone()
    except Exception as exc:  # noqa: BLE001 - report any failure
        return f'Database is not reachable: {str(exc)[:200]}'
    return None


def newest_backup(backup_dir: Path) -> Optional[Tuple[Path, float]]:
    newest = None
    for path in backup_dir.glob('decsi_backup_*.tar.gz'):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if newest is None or mtime > newest[1]:
            newest = (path, mtime)
    return newest


def check_backups(backup_dir: Path, max_age_hours: int, now: Optional[float] = None) -> Optional[str]:
    if not backup_dir.is_dir():
        return f'Backup folder {backup_dir} is not mounted or does not exist.'
    found = newest_backup(backup_dir)
    if not found:
        return f'No backup archives found in {backup_dir}.'
    path, mtime = found
    age_hours = ((now or time.time()) - mtime) / 3600
    if age_hours > max_age_hours:
        when = datetime.fromtimestamp(mtime).strftime('%Y-%m-%d %H:%M')
        return (
            f'Newest backup {path.name} is {age_hours:.0f} hours old (made {when}); '
            f'expected one at least every {max_age_hours} hours.'
        )
    return None


def check_disk(path: Path, min_free_percent: int, label: str) -> Optional[str]:
    if not path.exists():
        return None
    usage = shutil.disk_usage(path)
    free_percent = usage.free * 100 / usage.total if usage.total else 100
    if free_percent < min_free_percent:
        free_gb = usage.free / 1024 ** 3
        return f'{label} disk is almost full: {free_percent:.1f}% free ({free_gb:.1f} GB).'
    return None


def check_license() -> Optional[str]:
    from loans.licensing import get_license_status

    status = get_license_status(force_refresh=True)
    if not status.enforced:
        return None
    if not status.ok_to_run:
        return f'License blocks the system: {status.message or status.note}'
    if status.grace:
        return f'License has expired and is in its grace period: {status.message or status.note}'
    days = status.days_remaining
    if days is not None and days <= LICENSE_WARN_DAYS:
        return f'License expires in {days} days ({status.expires_on}). Ask Seqela for a renewal key.'
    return None


def run_checks() -> List[str]:
    problems = []
    backup_dir = Path(getattr(settings, 'OPS_BACKUP_DIR', '/backups'))
    min_free = int(getattr(settings, 'OPS_MIN_FREE_DISK_PERCENT', 10))
    for result in (
        check_database(),
        check_backups(backup_dir, int(getattr(settings, 'OPS_BACKUP_MAX_AGE_HOURS', 26))),
        check_disk(Path(settings.MEDIA_ROOT), min_free, 'Uploads (media)'),
        check_disk(backup_dir, min_free, 'Backup'),
        check_license(),
    ):
        if result:
            problems.append(result)
    return problems


def _should_send(problems: List[str], state_file: Path, repeat_hours: float) -> bool:
    digest = hashlib.sha256('\n'.join(sorted(problems)).encode()).hexdigest()
    try:
        last_digest, last_sent = state_file.read_text().split()
        if last_digest == digest and time.time() - float(last_sent) < repeat_hours * 3600:
            return False
    except (OSError, ValueError):
        pass
    try:
        state_file.write_text(f'{digest} {time.time()}')
    except OSError:
        pass
    return True


class Command(BaseCommand):
    help = 'Check database, backups, disk space and license; optionally email ADMINS.'

    def add_arguments(self, parser):
        parser.add_argument('--alert', action='store_true', help='Email ADMINS when a check fails.')

    def handle(self, *args, **options):
        problems = run_checks()
        if not problems:
            self.stdout.write(self.style.SUCCESS('All operations checks passed.'))
            return
        for problem in problems:
            self.stdout.write(self.style.ERROR(f'PROBLEM: {problem}'))
        if options['alert']:
            state_file = Path(os.getenv('OPS_ALERT_STATE_FILE', '') or Path(tempfile.gettempdir()) / 'decsi_ops_alert')
            repeat = float(os.getenv('OPS_ALERT_REPEAT_HOURS', '12') or '12')
            if not settings.ADMINS:
                self.stdout.write(self.style.WARNING('ADMINS is empty: no alert email sent.'))
            elif _should_send(problems, state_file, repeat):
                body = 'The hourly check on the DECSI Loan Hub server found:\n\n' + '\n'.join(
                    f'- {p}' for p in problems
                )
                mail_admins(f'{len(problems)} server problem(s)', body, fail_silently=True)
                self.stdout.write('Alert email sent to ADMINS.')
        raise CommandError(f'{len(problems)} check(s) failed.')
