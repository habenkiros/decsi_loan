"""Moving MFA secrets to a new SECRET_KEY (reencrypt_mfa_secrets)."""

import os
from io import StringIO
from unittest.mock import patch

import pyotp
from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase, override_settings

from loans.models import SecurityAuditLog
from loans.security import _fernet_for, decrypt_mfa_secret, reencrypt_mfa_secrets, user_mfa_secret

User = get_user_model()
OLD_KEY = 'old-test-secret-key-' + 'x' * 40
NEW_KEY = 'new-test-secret-key-' + 'y' * 40


def _encrypt(key, plain):
    return _fernet_for(key).encrypt(plain.encode()).decode()


@override_settings(SECRET_KEY=NEW_KEY)
class ReencryptMfaSecretsTests(TestCase):
    def setUp(self):
        self.secret_a = pyotp.random_base32()
        self.secret_b = pyotp.random_base32()
        self.secret_c = pyotp.random_base32()
        self.old_user = User.objects.create_user(
            username='mfa_old', password='x', mfa_enabled=True,
            mfa_secret_encrypted=_encrypt(OLD_KEY, self.secret_a),
        )
        self.new_user = User.objects.create_user(
            username='mfa_new', password='x', mfa_enabled=True,
            mfa_secret_encrypted=_encrypt(NEW_KEY, self.secret_b),
        )
        self.plain_user = User.objects.create_user(
            username='mfa_plain', password='x', mfa_enabled=True, mfa_secret_encrypted=self.secret_c,
        )
        self.no_mfa = User.objects.create_user(username='no_mfa', password='x')

    def test_new_key_alone_breaks_mfa(self):
        """Why the command exists: after the swap the old ciphertext is not a usable secret."""
        self.assertNotEqual(user_mfa_secret(self.old_user), self.secret_a)

    def test_dry_run_writes_nothing(self):
        before = self.old_user.mfa_secret_encrypted
        r = reencrypt_mfa_secrets(OLD_KEY)
        self.assertFalse(r['applied'])
        self.assertEqual((r['checked'], r['reencrypted'], r['already_new'], r['plaintext'], r['unreadable']),
                         (3, 1, 1, 1, 0))
        self.old_user.refresh_from_db()
        self.assertEqual(self.old_user.mfa_secret_encrypted, before)
        self.assertFalse(SecurityAuditLog.objects.filter(event_type=SecurityAuditLog.EVT_MFA_KEY_ROTATED).exists())

    def test_apply_moves_secrets_and_codes_work(self):
        r = reencrypt_mfa_secrets(OLD_KEY, apply=True)
        self.assertTrue(r['applied'])
        for user, secret in ((self.old_user, self.secret_a), (self.new_user, self.secret_b),
                             (self.plain_user, self.secret_c)):
            user.refresh_from_db()
            self.assertNotEqual(user.mfa_secret_encrypted, secret)  # stored encrypted
            self.assertEqual(decrypt_mfa_secret(user.mfa_secret_encrypted), secret)
            self.assertTrue(pyotp.TOTP(user_mfa_secret(user)).verify(pyotp.TOTP(secret).now()))
        log = SecurityAuditLog.objects.get(event_type=SecurityAuditLog.EVT_MFA_KEY_ROTATED)
        self.assertEqual(log.detail['reencrypted'], 1)
        self.assertNotIn(self.secret_a, str(log.detail))

    def test_rerun_is_safe(self):
        reencrypt_mfa_secrets(OLD_KEY, apply=True)
        r = reencrypt_mfa_secrets(OLD_KEY, apply=True)
        self.assertEqual((r['reencrypted'], r['already_new'], r['plaintext'], r['unreadable']), (0, 3, 0, 0))

    def test_wrong_old_key_reports_users_and_leaves_them(self):
        before = self.old_user.mfa_secret_encrypted
        r = reencrypt_mfa_secrets('some-other-key-' + 'z' * 40, apply=True)
        self.assertEqual(r['unreadable'], 1)
        self.assertEqual(r['unreadable_users'], ['mfa_old'])
        self.old_user.refresh_from_db()
        self.assertEqual(self.old_user.mfa_secret_encrypted, before)

    def test_rejects_same_or_empty_key(self):
        with self.assertRaises(ValueError):
            reencrypt_mfa_secrets(NEW_KEY)
        with self.assertRaises(ValueError):
            reencrypt_mfa_secrets('')

    def test_command_reads_key_from_environment(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop('OLD_SECRET_KEY', None)
            with self.assertRaises(CommandError):
                call_command('reencrypt_mfa_secrets')
        out = StringIO()
        with patch.dict(os.environ, {'OLD_SECRET_KEY': OLD_KEY}):
            call_command('reencrypt_mfa_secrets', stdout=out)
        self.assertIn('DRY RUN', out.getvalue())
        self.old_user.refresh_from_db()
        self.assertNotEqual(decrypt_mfa_secret(self.old_user.mfa_secret_encrypted), self.secret_a)

        out = StringIO()
        with patch.dict(os.environ, {'PREV_KEY': OLD_KEY}):
            call_command('reencrypt_mfa_secrets', '--apply', '--old-key-env', 'PREV_KEY', stdout=out)
        self.assertIn('APPLIED', out.getvalue())
        self.assertNotIn(self.secret_a, out.getvalue())
        self.old_user.refresh_from_db()
        self.assertEqual(decrypt_mfa_secret(self.old_user.mfa_secret_encrypted), self.secret_a)
