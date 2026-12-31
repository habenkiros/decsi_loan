"""
Front link: the external front and the core, each with its own database.

One test process plays both servers: code inside ``self.front()`` runs as
CREDITNEXA_ROLE=front against the second test database; ``self.core()`` runs as
the core against the default one. The core reaches the front only through the
signed HTTP endpoints (a test transport hands requests to Django's test client).
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import tempfile
import time
from decimal import Decimal

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import Client, TestCase, override_settings

from frontlink import roles, signing
from frontlink.client import FrontClient, LinkError
from frontlink.models import CoreOutbox, FrontOutbox, LinkLog, LinkState, ProcessedItem
from frontlink.worker import run_cycle

FRONT_DB = 'front'
BASE = 'https://front.test'
SECRET = 'test-link-secret-' + 'x' * 32
PNG = (
    b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01'
    b'\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00'
    b'\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82'
)


def front_transport(method, url, headers, body, timeout):
    """Hand a core request to the front's views (as the front, on the front's database)."""
    assert url.startswith(BASE), url
    path = url[len(BASE):]
    meta = {'HTTP_' + k.upper().replace('-', '_'): v for k, v in headers.items() if k != 'Content-Type'}
    with roles.as_role(roles.FRONT, db_alias=FRONT_DB):
        c = Client()
        if method == 'GET':
            resp = c.get(path, **meta)
        else:
            resp = c.post(path, data=body, content_type='application/json', **meta)
        content = b''.join(resp.streaming_content) if getattr(resp, 'streaming', False) else resp.content
    return resp.status_code, dict(resp.items()), content


@override_settings(
    FRONTLINK_SECRET=SECRET, FRONTLINK_URL=BASE, FRONTLINK_PUBLIC_URL='https://apply.test',
    FRONTLINK_ALLOWED_IPS='', DECSI_BASE_URL='', FAYDA_BASE_URL='',
    DECSI_AUTO_QUEUE_ON_PAID=False,
)
class LinkTestBase(TestCase):
    databases = {'default', FRONT_DB}

    def front(self):
        return roles.as_role(roles.FRONT, db_alias=FRONT_DB)

    def core(self):
        return roles.as_role(roles.CORE)

    def setUp(self):
        from applicant_portal.models import ApplicantPortalSettings
        from loans.models import (
            Branch, CollateralType, District, LoanApplicationDocumentType, LoanCategory,
            LoanCategoryDocumentRequirement,
        )

        # Own media folder per test (parallel workers must not delete each other's files).
        self.media = tempfile.mkdtemp(prefix='frontlink-media-')
        self.addCleanup(shutil.rmtree, self.media, True)
        media = self.settings(MEDIA_ROOT=self.media)
        media.enable()
        self.addCleanup(media.disable)
        self.client_link = FrontClient(transport=front_transport, base=BASE)
        ApplicantPortalSettings.objects.update_or_create(pk=1, defaults={
            'enabled': True, 'processing_fee_etb': Decimal('0'), 'require_customer_lookup': False,
        })
        self.district = District.objects.create(name='FL District')
        self.branch = Branch.objects.create(name='FL Branch', district=self.district)
        self.category = LoanCategory.objects.create(name='FL Product', appraisal_mode=LoanCategory.MODE_MSME)
        self.collateral = CollateralType.objects.create(name='FL Collateral')
        self.doc_type = LoanApplicationDocumentType.objects.create(
            name='FL National ID', order=1, is_required=True, allowed_extensions='pdf,png,jpg',
        )
        LoanCategoryDocumentRequirement.objects.create(
            category=self.category, document_type=self.doc_type, is_required=True, order=1,
        )

    # ------------------------------------------------------------------ helpers
    def cycle(self, **kw):
        with self.core():
            return run_cycle(self.client_link, wait=0, **kw)

    def send_reference(self):
        from frontlink.core_publish import refresh_reference

        with self.core():
            refresh_reference(force=True)
        return self.cycle()

    def make_front_application(self, *, paid=True, phone='0911222333'):
        from applicant_portal.models import ApplicantAccount, OnlineApplication, OnlineApplicationDocument

        with self.front():
            account = ApplicantAccount.objects.create(
                full_name='Abeba Front', phone_number=phone, customer_number='CN-' + phone,
                password_hash='x', preferred_language='en',
            )
            app = OnlineApplication.objects.create(
                applicant=account, applicant_name='Abeba Front', phone_number=phone,
                category_id=self.category.pk, branch_id=self.branch.pk, collateral_id=self.collateral.pk,
                amount_requested=Decimal('25000'), reason='Shop stock', status=OnlineApplication.STATUS_PAYMENT,
                processing_fee_amount=Decimal('0') if paid else Decimal('50'),
                payment_status=OnlineApplication.PAY_WAIVED if paid else OnlineApplication.PAY_UNPAID,
            )
            OnlineApplicationDocument.objects.create(
                application=app, document_type_id=self.doc_type.pk, original_filename='id.png',
                file=SimpleUploadedFile('id.png', PNG, content_type='image/png'),
            )
        return app

    def submit_on_front(self, app):
        from applicant_portal.services import submit_online_application

        with self.front():
            app.refresh_from_db()
            return submit_online_application(app)


class ReferenceTests(LinkTestBase):
    def test_reference_rows_reach_the_front_with_the_same_ids(self):
        from loans.models import Branch, LoanCategoryDocumentRequirement

        out = self.send_reference()
        self.assertNotIn('error', out)
        with self.front():
            self.assertEqual(Branch.objects.get(pk=self.branch.pk).name, 'FL Branch')
            self.assertTrue(LoanCategoryDocumentRequirement.objects.filter(category_id=self.category.pk).exists())
            caps = LinkState.get().capabilities
        self.assertIn('customer_api_live', caps)
        with self.core():
            msg = CoreOutbox.objects.get(kind=CoreOutbox.KIND_REFERENCE)
        self.assertEqual(msg.status, CoreOutbox.ST_SENT)
        self.assertEqual(msg.payload, {})

    def test_unchanged_reference_is_not_resent(self):
        from frontlink.core_publish import refresh_reference

        self.send_reference()
        with self.core():
            self.assertFalse(refresh_reference())
            self.branch.name = 'FL Branch renamed'
            self.branch.save()
            self.assertTrue(refresh_reference())

    def test_branch_deleted_on_core_goes_from_front(self):
        from loans.models import Branch, District

        extra = Branch.objects.create(name='FL Gone', district=self.district)
        self.send_reference()
        with self.front():
            self.assertTrue(Branch.objects.filter(pk=extra.pk).exists())
        extra.delete()
        self.send_reference()
        with self.front():
            self.assertFalse(Branch.objects.filter(pk=extra.pk).exists())
            self.assertTrue(District.objects.filter(pk=self.district.pk).exists())


class SubmitTests(LinkTestBase):
    def setUp(self):
        super().setUp()
        self.send_reference()

    def test_submit_round_trip(self):
        from applicant_portal.models import ApplicantNotification, OnlineApplication
        from applicant_portal.status import build_applicant_status
        from loans.models import LoanRequest, LoanRequestDocument

        app = self.make_front_application()
        self.assertIsNone(self.submit_on_front(app))
        with self.front():
            app.refresh_from_db()
            self.assertEqual(app.front_state, OnlineApplication.FRONT_SENDING)
            self.assertTrue(app.in_bank)
            self.assertEqual(build_applicant_status(app).headline, 'Sending to DECSI')
            self.assertEqual(FrontOutbox.objects.filter(kind=FrontOutbox.KIND_SUBMIT).count(), 1)

        out = self.cycle()
        self.assertEqual(out['processed'], 1, out)

        loan = LoanRequest.objects.get(online_application__public_id=app.public_id)
        self.assertEqual(loan.source_channel, LoanRequest.SOURCE_ONLINE)
        self.assertEqual(loan.branch_id, self.branch.pk)
        doc = LoanRequestDocument.objects.get(loan_request=loan)
        with doc.file.open('rb') as fh:
            self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), hashlib.sha256(PNG).hexdigest())

        with self.front():
            app.refresh_from_db()
            self.assertEqual(app.front_state, OnlineApplication.FRONT_RECEIVED)
            self.assertEqual(app.queue_id, loan.loan_request_id)
            self.assertIsNone(app.loan_request_id)
            # Front copies of documents are gone once the core holds them; the list stays.
            d = app.documents.get()
            self.assertFalse(d.file)
            self.assertEqual(d.original_filename, 'id.png')
            status = build_applicant_status(app)
            self.assertEqual(status.queue_id, loan.loan_request_id)
            self.assertTrue(status.is_submitted)
            # The core's "loan requested" notice arrived, shown and sent by the front.
            self.assertTrue(ApplicantNotification.objects.filter(account=app.applicant, kind='success').exists())
            item = FrontOutbox.objects.get(kind=FrontOutbox.KIND_SUBMIT)
            self.assertEqual(item.status, FrontOutbox.ST_DONE)
        # The core never kept a login for the applicant.
        from applicant_portal.models import ApplicantAccount
        self.assertEqual(ApplicantAccount.objects.get(public_id=app.applicant.public_id).password_hash, '!front')

    def test_repeat_delivery_does_not_make_a_second_loan(self):
        from loans.models import LoanRequest

        app = self.make_front_application()
        self.submit_on_front(app)
        from frontlink.core_process import process

        with self.core():
            [row] = self.client_link.pull(wait=0)
            first = process(row, self.client_link)
            # The ack was lost: the front offers it again.
            ProcessedItem.objects.all().delete()
            second = process(row, self.client_link)
        self.assertTrue(first[0] and second[0])
        self.assertEqual(first[2]['queue_id'], second[2]['queue_id'])
        self.assertEqual(LoanRequest.objects.filter(online_application__public_id=app.public_id).count(), 1)

    def test_core_refusal_returns_the_application_with_the_reason(self):
        from applicant_portal.models import ApplicantNotification, OnlineApplication

        app = self.make_front_application(paid=False)
        # Slip past the front's own check (as if the rules differ): the core must refuse.
        with self.front():
            OnlineApplication.objects.filter(pk=app.pk).update(
                status=OnlineApplication.STATUS_SUBMITTED, front_state=OnlineApplication.FRONT_SENDING)
            FrontOutbox.objects.create(kind=FrontOutbox.KIND_SUBMIT, ref=str(app.public_id))
        self.cycle()
        with self.front():
            app.refresh_from_db()
            self.assertEqual(app.front_state, OnlineApplication.FRONT_FAILED)
            self.assertIn('processing fee', app.front_error)
            self.assertFalse(app.in_bank)
            self.assertTrue(app.is_editable)
            self.assertTrue(ApplicantNotification.objects.filter(account=app.applicant, kind='warn').exists())
            self.assertEqual(FrontOutbox.objects.get(kind=FrontOutbox.KIND_SUBMIT).status, FrontOutbox.ST_FAILED)
        problem = ProcessedItem.objects.get()
        self.assertTrue(problem.permanent)

    def test_damaged_file_is_retried_not_refused(self):
        from applicant_portal.models import OnlineApplication
        from frontlink import front_payload

        app = self.make_front_application()
        self.submit_on_front(app)
        real = front_payload.submit_payload

        def tampered(application):
            data = real(application)
            for f in data['files']:
                f['sha256'] = '0' * 64
            return data

        with self.settings():
            front_payload.submit_payload = tampered
            try:
                self.cycle()
            finally:
                front_payload.submit_payload = real
        with self.front():
            app.refresh_from_db()
            item = FrontOutbox.objects.get(kind=FrontOutbox.KIND_SUBMIT)
            self.assertEqual(app.front_state, OnlineApplication.FRONT_SENDING)
            self.assertEqual(item.status, FrontOutbox.ST_PENDING)
            self.assertIn('checksum', item.error)
            self.assertIsNotNone(item.lease_until)  # waits before the next try
        self.cycle()
        with self.front():
            self.assertEqual(FrontOutbox.objects.get(pk=item.pk).attempts, 1)
            FrontOutbox.objects.filter(pk=item.pk).update(lease_until=None)  # the pause is over
        self.cycle()  # next round succeeds
        with self.front():
            app.refresh_from_db()
            self.assertEqual(app.front_state, OnlineApplication.FRONT_RECEIVED)

    def test_status_follows_the_loan(self):
        from applicant_portal.schedule import build_repayment_schedule
        from applicant_portal.status import build_applicant_status
        from loans.models import LoanRequest

        app = self.make_front_application()
        self.submit_on_front(app)
        self.cycle()
        loan = LoanRequest.objects.get(online_application__public_id=app.public_id)
        loan.committee_status = LoanRequest.COMMITTEE_APPROVED
        loan.committee_final_amount = Decimal('20000')
        loan.save()
        self.cycle(state_cache={})
        with self.front():
            app.refresh_from_db()
            status = build_applicant_status(app)
            self.assertTrue(status.is_loan_approved)
            self.assertIn('20,000', status.amount_approved)
            self.assertFalse(build_repayment_schedule(app).available)
            self.assertIn('en', app.core_snapshot['languages'])
            self.assertIn('ti', app.core_snapshot['languages'])

    def test_withdraw_goes_through_the_core(self):
        from applicant_portal.models import OnlineApplication
        from applicant_portal.services import withdraw_application
        from loans.models import LoanRequest

        app = self.make_front_application()
        self.submit_on_front(app)
        self.cycle()
        with self.front():
            app.refresh_from_db()
            withdraw_application(app, reason='Found other funds')
            app.refresh_from_db()
            self.assertIsNotNone(app.withdraw_requested_at)
            self.assertNotEqual(app.status, OnlineApplication.STATUS_CANCELLED)
        self.cycle()
        core_app = OnlineApplication.objects.get(public_id=app.public_id)
        self.assertEqual(core_app.status, OnlineApplication.STATUS_CANCELLED)
        self.assertEqual(LoanRequest.objects.get(pk=core_app.loan_request_id).status, 'Rejected')
        with self.front():
            app.refresh_from_db()
            self.assertEqual(app.status, OnlineApplication.STATUS_CANCELLED)
            self.assertIsNone(app.withdraw_requested_at)

    def test_withdraw_refused_once_branch_started(self):
        from applicant_portal.models import ApplicantNotification, OnlineApplication
        from applicant_portal.services import withdraw_application
        from loans.models import LoanRequest

        app = self.make_front_application()
        self.submit_on_front(app)
        self.cycle()
        LoanRequest.objects.filter(online_application__public_id=app.public_id).update(queue_approved=True)
        with self.front():
            app.refresh_from_db()
            withdraw_application(app)
        self.cycle()
        with self.front():
            app.refresh_from_db()
            self.assertNotEqual(app.status, OnlineApplication.STATUS_CANCELLED)
            self.assertIsNone(app.withdraw_requested_at)
            self.assertTrue(ApplicantNotification.objects.filter(
                account=app.applicant, title='Withdrawal not possible').exists())


class LookupTests(LinkTestBase):
    def test_customer_lookup_answered_by_the_core(self):
        from frontlink import remote

        self.send_reference()
        with self.front():
            item_id = remote.request('customer.lookup', customer_number='C-1001', require=False)
            self.assertEqual(remote.answer(item_id), (False, None))
        self.cycle()
        with self.front():
            ready, result = remote.answer(item_id)
            self.assertTrue(ready)
            profile, msg = result['value']
            self.assertEqual(profile['customer_number'], 'C-1001')
            # The answer holds personal data: read once, then gone.
            self.assertFalse(FrontOutbox.objects.filter(pk=item_id).exists())

    def test_front_services_use_the_core(self):
        from frontlink import core_process
        from loans.services import customer, fayda

        self.send_reference()
        calls = []

        def fake_call(name, **args):
            calls.append(name)
            with self.core():
                value = core_process.RPC[name](**args)
            from frontlink.serial import jsonable
            return jsonable(value)

        from frontlink import remote
        real = remote.call
        remote.call = fake_call
        try:
            with self.front():
                profile, _msg = customer.portal_customer_lookup('C-2002', require=False)
                ok, _m, extra = fayda.send_otp(fayda.SAMPLE_FIN)
                self.assertFalse(fayda.fayda_api_is_live())
        finally:
            remote.call = real
        self.assertEqual(profile['customer_number'], 'C-2002')
        self.assertEqual(calls, ['customer.lookup', 'fayda.send_otp'])
        self.assertIn('challenge_id', extra)

    @override_settings(FRONTLINK_LOOKUP_WAIT=0.3)
    def test_no_answer_in_time_says_so_and_withdraws_the_lookup(self):
        from loans.services.customer import portal_customer_lookup

        with self.front():
            started = time.monotonic()
            profile, msg = portal_customer_lookup('C-3003', require=False)
            self.assertLess(time.monotonic() - started, 3)
            self.assertIsNone(profile)
            self.assertIn('not answering', msg)
            self.assertFalse(FrontOutbox.objects.filter(kind=FrontOutbox.KIND_RPC).exists())

    def test_old_lookup_is_not_answered(self):
        from datetime import timedelta
        from django.utils import timezone
        from frontlink import remote

        with self.front():
            item_id = remote.request('fayda.send_otp', fin='123456789012')
            FrontOutbox.objects.filter(pk=item_id).update(created_at=timezone.now() - timedelta(minutes=5))
        self.cycle()
        with self.front():
            ready, result = remote.answer(item_id)
        self.assertTrue(ready)
        self.assertFalse(result['ok'])


class SecurityTests(LinkTestBase):
    def _raw(self, method, path, headers, body=b''):
        meta = {'HTTP_' + k.upper().replace('-', '_'): v for k, v in headers.items()}
        with self.front():
            c = Client()
            if method == 'GET':
                return c.get(path, **meta)
            return c.post(path, data=body, content_type='application/json', **meta)

    def test_unsigned_request_refused(self):
        resp = self._raw('POST', '/frontlink/pull/', {}, b'{}')
        self.assertEqual(resp.status_code, 403)
        with self.front():
            self.assertTrue(LinkLog.objects.filter(direction=LinkLog.DIR_REFUSED).exists())

    def test_replay_refused(self):
        body = b'{"wait": 0}'
        headers = signing.sign('POST', '/frontlink/pull/', body)
        self.assertEqual(self._raw('POST', '/frontlink/pull/', headers, body).status_code, 200)
        self.assertEqual(self._raw('POST', '/frontlink/pull/', headers, body).status_code, 403)

    def test_wrong_secret_and_old_timestamp_refused(self):
        body = b'{}'
        with self.settings(FRONTLINK_SECRET='another-secret-' + 'y' * 32):
            headers = signing.sign('POST', '/frontlink/pull/', body)
        self.assertEqual(self._raw('POST', '/frontlink/pull/', headers, body).status_code, 403)
        old = signing.sign('POST', '/frontlink/pull/', body, now=time.time() - 3600)
        self.assertEqual(self._raw('POST', '/frontlink/pull/', old, body).status_code, 403)

    def test_tampered_body_refused(self):
        headers = signing.sign('POST', '/frontlink/pull/', b'{"wait": 0}')
        self.assertEqual(self._raw('POST', '/frontlink/pull/', headers, b'{"wait": 5}').status_code, 403)

    @override_settings(FRONTLINK_ALLOWED_IPS='203.0.113.7')
    def test_address_not_allowed(self):
        with self.assertRaises(LinkError):
            self.client_link.health()

    def test_endpoints_do_not_exist_off_the_front(self):
        body = b'{}'
        headers = signing.sign('POST', '/frontlink/pull/', body)
        meta = {'HTTP_' + k.upper().replace('-', '_'): v for k, v in headers.items()}
        with self.core():
            self.assertEqual(Client().post('/frontlink/pull/', data=body, content_type='application/json',
                                           **meta).status_code, 404)

    def test_health(self):
        data = self.client_link.health()
        self.assertEqual(data['role'], 'front')


class RoleGateTests(LinkTestBase):
    def test_front_serves_only_digital_apply(self):
        with self.front():
            c = Client()
            self.assertEqual(c.get('/hub/').status_code, 404)
            self.assertEqual(c.get('/collateral/').status_code, 404)
            self.assertEqual(c.get('/admin/').status_code, 404)
            self.assertIn(c.get('/').status_code, (200, 302, 503))
            self.assertEqual(c.get('/healthz/').status_code, 200)

    def test_core_sends_applicants_to_the_front(self):
        with self.core():
            c = Client()
            resp = c.get('/login/?next=/home/')
            self.assertEqual(resp.status_code, 302)
            self.assertEqual(resp['Location'], 'https://apply.test/login/?next=/home/')
            self.assertEqual(c.post('/payments/adopay/webhook/').status_code, 404)
            self.assertNotEqual(c.get('/hub/').status_code, 404)

    def test_all_role_unchanged(self):
        self.assertEqual(roles.role(), roles.ALL)
        resp = Client().get('/login/')
        self.assertNotEqual(resp.status_code, 302)


class HubPageTests(LinkTestBase):
    def test_front_link_page(self):
        from django.contrib.auth import get_user_model

        admin = get_user_model().objects.create_superuser('fl-admin', 'fl@example.test', 'pw-12345-Abc!')
        self.send_reference()
        with self.core():
            c = Client()
            c.force_login(admin)
            resp = c.get('/hub/front_link/')
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, 'Last good contact')
            resp = c.post('/hub/front_link/', {'action': 'reference'})
            self.assertEqual(resp.status_code, 302)
        resp = Client()
        resp.force_login(admin)
        self.assertContains(resp.get('/hub/front_link/'), 'Not in use')


class MoveOverTests(LinkTestBase):
    def test_export_on_hub_import_on_front(self):
        from applicant_portal.models import (
            ApplicantAccount, ApplicantNotification, OnlineApplication, OnlineApplicationDocument,
        )
        from applicant_portal.services import submit_online_application

        acct = ApplicantAccount.objects.create(full_name='Moved Person', phone_number='0911555666',
                                               customer_number='CN-MOVED', password_hash='pbkdf2_sha256$fake',
                                               preferred_language='en')
        draft = OnlineApplication.objects.create(
            applicant=acct, applicant_name='Moved Person', phone_number='0911555666',
            category=self.category, branch=self.branch, collateral=self.collateral,
            amount_requested=Decimal('9000'), reason='Draft', status=OnlineApplication.STATUS_DOCUMENTS,
        )
        OnlineApplicationDocument.objects.create(
            application=draft, document_type=self.doc_type, original_filename='id.png',
            file=SimpleUploadedFile('id.png', PNG, content_type='image/png'),
        )
        sent = OnlineApplication.objects.create(
            applicant=acct, applicant_name='Moved Person', phone_number='0911555666',
            category=self.category, branch=self.branch, collateral=self.collateral,
            amount_requested=Decimal('12000'), reason='Submitted', status=OnlineApplication.STATUS_PAYMENT,
            payment_status=OnlineApplication.PAY_WAIVED,
        )
        OnlineApplicationDocument.objects.create(
            application=sent, document_type=self.doc_type, original_filename='id2.png',
            file=SimpleUploadedFile('id2.png', PNG, content_type='image/png'),
        )
        loan = submit_online_application(sent)
        path = os.path.join(self.media, 'moveover.zip')
        call_command('frontlink_moveover', 'export', path, stdout=io.StringIO())
        with self.front():
            call_command('frontlink_moveover', 'import', path, stdout=io.StringIO())
            moved = ApplicantAccount.objects.get(public_id=acct.public_id)
            self.assertEqual(moved.password_hash, 'pbkdf2_sha256$fake')
            d = OnlineApplication.objects.get(public_id=draft.public_id)
            self.assertFalse(d.in_bank)
            with d.documents.get().file.open('rb') as fh:
                self.assertEqual(fh.read(), PNG)
            s = OnlineApplication.objects.get(public_id=sent.public_id)
            self.assertEqual(s.front_state, OnlineApplication.FRONT_RECEIVED)
            self.assertEqual(s.queue_id, loan.loan_request_id)
            self.assertTrue(s.core_snapshot.get('languages'))
            self.assertTrue(ApplicantNotification.objects.filter(account=moved).exists())


class CleanupTests(LinkTestBase):
    def test_old_drafts_and_lookups_removed_on_front(self):
        from datetime import timedelta
        from django.utils import timezone
        from applicant_portal.models import OnlineApplication

        self.send_reference()
        app = self.make_front_application()
        with self.front():
            OnlineApplication.objects.filter(pk=app.pk).update(
                status=OnlineApplication.STATUS_DOCUMENTS, payment_status=OnlineApplication.PAY_UNPAID,
                updated_at=timezone.now() - timedelta(days=200))
            FrontOutbox.objects.create(kind=FrontOutbox.KIND_RPC, ref='x',
                                       created_at=timezone.now() - timedelta(hours=2))
            call_command('frontlink_cleanup', stdout=io.StringIO())
            self.assertFalse(OnlineApplication.objects.filter(pk=app.pk).exists())
            self.assertFalse(FrontOutbox.objects.filter(kind=FrontOutbox.KIND_RPC).exists())
