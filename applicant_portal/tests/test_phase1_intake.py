"""Proposal gap plan, Phase 1: queue labels, product info, intake CSV, reminders."""
import csv
import io
import tempfile
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from applicant_portal.models import ApplicantNotification, ApplicantPortalSettings, OnlineApplication
from applicant_portal.reminders import due_applications, send_due_reminders
from applicant_portal.tests import test_flow as _flow
from loans.models import LoanCategory, LoanRequest

User = get_user_model()


class _PortalFixture(TestCase):
    # Reuse the portal fixture without importing the test class (it would run twice).
    setUp = _flow.ApplicantPortalFlowTests.setUp
    _register = _flow.ApplicantPortalFlowTests._register

    def _start_app(self):
        self._register()
        self.client.post(reverse('applicant_portal:apply_start'))
        app = OnlineApplication.objects.get()
        app.category = self.category
        app.branch = self.branch
        app.applicant_name = 'Amanuel Applicant'
        app.save()
        return app


@override_settings(MFA_REQUIRED=False)
class QueueLabelTests(_PortalFixture):
    def test_portal_menu_says_book_a_consultation(self):
        res = self.client.get(reverse('branch_queue:join'))
        self.assertContains(res, 'Book a consultation')
        self.assertContains(res, 'This is not a loan application')
        self.assertNotContains(res, '>Branch queue<')

    def test_staff_screens_name_each_queue(self):
        bm = User.objects.create_user(
            username='p1_bm', password='x', role='branch_manager', phone_number='0911700001',
            branch=self.branch, district=self.district,
        )
        self.client.force_login(bm)
        board = self.client.get(reverse('branch_queue:board'))
        self.assertContains(board, 'Consultation queue')
        self.assertContains(board, 'queue-kind-note')
        intake = self.client.get(reverse('online_loan_intake'))
        self.assertContains(intake, 'Loan intake queue')
        self.assertContains(intake, 'consultation queue')


@override_settings(MFA_REQUIRED=False)
class ProductInfoTests(_PortalFixture):
    def test_details_step_carries_editable_product_info(self):
        self.category.applicant_summary = 'Working capital for small traders.'
        self.category.applicant_eligibility = '- Aged 18 or over\n\nTrading licence'
        self.category.applicant_notes = 'Up to 24 months'
        self.category.save()
        app = self._start_app()
        res = self.client.get(reverse('applicant_portal:apply_details', args=[app.public_id]))
        self.assertContains(res, 'id="ap-product-info"')
        info = res.context['product_info'][str(self.category.pk)]
        self.assertContains(res, 'id="ap-product-data"')
        self.assertEqual(info['summary'], 'Working capital for small traders.')
        self.assertEqual(info['eligibility'], ['Aged 18 or over', 'Trading licence'])
        self.assertEqual(info['notes'], ['Up to 24 months'])
        self.assertEqual(
            info['documents'],
            [{'name': 'AP National ID', 'required': True}, {'name': 'AP Optional Letter', 'required': False}],
        )

    def test_superuser_edits_product_info(self):
        admin = User.objects.create_superuser(
            username='p1_admin', password='x', phone_number='0911700009', email='a@example.invalid',
        )
        self.client.force_login(admin)
        res = self.client.post(reverse('edit_loan_category', args=[self.category.pk]), {
            'name': self.category.name,
            'appraisal_mode': LoanCategory.MODE_MSME,
            'lending_model': LoanCategory.LENDING_INDIVIDUAL,
            'processing_fee_etb': '0',
            'applicant_summary': 'Edited summary',
            'applicant_eligibility': 'Line one',
            'applicant_notes': '',
        })
        self.assertEqual(res.status_code, 302)
        self.category.refresh_from_db()
        self.assertEqual(self.category.applicant_summary, 'Edited summary')


