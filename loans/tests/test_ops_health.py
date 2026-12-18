"""Production readiness: health checks, alerts and what /static/ publishes."""
import os
import tempfile
import time
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.contrib.staticfiles import finders
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, TestCase, override_settings

from loans.management.commands import check_ops_health as ops


class StaticPublishingTests(SimpleTestCase):
    def test_presentation_folder_is_not_published(self):
        dirs = [str(d) for d in settings.STATICFILES_DIRS]
        self.assertFalse(any('presentation' in d for d in dirs), dirs)

    def test_sales_material_not_found_by_static_finders(self):
        for name in (
            'DECSI_Financial_Proposal.pdf',
            'Lion_Bank_AI_Credit_Intelligence_Proposal.pdf',
            'decsi_financial_proposal.html',
        ):
            self.assertIsNone(finders.find(name), name)

    def test_logo_used_by_templates_is_still_published(self):
        for name in ('brand/creditnexa_logo.png', 'brand/creditnexa_compact.png', 'favicon.ico'):
            self.assertIsNotNone(finders.find(name), name)


class BackupCheckTests(SimpleTestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _archive(self, name, age_hours):
        path = self.dir / name
        path.write_bytes(b'x')
        stamp = time.time() - age_hours * 3600
        os.utime(path, (stamp, stamp))
        return path

    def test_missing_folder_is_a_problem(self):
        self.assertIn('not mounted', ops.check_backups(self.dir / 'nope', 26))

    def test_empty_folder_is_a_problem(self):
        self.assertIn('No backup archives', ops.check_backups(self.dir, 26))

    def test_fresh_backup_passes(self):
        self._archive('decsi_backup_20261201_000000.tar.gz', 50)
        self._archive('decsi_backup_20261202_000000.tar.gz', 3)
        self.assertIsNone(ops.check_backups(self.dir, 26))

    def test_old_backup_is_a_problem(self):
        self._archive('decsi_backup_20261201_000000.tar.gz', 40)
        self.assertIn('40 hours old', ops.check_backups(self.dir, 26))

    def test_half_written_archive_is_ignored(self):
        self._archive('decsi_backup_20261201_000000.tar.gz.partial', 1)
        self.assertIn('No backup archives', ops.check_backups(self.dir, 26))

    def test_low_disk_is_a_problem(self):
        fake = mock.Mock(total=100, used=95, free=5)
        with mock.patch.object(ops.shutil, 'disk_usage', return_value=fake):
            self.assertIn('almost full', ops.check_disk(self.dir, 10, 'Backup'))
            self.assertIsNone(ops.check_disk(self.dir, 3, 'Backup'))


class OpsHealthCommandTests(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / 'state'
        env = mock.patch.dict(os.environ, {'OPS_ALERT_STATE_FILE': str(self.state)})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)

    def _run(self, **kwargs):
        with mock.patch('sys.stdout'):
            call_command('check_ops_health', **kwargs)

    def test_passes_with_recent_backup(self):
        backup = Path(self.tmp.name) / 'decsi_backup_20261201_000000.tar.gz'
        backup.write_bytes(b'x')
        with override_settings(OPS_BACKUP_DIR=self.tmp.name, MEDIA_ROOT=self.tmp.name):
            self._run(alert=True)
        self.assertEqual(len(mail.outbox), 0)

    @override_settings(ADMINS=[('ops', 'ops@example.invalid')], OPS_BACKUP_DIR='/no/such/dir')
    def test_alert_emails_admins_once_per_problem_set(self):
        with self.assertRaises(CommandError):
            self._run(alert=True)
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn('Backup folder', mail.outbox[0].body)
        with self.assertRaises(CommandError):
            self._run(alert=True)
        self.assertEqual(len(mail.outbox), 1, 'same problems should not email again within the repeat window')

    @override_settings(ADMINS=[], OPS_BACKUP_DIR='/no/such/dir')
    def test_no_admins_means_no_email(self):
        with self.assertRaises(CommandError):
            self._run(alert=True)
        self.assertEqual(len(mail.outbox), 0)


class ErrorEmailLoggingTests(SimpleTestCase):
    def test_server_errors_go_to_admins(self):
        handlers = settings.LOGGING['loggers']['django.request']['handlers']
        self.assertIn('mail_admins', handlers)
        self.assertEqual(
            settings.LOGGING['handlers']['mail_admins']['filters'], ['require_debug_false']
        )
