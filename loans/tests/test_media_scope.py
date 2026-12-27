"""/media/ files only for staff who can open the owning loan (access review finding 10)."""

import shutil
import tempfile
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings

from loans import models

User = get_user_model()


class MediaScopeTests(TestCase):
    def setUp(self):
        media = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)

        near = models.District.objects.create(name='Med Near')
        far = models.District.objects.create(name='Med Far')
        self.branch = models.Branch.objects.create(name='Med Branch', district=near)
        far_branch = models.Branch.objects.create(name='Med Far Branch', district=far)
        doc_type = models.LoanApplicationDocumentType.objects.create(name='Med ID', order=1)
        n = [0]

        def user(role, **kw):
            n[0] += 1
            return User.objects.create_user(
                username=f'med_{role}_{n[0]}', password='x', role=role,
                phone_number=f'09160000{n[0]:02d}', **kw,
            )

        self.own_bm = user('branch_manager', branch=self.branch, district=near)
        self.far_bm = user('branch_manager', branch=far_branch, district=far)
        self.officer = user('loan_officer', branch=self.branch, district=near)
        self.other_officer = user('loan_officer', branch=self.branch, district=near)
        self.engineer = user('engineer', branch=self.branch)
        self.risk = user('risk_compliance')
        self.legal = user('legal_officer')
        self.admin = user('admin')
        self.loan = models.LoanRequest.objects.create(
            loan_request_id='LR-MED-1', applicant_name='Med Applicant', phone_number='0916000099',
            amount_requested=Decimal('80000'), reason='WC',
            category=models.LoanCategory.objects.create(name='Med Cat'),
            collateral=models.CollateralType.objects.create(name='Med Coll'),
            branch=self.branch, district=near, assigned_loan_officer=self.officer,
        )
        self.kyc = models.LoanRequestDocument.objects.create(
            loan_request=self.loan, document_type=doc_type, uploaded_by=self.officer,
            file=SimpleUploadedFile('id.pdf', b'%PDF-1.4 kyc', content_type='application/pdf'),
        ).file.name
        self.legal_doc = models.LoanCollateralLegalDocument.objects.create(
            loan_request=self.loan, kind=models.LoanCollateralLegalDocument.KIND_CHOICES[0][0],
            file=SimpleUploadedFile('title.pdf', b'%PDF-1.4 deed', content_type='application/pdf'),
        ).file.name
        self.sample = models.LoanApplicationDocumentType.objects.create(
            name='Med Sample', order=2,
            reference_sample=SimpleUploadedFile('sample.pdf', b'%PDF-1.4 sample'),
        ).reference_sample.name

    def _status(self, user, rel):
        c = Client()
        if user:
            c.force_login(user)
        return c.get('/media/' + rel).status_code

    def test_loan_document_scoped_to_loan(self):
        self.assertEqual(self._status(self.own_bm, self.kyc), 200)
        self.assertEqual(self._status(self.officer, self.kyc), 200)
        self.assertEqual(self._status(self.risk, self.kyc), 200)
        self.assertEqual(self._status(self.admin, self.kyc), 200)
        self.assertEqual(self._status(self.far_bm, self.kyc), 404)
        self.assertEqual(self._status(self.other_officer, self.kyc), 404)
        self.assertEqual(self._status(self.engineer, self.kyc), 404)
        self.assertEqual(self._status(None, self.kyc), 302)  # login first

    def test_engineer_once_assigned(self):
        models.LoanRequest.objects.filter(pk=self.loan.pk).update(assigned_engineer=self.engineer)
        self.assertEqual(self._status(self.engineer, self.kyc), 200)

    def test_legal_desk_sees_legal_documents_only(self):
        self.assertEqual(self._status(self.legal, self.legal_doc), 200)
        self.assertEqual(self._status(self.legal, self.kyc), 404)
        self.assertEqual(self._status(self.far_bm, self.legal_doc), 404)

    def test_reference_samples_open_to_staff(self):
        self.assertEqual(self._status(self.far_bm, self.sample), 200)

    def test_unknown_folder_admin_only(self):
        from django.conf import settings
        import os
        os.makedirs(os.path.join(settings.MEDIA_ROOT, 'misc'), exist_ok=True)
        with open(os.path.join(settings.MEDIA_ROOT, 'misc', 'x.txt'), 'w') as fh:
            fh.write('x')
        self.assertEqual(self._status(self.risk, 'misc/x.txt'), 404)
        self.assertEqual(self._status(self.admin, 'misc/x.txt'), 200)