@override_settings(MFA_REQUIRED=False)
class IntakeCsvTests(_PortalFixture):
    def _loan(self, lrid, branch, *, name='Normal Name', when=None, source=LoanRequest.SOURCE_STAFF):
        return LoanRequest.objects.create(
            loan_request_id=lrid, applicant_name=name, phone_number='0911000099',
            amount_requested=Decimal('5000'), reason='x', category=self.category, branch=branch,
            collateral=self.collateral, source_channel=source, date_requested=when or timezone.now(),
        )

    def _csv(self, **params):
        res = self.client.get(reverse('intake_queue_csv'), params)
        self.assertEqual(res.status_code, 200)
        self.assertIn('attachment;', res['Content-Disposition'])
        text = res.content.decode('utf-8-sig')
        return list(csv.reader(io.StringIO(text)))

    def test_branch_user_gets_only_todays_loans_in_their_branch(self):
        self._loan('HK-T-1', self.branch)
        self._loan('HK-T-2', self.branch_other)
        self._loan('HK-T-3', self.branch, when=timezone.now() - timedelta(days=2))
        lo = User.objects.create_user(
            username='p1_lo', password='x', role='loan_officer', phone_number='0911700002',
            branch=self.branch, district=self.district,
        )
        self.client.force_login(lo)
        rows = self._csv()
        self.assertEqual(rows[0][0], 'Queue ID')
        self.assertEqual([r[0] for r in rows[1:]], ['HK-T-1'])

    def test_head_office_sees_all_branches_and_can_pick_a_day(self):
        self._loan('HK-T-1', self.branch)
        self._loan('HK-T-2', self.branch_other, source=LoanRequest.SOURCE_ONLINE)
        old_day = timezone.now() - timedelta(days=2)
        self._loan('HK-T-3', self.branch, when=old_day)
        head = User.objects.create_user(
            username='p1_ch', password='x', role='credit_head', phone_number='0911700003',
        )
        self.client.force_login(head)
        self.assertEqual(sorted(r[0] for r in self._csv()[1:]), ['HK-T-1', 'HK-T-2'])
        self.assertEqual([r[0] for r in self._csv(source='online')[1:]], ['HK-T-2'])
        day = timezone.localtime(old_day).date().isoformat()
        self.assertEqual([r[0] for r in self._csv(date=day)[1:]], ['HK-T-3'])

    def test_formulas_in_names_are_neutralised(self):
        self._loan('HK-T-9', self.branch, name='=HYPERLINK("http://x")')
        head = User.objects.create_user(
            username='p1_ch2', password='x', role='credit_head', phone_number='0911700004',
        )
        self.client.force_login(head)
        rows = self._csv()
        self.assertEqual(rows[1][1], '\'=HYPERLINK("http://x")')

    def test_roles_without_intake_access_are_refused(self):
        eng = User.objects.create_user(
            username='p1_eng', password='x', role='engineer', phone_number='0911700005',
            branch=self.branch,
        )
        self.client.force_login(eng)
        res = self.client.get(reverse('intake_queue_csv'))
        self.assertNotEqual(res.status_code, 200)


class ReminderTests(_PortalFixture):
    def _age(self, app, hours):
        OnlineApplication.objects.filter(pk=app.pk).update(updated_at=timezone.now() - timedelta(hours=hours))

    def test_reminder_lists_missing_documents_once_per_window(self):
        app = self._start_app()
        app.applicant.email = 'applicant@example.invalid'
        app.applicant.save()
        self._age(app, 49)
        self.assertEqual(send_due_reminders(), 1)
        note = ApplicantNotification.objects.get(application=app)
        self.assertIn('AP National ID', note.message)
        self.assertNotIn('AP Optional Letter', note.message)
        self.assertEqual(len(mail.outbox), 1)
        app.refresh_from_db()
        self.assertEqual(app.reminder_count, 1)
        self.assertLess(app.updated_at, timezone.now() - timedelta(hours=48), 'reminder must not count as activity')
        # Same hour: no repeat
        self.assertEqual(send_due_reminders(), 0)
        # After the repeat gap, a second reminder
        OnlineApplication.objects.filter(pk=app.pk).update(last_reminder_at=timezone.now() - timedelta(hours=73))
        self.assertEqual(send_due_reminders(), 1)

    def test_stops_at_max_count_and_can_be_switched_off(self):
        app = self._start_app()
        self._age(app, 100)
        OnlineApplication.objects.filter(pk=app.pk).update(reminder_count=3)
        self.assertFalse(due_applications().exists())
        OnlineApplication.objects.filter(pk=app.pk).update(reminder_count=0)
        ApplicantPortalSettings.objects.filter(pk=1).update(reminder_after_hours=0)
        self.assertFalse(due_applications().exists())

    @override_settings(MEDIA_ROOT=tempfile.mkdtemp(prefix='p1-media-'))
    def test_recent_or_complete_applications_are_left_alone(self):
        app = self._start_app()
        self._age(app, 5)
        self.assertEqual(send_due_reminders(), 0)
        # Old but with all required documents uploaded: nothing to remind
        from django.core.files.uploadedfile import SimpleUploadedFile
        from applicant_portal.models import OnlineApplicationDocument

        OnlineApplicationDocument.objects.create(
            application=app, document_type=self.dt_id,
            file=SimpleUploadedFile('id.png', self.png_bytes, content_type='image/png'),
        )
        self._age(app, 100)
        self.assertEqual(send_due_reminders(), 0)

    def test_command_runs(self):
        out = io.StringIO()
        call_command('send_apply_reminders', stdout=out)
        self.assertIn('Missing-document reminders sent: 0', out.getvalue())
