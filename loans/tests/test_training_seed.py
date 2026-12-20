"""seed_training_data: one trainee seat with accounts and loans at every step."""
import csv
import os
import tempfile
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase

from branch_queue.models import QueueTicket
from group_lending.models import GroupMember, LoanGroup
from loans.management.commands.seed_training_data import SEAT_ROLES, STAGES
from loans.models import CustomUser, LoanAgreement, LoanNotification, LoanRequest

TEST_PW = 'Trn-unit-test-only-9!'


def _loan(code):
    return LoanRequest.objects.get(branch__name='Training Branch 01', reason__endswith=f'[training {code}]')


class TrainingSeedTests(TestCase):
    def test_refuses_without_training_flag(self):
        with self.assertRaises(CommandError):
            call_command('seed_training_data', '--seats', '1', stdout=StringIO())

    def test_one_seat_end_to_end(self):
        sheet = os.path.join(tempfile.mkdtemp(), 'seats.csv')
        with mock.patch.dict(os.environ, {'TRAINING_PASSWORD': TEST_PW}):
            call_command('seed_training_data', '--training-instance', '--seats', '1', '--sample-config',
                         '--sheet', sheet, stdout=StringIO())

        # Accounts: one per role, usable password, no two-factor yet, own branch.
        users = CustomUser.objects.filter(username__startswith='trn-', username__endswith='-01')
        self.assertEqual(users.count(), len(SEAT_ROLES))
        lo = CustomUser.objects.get(username='trn-lo-01')
        self.assertTrue(lo.check_password(TEST_PW))
        self.assertFalse(lo.mfa_enabled)
        self.assertEqual(lo.branch.name, 'Training Branch 01')
        self.assertTrue(CustomUser.objects.get(username='trn-admin-01').is_superuser)

        # One loan per stage, each where the exercise needs it.
        self.assertEqual(LoanRequest.objects.filter(branch__name='Training Branch 01').count(), len(STAGES))
        self.assertFalse(_loan('intake').operation_manager_approval)
        self.assertIsNone(_loan('assign').assigned_loan_officer)
        self.assertIsNone(_loan('eng-assign').assigned_engineer)
        self.assertEqual(_loan('qa').collateral_engineering_status, LoanRequest.ENG_COLLATERAL_PENDING)
        self.assertIsNone(_loan('appraisal').documents_reviewed_at)
        self.assertIsNone(_loan('risk').risk_reviewed_at)
        self.assertTrue(_loan('risk').documents_reviewed_at)
        self.assertEqual(_loan('vote-a').committee_status, LoanRequest.COMMITTEE_PENDING)
        self.assertEqual(_loan('post-approval').committee_status, LoanRequest.COMMITTEE_APPROVED)
        legal = _loan('legal-a')
        self.assertEqual(LoanAgreement.objects.filter(loan_request=legal).latest('pk').status, 'fully_signed')
        self.assertIsNone(legal.legal_cleared_at)
        self.assertTrue(_loan('fin-ready').ready_for_disbursement_at)
        self.assertFalse(_loan('fin-ready').finance_disbursement_approval)
        self.assertIsNone(_loan('fin-not-ready').schedule_confirmed_at)
        self.assertTrue(_loan('disburse').finance_disbursement_approval)
        self.assertIsNone(_loan('disburse').disbursed_at)
        self.assertTrue(_loan('disbursed').disbursed_at)
        self.assertEqual(_loan('declined').committee_status, LoanRequest.COMMITTEE_DECLINED)

        # Group-loan and queue exercises; trainees start with an empty bell.
        group = LoanGroup.objects.get(branch__name='Training Branch 01')
        self.assertEqual(GroupMember.objects.filter(group=group).count(), 5)
        self.assertEqual(QueueTicket.objects.filter(branch__name='Training Branch 01').count(), 3)
        self.assertFalse(LoanNotification.objects.filter(user=lo, is_read=False).exists())

        with open(sheet, encoding='utf-8') as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), len(STAGES))
        self.assertEqual(rows[0]['Sign in as'], 'trn-coop-01')

        # A plain re-run adds nothing and keeps the password.
        with mock.patch.dict(os.environ, {'TRAINING_PASSWORD': ''}):
            call_command('seed_training_data', '--training-instance', '--seats', '1', stdout=StringIO())
        self.assertEqual(LoanRequest.objects.filter(branch__name='Training Branch 01').count(), len(STAGES))
        lo.refresh_from_db()
        self.assertTrue(lo.check_password(TEST_PW))

        # --reset clears the seat (and two-factor) before rebuilding.
        lo.mfa_enabled = True
        lo.save(update_fields=['mfa_enabled'])
        with mock.patch.dict(os.environ, {'TRAINING_PASSWORD': TEST_PW}):
            call_command('seed_training_data', '--training-instance', '--seats', '1', '--reset',
                         '--only-accounts', stdout=StringIO())
        self.assertFalse(LoanRequest.objects.filter(branch__name='Training Branch 01').exists())
        self.assertFalse(LoanGroup.objects.filter(branch__name='Training Branch 01').exists())
        lo.refresh_from_db()
        self.assertFalse(lo.mfa_enabled)
