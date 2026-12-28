"""Group lending: both models from group creation through to the committee."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse

from group_lending import services
from group_lending.models import (
    COHESION_ITEMS,
    GroupApplicationMember,
    GroupLoanApplication,
    GroupMember,
    LoanGroup,
)
from loans.models import (
    ApprovalCommitteeLevel,
    ApprovalCommitteeMemberRule,
    Branch,
    District,
    LoanApplicationDocumentType,
    LoanAppraisal,
    LoanCategory,
    LoanCategoryDocumentRequirement,
    LoanRequest,
    LoanRequestDocument,
)

User = get_user_model()
ALL_COHESION = [k for k, _ in COHESION_ITEMS]


@override_settings(ADOPAY_FORCE_MOCK=True)
class GroupLendingFlowTests(TestCase):
    def setUp(self):
        self.district = District.objects.create(name='GL Dist')
        self.branch = Branch.objects.create(name='GL Branch', district=self.district)
        self.other_branch = Branch.objects.create(name='GL Other', district=self.district)
        self.solidarity = LoanCategory.objects.create(
            name='Solidarity micro', lending_model=LoanCategory.LENDING_SOLIDARITY,
        )
        self.group_cat = LoanCategory.objects.create(
            name='Coop group loan', lending_model=LoanCategory.LENDING_GROUP,
        )
        self.guarantee_doc = LoanApplicationDocumentType.objects.create(name='Joint guarantee agreement', order=1)
        for cat in (self.solidarity, self.group_cat):
            LoanCategoryDocumentRequirement.objects.create(
                category=cat, document_type=self.guarantee_doc, is_required=True,
            )
        self.lo = User.objects.create_user(
            username='gl_lo', password='x', role='loan_officer',
            phone_number='0911500001', branch=self.branch, district=self.district,
        )
        self.bm = User.objects.create_user(
            username='gl_bm', password='x', role='branch_manager',
            phone_number='0911500002', branch=self.branch, district=self.district,
        )
        self.outsider = User.objects.create_user(
            username='gl_out', password='x', role='branch_manager',
            phone_number='0911500003', branch=self.other_branch, district=self.district,
        )
        level, _ = ApprovalCommitteeLevel.objects.update_or_create(
            key='branch',
            defaults={
                'name': 'Branch Committee', 'voter_scope': ApprovalCommitteeLevel.SCOPE_BRANCH,
                'sequence_order': 1, 'is_active': True, 'min_approvals_required': 1,
                'min_declines_required': 1, 'min_loan_amount': None, 'max_loan_amount': None,
            },
        )
        ApprovalCommitteeMemberRule.objects.filter(level=level).delete()
        ApprovalCommitteeMemberRule.objects.create(
            level=level, participant_type=ApprovalCommitteeMemberRule.PARTICIPANT_ROLE,
            role='branch_manager', is_active=True,
        )
        ApprovalCommitteeLevel.objects.exclude(pk=level.pk).update(is_active=False)

        self.group = LoanGroup.objects.create(name='Tsehay Women', branch=self.branch, kebele='Hawelti')
        self.members = [
            GroupMember.objects.create(
                group=self.group, full_name=name, phone_number=f'09115100{i:02d}',
                role=GroupMember.ROLE_LEADER if i == 0 else GroupMember.ROLE_MEMBER,
                savings_balance=Decimal('500'),
            )
            for i, name in enumerate(['Almaz', 'Birtukan', 'Selam'])
        ]

    def _open(self, category):
        return services.create_application(
            group=self.group, category=category, purpose='Petty trade', term_months=12,
            annual_rate_pct=Decimal('18'), officer=self.lo, user=self.lo,
            member_amounts={m.id: Decimal('6000') for m in self.members},
        )

    def _complete(self, app, *, recommended=Decimal('6000'), income=Decimal('5000')):
        lines = {
            line.id: {
                'monthly_income': income, 'monthly_expenses': Decimal('2000'),
                'other_debt_payments': Decimal('0'), 'recommended_amount': recommended,
            }
            for line in app.member_lines.all()
        }
        services.save_appraisal(app, lines=lines, cohesion=ALL_COHESION, recommendation='approve', comment='Good group')
        for line in app.member_lines.all():
            services.confirm_guarantee(line, self.lo)
        services.upload_group_document(
            app, document_type=self.guarantee_doc,
            uploaded_file=SimpleUploadedFile('guarantee.pdf', b'%PDF-1.4 test'), user=self.lo,
        )
        LoanRequestDocument.objects.filter(document_type=self.guarantee_doc).update(
            auth_status=LoanRequestDocument.AUTH_VERIFIED,
        )

    def test_solidarity_creates_one_loan_per_member(self):
        app = self._open(self.solidarity)
        loans = app.loan_requests()
        self.assertEqual(len(loans), 3)
        self.assertEqual({l.applicant_name for l in loans}, {'Almaz', 'Birtukan', 'Selam'})
        self.assertTrue(all(l.collateral.name == services.GUARANTEE_COLLATERAL_NAME for l in loans))
        self.assertEqual(services.group_application_for_loan(loans[0]), app)
        self.group.refresh_from_db()
        self.assertEqual(self.group.status, LoanGroup.STATUS_ACTIVE)

    def test_group_model_creates_one_loan_for_total(self):
        app = self._open(self.group_cat)
        loans = app.loan_requests()
        self.assertEqual(len(loans), 1)
        self.assertEqual(loans[0].amount_requested, Decimal('18000'))
        self.assertIn('group of 3', loans[0].applicant_name)
        self.assertEqual(loans[0].phone_number, self.members[0].phone_number)  # leader

    def test_needs_minimum_members(self):
        with self.assertRaises(ValueError):
            services.create_application(
                group=self.group, category=self.solidarity, purpose='x', term_months=12,
                annual_rate_pct=Decimal('18'), officer=self.lo, user=self.lo,
                member_amounts={self.members[0].id: Decimal('5000'), self.members[1].id: Decimal('5000')},
            )

    def test_individual_category_rejected(self):
        plain = LoanCategory.objects.create(name='Individual MSME')
        with self.assertRaises(ValueError):
            self._open(plain)

    def test_shared_document_copied_to_every_member_loan(self):
        app = self._open(self.solidarity)
        services.upload_group_document(
            app, document_type=self.guarantee_doc,
            uploaded_file=SimpleUploadedFile('g.pdf', b'%PDF-1.4 x'), user=self.lo,
        )
        for loan in app.loan_requests():
            self.assertTrue(loan.application_documents.filter(document_type=self.guarantee_doc).exists())

    def test_shared_document_does_not_open_fraud_case(self):
        from loans.models import ComplianceCase

        app = self._open(self.solidarity)
        services.upload_group_document(
            app, document_type=self.guarantee_doc,
            uploaded_file=SimpleUploadedFile('g.pdf', b'%PDF-1.4 shared'), user=self.lo,
        )
        self.assertFalse(ComplianceCase.objects.filter(summary__icontains='Duplicate document').exists())

    def test_same_file_on_another_loan_still_flagged(self):
        from django.core.files.base import ContentFile
        from loans.models import ComplianceCase
        from loans.services.document_auth import run_automated_document_checks

        app = self._open(self.solidarity)
        services.upload_group_document(
            app, document_type=self.guarantee_doc,
            uploaded_file=SimpleUploadedFile('g.pdf', b'%PDF-1.4 reused'), user=self.lo,
        )
        outside = LoanRequest.objects.create(
            loan_request_id='LR-OUTSIDE', applicant_name='Outsider', phone_number='0911999000',
            amount_requested=Decimal('1000'), reason='x', category=self.solidarity, branch=self.branch,
            collateral=services.guarantee_collateral_type(),
        )
        doc = LoanRequestDocument(loan_request=outside, document_type=self.guarantee_doc, original_filename='g.pdf')
        doc.file.save('g.pdf', ContentFile(b'%PDF-1.4 reused'), save=False)
        doc.save()
        run_automated_document_checks(doc)
        self.assertTrue(
            ComplianceCase.objects.filter(loan_request=outside, summary__icontains='Duplicate document').exists()
        )

    def test_blockers_list_missing_work(self):
        app = self._open(self.solidarity)
        errors = services.appraisal_blockers(app)
        joined = ' '.join(errors)
        self.assertIn('monthly income', joined)
        self.assertIn('joint guarantee not confirmed', joined)
        self.assertIn('cohesion', joined)
        self.assertIn('documents', joined)

    def test_low_capacity_blocks_approve(self):
        app = self._open(self.solidarity)
        self._complete(app, income=Decimal('2300'))  # surplus 300; installment ~590
        errors = services.appraisal_blockers(app)
        self.assertTrue(any('monthly surplus' in e for e in errors))

    def test_solidarity_finish_and_submit_to_committee(self):
        app = self._open(self.solidarity)
        self._complete(app, recommended=Decimal('5000'))
        self.assertEqual(services.finish_appraisal(app, self.lo), [])
        app.refresh_from_db()
        self.assertEqual(app.status, GroupLoanApplication.STATUS_APPRAISED)
        for loan in app.loan_requests():
            loan.refresh_from_db()
            self.assertIsNotNone(loan.appraisal_completed_at)
            self.assertEqual(LoanAppraisal.objects.get(loan_request=loan).amount_approved, Decimal('5000'))
        # Policy requires Risk & Compliance sign-off before committee; the group path respects it.
        self.assertTrue(any('Risk & Compliance' in e for e in services.submit_to_committee(app, self.lo)))
        from django.utils import timezone
        LoanRequest.objects.filter(pk__in=[l.pk for l in app.loan_requests()]).update(
            risk_reviewed_at=timezone.now(),
        )
        self.assertEqual(services.submit_to_committee(app, self.lo), [])
        app.refresh_from_db()
        self.assertEqual(app.status, GroupLoanApplication.STATUS_SUBMITTED)
        for loan in app.loan_requests():
            loan.refresh_from_db()
            self.assertEqual(loan.committee_status, LoanRequest.COMMITTEE_PENDING)

    def test_group_model_appraisal_uses_total(self):
        app = self._open(self.group_cat)
        self._complete(app, recommended=Decimal('5000'))
        self.assertEqual(services.finish_appraisal(app, self.lo), [])
        appraisal = LoanAppraisal.objects.get(loan_request=app.loan_request)
        self.assertEqual(appraisal.amount_approved, Decimal('15000'))

    def test_unpaid_fee_blocks_finish(self):
        self.solidarity.processing_fee_etb = Decimal('50')
        self.solidarity.save()
        app = self._open(self.solidarity)
        self._complete(app)
        errors = services.appraisal_blockers(app)
        self.assertTrue(any('processing fee' in e for e in errors))

    def test_other_branch_cannot_open_group(self):
        self.client.login(username='gl_out', password='x')
        resp = self.client.get(reverse('group_lending:group_detail', args=[self.group.pk]))
        self.assertEqual(resp.status_code, 404)

    def test_only_branch_and_district_managers_open_group_requests(self):
        from django.urls import reverse as r
        app = self._open(self.solidarity)
        urls = [r('group_lending:group_list'), r('group_lending:group_detail', args=[self.group.pk]),
                r('group_lending:application_detail', args=[app.pk])]
        n = iter(range(10, 99))
        for role in ('loan_officer', 'credit_loan_officer', 'accountant', 'cooperative_manager', 'credit_head',
                     'risk_compliance', 'ceo'):
            u = User.objects.create_user(username=f'gl_{role}', password='x', role=role, phone_number=f'09115009{next(n)}',
                                         branch=self.branch, district=self.district)
            self.client.force_login(u)
            for url in urls:
                resp = self.client.get(url)
                self.assertRedirects(resp, r('home'), fetch_redirect_response=False, msg_prefix=f'{role} {url}')
        dm = User.objects.create_user(username='gl_dm', password='x', role='district_manager',
                                      phone_number='0911500099', district=self.district)
        for manager in (self.bm, dm):
            self.client.force_login(manager)
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, 200, f'{manager.username} {url}')
        # The member loan's officer still works the file, but sees the group by name only.
        line = app.member_lines.first()
        self.client.force_login(self.lo)
        page = self.client.get(r('loan_request_detail', args=[line.loan_request_id]))
        self.assertContains(page, 'handled by the branch or district manager')
        self.assertNotContains(page, r('group_lending:application_detail', args=[app.pk]))

    def test_pages_render_and_start_via_ui(self):
        self.client.login(username='gl_bm', password='x')
        self.assertEqual(self.client.get(reverse('group_lending:group_list')).status_code, 200)
        detail = reverse('group_lending:group_detail', args=[self.group.pk])
        self.assertContains(self.client.get(detail), 'Tsehay Women')
        data = {
            'action': 'start_application',
            'a-category': self.solidarity.pk,
            'a-purpose': 'Grain trade',
            'a-term_months': '12',
            'a-annual_rate_pct': '18',
            'a-officer': self.lo.pk,
        }
        for m in self.members:
            data[f'amount_{m.pk}'] = '4000'
        resp = self.client.post(detail, data)
        app = GroupLoanApplication.objects.get(group=self.group)
        self.assertRedirects(resp, reverse('group_lending:application_detail', args=[app.pk]))
        page = self.client.get(reverse('group_lending:application_detail', args=[app.pk]))
        self.assertContains(page, 'Group cohesion')
        line = app.member_lines.first()
        self.client.post(
            reverse('group_lending:application_detail', args=[app.pk]),
            {'action': f'guarantee:{line.pk}', f'income_{line.pk}': '4000'},
        )
        line.refresh_from_db()
        self.assertIsNotNone(line.guarantee_confirmed_at)
        self.assertEqual(line.monthly_income, Decimal('4000'))
        loan_page = self.client.get(reverse('loan_request_detail', args=[line.loan_request_id]))
        self.assertContains(loan_page, 'simplified group appraisal')

    def test_installment_math(self):
        app = self._open(self.solidarity)
        line = GroupApplicationMember.objects.filter(application=app).first()
        line.recommended_amount = Decimal('12000')
        # 12000 + 18% × 1 year = 14160 / 12 months
        self.assertEqual(line.installment(), Decimal('1180.00'))

    # ---------------------------------------------------------------- page layout

    def test_group_pages_format_amounts_and_show_status_badges(self):
        self.members[0].savings_balance = Decimal('12500')
        self.members[0].save()
        app = self._open(self.solidarity)
        self.client.force_login(self.bm)

        html = self.client.get(reverse('group_lending:group_detail', args=[self.group.pk])).content.decode()
        self.assertIn('13,500.00', html)  # group savings: 12,500 + 500 + 500
        self.assertIn('12,500.00', html)
        self.assertIn('class="status-badge', html)
        self.assertIn('id="id_m-full_name"', html)  # add-member form uses the shared field layout
        self.assertNotIn('<p><label', html)

        html = self.client.get(reverse('group_lending:application_detail', args=[app.pk])).content.decode()
        self.assertIn('18,000.00', html)  # 3 × 6,000 requested
        self.assertIn('aria-current="page">Cycle 1', html)
        self.assertNotIn('18000.00', html)

    def test_group_list_shows_new_group_form_with_field_layout(self):
        self.client.force_login(self.bm)
        html = self.client.get(reverse('group_lending:group_list')).content.decode()
        self.assertIn('id="new-group"', html)
        self.assertIn('class="form-grid"', html)
        self.assertIn('Tsehay Women', html)
