"""Management report: scope, filters, figures and Excel export."""
import io
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from openpyxl import load_workbook

from loans import management_report as mr
from loans import models

User = get_user_model()


class ManagementReportTests(TestCase):
    def setUp(self):
        d1 = models.District.objects.create(name='MR North')
        d2 = models.District.objects.create(name='MR South')
        self.b1 = models.Branch.objects.create(name='MR North Branch', district=d1)
        self.b2 = models.Branch.objects.create(name='MR South Branch', district=d2)
        self.cat = models.LoanCategory.objects.create(name='MR Product')
        self.coll = models.CollateralType.objects.create(name='MR Building')
        self.ceo = User.objects.create_user(username='mr_ceo', password='x', role='ceo', phone_number='0918000001')
        self.dm = User.objects.create_user(
            username='mr_dm', password='x', role='district_manager', district=d1, phone_number='0918000002',
        )
        self.officer = User.objects.create_user(
            username='mr_lo', password='x', role='loan_officer', branch=self.b1, district=d1,
            phone_number='0918000003',
        )
        self.n = 0
        # North: 2 disbursed (one 31–60 days late), 1 declined, 1 in committee.
        self.mk(self.b1, '100000', committee='committee_approved', disbursed=True, gender='Female')
        self.mk(self.b1, '300000', committee='committee_approved', disbursed=True, arrears='dpd_60', gender='Male')
        self.mk(self.b1, '50000', committee='committee_declined', gender='Female')
        self.mk(self.b1, '800000', committee='pending_committee')
        # South: 1 approved, not disbursed.
        self.mk(self.b2, '200000', committee='committee_approved', sector='agriculture')

    def mk(self, branch, amount, committee='', disbursed=False, arrears='current', gender=None, sector=None):
        self.n += 1
        loan = models.LoanRequest.objects.create(
            loan_request_id=f'MR-{self.n}', applicant_name='MR', phone_number='0918000099',
            amount_requested=Decimal(amount), reason='WC', category=self.cat, collateral=self.coll,
            branch=branch, district=branch.district, assigned_loan_officer=self.officer,
        )
        models.LoanRequest.objects.filter(pk=loan.pk).update(
            committee_status=committee,
            disbursement_status='disbursed' if disbursed else '',
            arrears_status=arrears,
        )
        if gender or sector:
            models.LoanRequestBasicInfo.objects.create(loan_request=loan, gender=gender, economic_sector=sector)
        return loan

    def report(self, user, **params):
        return mr.management_report(mr.management_queryset(user, params))

    def test_headline_and_par(self):
        r = self.report(self.ceo)
        h, q = r['headline'], r['quality']
        self.assertEqual(h['applications'], 5)
        self.assertEqual(h['approved'], 3)
        self.assertEqual(h['decided'], 4)
        self.assertEqual(h['approval_rate'], 75.0)
        self.assertEqual(h['disbursed'], 2)
        self.assertEqual(h['disbursed_amount'], 400000.0)
        self.assertEqual(q['par30']['count'], 1)
        self.assertEqual(q['par30']['rate'], 75.0)  # 300k of 400k disbursed
        self.assertEqual(q['par90']['count'], 0)

    def test_district_manager_sees_own_district_only(self):
        r = self.report(self.dm)
        self.assertEqual(r['headline']['applications'], 4)
        self.assertEqual([row['label'] for row in r['compare']['district']], ['MR North'])

    def test_compare_tables(self):
        c = self.report(self.ceo)['compare']
        north = next(row for row in c['district'] if row['label'] == 'MR North')
        self.assertEqual((north['applications'], north['approved'], north['par30_rate']), (4, 2, 75.0))
        genders = {row['label']: row['applications'] for row in c['gender']}
        self.assertEqual(genders, {'Female': 2, 'Male': 1, 'Not recorded': 2})
        sizes = {row['key']: row['applications'] for row in c['size']}
        self.assertEqual(sizes['micro'], 1)  # 50,000 itself is micro (up to and including)
        self.assertEqual(sizes['branch'], 4)
        self.assertEqual(sizes['district'], 0)

    def test_filters(self):
        self.assertEqual(self.report(self.ceo, gender='Female')['headline']['applications'], 2)
        self.assertEqual(self.report(self.ceo, gender='unknown')['headline']['applications'], 2)
        self.assertEqual(self.report(self.ceo, sector='agriculture')['headline']['applications'], 1)
        self.assertEqual(self.report(self.ceo, stage='disbursed')['headline']['applications'], 2)
        self.assertEqual(self.report(self.ceo, arrears_status='dpd_60')['headline']['applications'], 1)
        self.assertEqual(self.report(self.ceo, amount_min='250000')['headline']['applications'], 2)
        self.assertEqual(self.report(self.ceo, size_band='micro')['headline']['applications'], 1)
        self.assertEqual(self.report(self.ceo, officer_id=str(self.officer.pk))['headline']['applications'], 5)
        self.assertEqual(self.report(self.ceo, amount_min='not-a-number')['headline']['applications'], 5)

    def test_filter_cannot_widen_scope(self):
        # A district manager asking for the other district still sees nothing outside their own.
        r = self.report(self.dm, district_id=str(self.b2.district_id))
        self.assertLessEqual(r['headline']['applications'], 4)
        self.assertNotIn('MR South', [row['label'] for row in r['compare']['district']])

    def test_page_and_excel(self):
        self.client.force_login(self.ceo)
        resp = self.client.get(reverse('management_report'), {'gender': 'Female'})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Gender: Female')
        self.assertContains(resp, f'href="{reverse("management_report")}" class="nav-link"')
        x = self.client.get(reverse('management_report_excel'), {'gender': 'Female'})
        self.assertEqual(x.status_code, 200)
        wb = load_workbook(io.BytesIO(x.content))
        self.assertIn('By district', wb.sheetnames)
        self.assertIn('Portfolio quality', wb.sheetnames)
        summary = {row[0]: row[1] for row in wb['Summary'].iter_rows(values_only=True) if row and row[0]}
        self.assertEqual(summary['Applications'], 2)
        self.assertIn('Gender: Female', summary['Filters'])

    def test_branch_manager_no_menu_link_but_scoped_page(self):
        bm = User.objects.create_user(
            username='mr_bm', password='x', role='branch_manager', branch=self.b2,
            district=self.b2.district, phone_number='0918000004',
        )
        self.client.force_login(bm)
        resp = self.client.get(reverse('management_report'))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.context['report']['headline']['applications'], 1)
        # Branch managers can open it (scoped) but it isn't in their menu.
        self.assertNotContains(resp, f'href="{reverse("management_report")}" class="nav-link"')
