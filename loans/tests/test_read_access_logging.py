"""Who opened which loan file / document goes to the security log (access review finding 7)."""

import shutil
import tempfile
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from loans import models, security

User = get_user_model()
LOG = models.SecurityAuditLog


class ReadAccessLoggingTests(TestCase):
    def setUp(self):
        self.media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.media, ignore_errors=True)
        self.override = override_settings(MEDIA_ROOT=self.media)
        self.override.enable()
        self.addCleanup(self.override.disable)

        district = models.District.objects.create(name='Read Dist')
        branch = models.Branch.objects.create(name='Read Branch', district=district)
        category = models.LoanCategory.objects.create(name='Read Cat')
        collateral = models.CollateralType.objects.create(name='Read Coll')
        doc_type = models.LoanApplicationDocumentType.objects.create(name='Read ID', order=1)
        self.bm = User.objects.create_user(
            username='read_bm', password='x', phone_number='0914000001',
            role='branch_manager', branch=branch, district=district,
        )
        self.loans = [
            models.LoanRequest.objects.create(
                loan_request_id=f'LR-READ-{i}', applicant_name='Read Applicant',
                phone_number='0914000010', amount_requested=Decimal('50000'), reason='WC',
                category=category, collateral=collateral, branch=branch, district=district,
            )
            for i in (1, 2)
        ]
        self.doc = models.LoanRequestDocument.objects.create(
            loan_request=self.loans[0], document_type=doc_type, uploaded_by=self.bm,
            file=SimpleUploadedFile('id.pdf', b'%PDF-1.4 read', content_type='application/pdf'),
        )
        self.client = Client()
        self.client.force_login(self.bm)

    def _events(self, evt):
        return LOG.objects.filter(event_type=evt, username='read_bm')

    def test_loan_view_logged_once_per_window(self):
        url = reverse('loan_request_detail', args=[self.loans[0].pk])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.client.get(url)
        evs = self._events(LOG.EVT_LOAN_VIEWED)
        self.assertEqual(evs.count(), 1)
        self.assertEqual(evs.get().detail['loan_ref'], 'LR-READ-1')
        self.client.get(reverse('loan_request_detail', args=[self.loans[1].pk]))
        self.assertEqual(self._events(LOG.EVT_LOAN_VIEWED).count(), 2)

    def test_repeat_logged_after_window(self):
        url = reverse('loan_request_detail', args=[self.loans[0].pk])
        with mock.patch.object(security, 'READ_LOG_REPEAT_MINUTES', 0):
            self.client.get(url)
            self.client.get(url)
        self.assertEqual(self._events(LOG.EVT_LOAN_VIEWED).count(), 2)

    def test_refused_view_not_logged_as_viewed(self):
        other = User.objects.create_user(
            username='read_far_bm', password='x', phone_number='0914000002',
            role='branch_manager',
            branch=models.Branch.objects.create(
                name='Far Branch', district=models.District.objects.create(name='Far Dist'),
            ),
        )
        c = Client()
        c.force_login(other)
        c.get(reverse('loan_request_detail', args=[self.loans[0].pk]))
        self.assertFalse(LOG.objects.filter(event_type=LOG.EVT_LOAN_VIEWED, username='read_far_bm').exists())

    def test_document_file_logged(self):
        url = reverse('serve_loan_document_inline', args=[self.loans[0].pk, self.doc.pk])
        res = self.client.get(url + '?download=1')
        self.assertEqual(res.status_code, 200)
        ev = self._events(LOG.EVT_FILE_OPENED).get()
        self.assertEqual(ev.detail['kind'], 'loan_document')
        self.assertEqual(ev.detail['loan_ref'], 'LR-READ-1')
        self.assertTrue(ev.detail['download'])

    def test_media_file_logged_for_staff_only(self):
        rel = self.doc.file.name
        self.assertEqual(self.client.get('/media/' + rel).status_code, 200)
        ev = self._events(LOG.EVT_FILE_OPENED).get()
        self.assertEqual(ev.detail['kind'], 'media')
        self.assertEqual(ev.detail['ref'], rel)
        Client().get('/media/' + rel)  # anonymous → login redirect, nothing logged
        self.assertEqual(LOG.objects.filter(event_type=LOG.EVT_FILE_OPENED).count(), 1)

    def test_events_listed_in_security_log_filter(self):
        labels = dict(LOG.EVT_CHOICES)
        self.assertEqual(labels[LOG.EVT_LOAN_VIEWED], 'Loan file viewed')
        self.assertEqual(labels[LOG.EVT_FILE_OPENED], 'Document / file opened')
