"""Peer checks: outliers against similar loans, copied figures, limit edge, officer patterns, where they show."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import models
from loans.agent_tools import dispatch_tool
from loans.committee_memo import gather_facts, rule_questions
from loans.peer_checks import PeerIndex, findings_for_row, officer_patterns, peer_findings

User = get_user_model()


@override_settings(AGENT_LLM_PROVIDER='stub', OPENAI_API_KEY='', MFA_REQUIRED=False, MFA_REQUIRED_ROLES=[])
class PeerCheckTests(TestCase):
    def setUp(self):
        self.district = models.District.objects.create(name='Peer District')
        self.branch = models.Branch.objects.create(name='Peer Branch', district=self.district)
        self.far = models.Branch.objects.create(name='Peer Far Branch',
                                                district=models.District.objects.create(name='Peer Far District'))
        self.cat = models.LoanCategory.objects.create(name='Peer Cat')
        self.coll = models.CollateralType.objects.create(name='Peer Coll')
        n = iter(range(100, 999))
        mk = lambda u, role, **kw: User.objects.create_user(username=u, password='x', role=role,
                                                            phone_number=f'0918{next(n):06d}', **kw)
        self.lo = mk('p_lo', 'loan_officer', branch=self.branch, first_name='Ruth')
        self.lo2 = mk('p_lo2', 'loan_officer', branch=self.branch, first_name='Dawit')
        self.risk = mk('p_risk', 'risk_compliance')
        self.bm_far = mk('p_bm_far', 'branch_manager', branch=self.far)
        self.root = User.objects.create_superuser(username='p_root', password='x', phone_number='0918000001')
        self.k = 0
        # Ten ordinary trade loans: income 100k-127k, costs and cover in the usual range, all different.
        self.normal = [self.loan(self.lo2, income=100000 + i * 3000) for i in range(10)]

    def loan(self, officer, income=100000, dscr=None, cover=None, phone=None, name=None, copy_of=None, **kw):
        self.k += 1
        loan = models.LoanRequest.objects.create(
            loan_request_id=f'PEER-{self.k:04d}', applicant_name=name or f'Applicant {self.k}',
            phone_number=phone or f'0915{self.k:06d}', amount_requested=Decimal('300000'), reason='Stock',
            category=self.cat, collateral=self.coll, branch=officer.branch, district=officer.branch.district,
            assigned_loan_officer=officer, operation_manager_approval=True, **kw)
        models.LoanRequestBasicInfo.objects.create(loan_request=loan, economic_sector='Trade')
        if copy_of is not None:
            src = copy_of.appraisal
            figs = {f: getattr(src, f) for f in ('monthly_business_income', 'monthly_business_expenses',
                                                 'net_monthly_cashflow', 'cf_monthly_sales', 'cf_monthly_cogs',
                                                 'cf_monthly_rent', 'cf_monthly_salaries', 'collateral_total_value',
                                                 'dscr_annual', 'collateral_coverage_ratio')}
        else:
            j = self.k
            figs = dict(monthly_business_income=Decimal(income), monthly_business_expenses=Decimal(60000 + j * 1700),
                        net_monthly_cashflow=Decimal(income) - Decimal(60000 + j * 1700),
                        cf_monthly_sales=Decimal(income + j * 11), cf_monthly_cogs=Decimal(40000 + j * 900),
                        cf_monthly_rent=Decimal(5000 + j * 50), cf_monthly_salaries=Decimal(8000 + j * 70),
                        collateral_total_value=Decimal(600000 + j * 5000),
                        dscr_annual=Decimal(dscr if dscr is not None else 1.8 + (j % 5) / 10),
                        collateral_coverage_ratio=Decimal(cover if cover is not None else 1.6 + (j % 4) / 10))
        models.LoanAppraisal.objects.create(loan_request=loan, created_by=officer, **figs)
        return loan

    def titles(self, loan):
        return [f.title for f in peer_findings(loan)['findings']]

    def test_ordinary_file_has_nothing_unusual(self):
        d = peer_findings(self.normal[3])
        self.assertEqual(d['findings'], [])
        self.assertEqual(d['peer_count'], 9)
        self.assertEqual(d['peer_group'], 'Trade loans of similar size in Peer District')

    def test_income_far_above_similar_loans(self):
        big = self.loan(self.lo, income=600000)
        f = peer_findings(big)['findings'][0]
        self.assertEqual((f.code, f.severity), ('high_income', 'medium'))
        self.assertIn('ETB 600,000 against a median of', f.detail)
        self.assertIn('higher than 100% of them', f.detail)

    def test_copied_figures_but_not_repeat_loans(self):
        copy = self.loan(self.lo, copy_of=self.normal[0])
        self.assertIn('Same cash-flow figures as another applicant', self.titles(copy))
        self.assertIn('PEER-0001', peer_findings(copy)['findings'][0].detail)
        self.assertIn('Same cash-flow figures as another applicant', self.titles(self.normal[0]))
        # Same borrower coming back with the same figures is a repeat loan, not a copy.
        repeat = self.loan(self.lo, copy_of=self.normal[1], phone=self.normal[1].phone_number)
        self.assertNotIn('Same cash-flow figures as another applicant', self.titles(repeat))

    def test_limit_edge_and_officer_pattern(self):
        edge = [self.loan(self.lo, income=105000 + i * 2000, dscr=1.25, cover=1.05) for i in range(5)]
        self.assertIn('DSCR and collateral cover both just above the minimum', self.titles(edge[0]))
        patterns = officer_patterns(PeerIndex.build())
        self.assertEqual([p['officer'] for p in patterns], ['Ruth'])
        self.assertIn('100% of their files sit just above the DSCR or cover minimum (other officers 0%)',
                      patterns[0]['notes'][0])

    def test_shown_on_loan_memo_report_and_assist(self):
        copy = self.loan(self.lo, copy_of=self.normal[0], committee_status=models.LoanRequest.COMMITTEE_PENDING,
                         submitted_to_committee_at=timezone.now())
        c = Client()
        c.force_login(self.root)
        self.assertContains(c.get(reverse('loan_request_detail', args=[copy.pk])), 'Same cash-flow figures')
        self.assertIn('Same cash-flow figures as another applicant', ' '.join(rule_questions(gather_facts(copy))))

        url = reverse('peer_checks_report')
        c.force_login(self.risk)
        page = c.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, copy.loan_request_id)
        c.force_login(self.lo)
        self.assertEqual(c.get(url).status_code, 302)  # officers see their own file's checks, not the report
        c.force_login(self.bm_far)
        self.assertNotContains(c.get(url), copy.loan_request_id)  # other branch: out of scope

        one = dispatch_tool(self.lo, 'peer_checks', {'loan_code': copy.loan_request_id})
        self.assertTrue(one['ok'], one)
        self.assertEqual(one['findings'][0]['code'], 'copied_figures')
        self.assertFalse(dispatch_tool(self.lo, 'peer_checks', {})['ok'])
        many = dispatch_tool(self.risk, 'peer_checks', {})
        self.assertTrue(many['ok'], many)
        self.assertIn(copy.loan_request_id, [i['loan_request_id'] for i in many['items']])

        res = c.post(reverse('agent_chat_api'), data='{"message": "anything unusual about %s?"}' % copy.loan_request_id,
                     content_type='application/json')
        self.assertEqual(res.status_code, 200)
        c.force_login(self.lo)
        res = c.post(reverse('agent_chat_api'), data='{"message": "anything unusual about %s?"}' % copy.loan_request_id,
                     content_type='application/json')
        self.assertIn('Same cash-flow figures', res.content.decode())
