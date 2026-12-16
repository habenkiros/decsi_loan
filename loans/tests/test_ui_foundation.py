"""UI foundation and app shell: fonts, amounts, sidebar menu, header search."""

from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from loans.models import Branch, CollateralType, District, LoanCategory, LoanRequest

User = get_user_model()


class UiFoundationTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='UI Dist')
        branch = Branch.objects.create(name='UI Branch', district=district)
        self.user = User.objects.create_user(
            username='ui_officer', password='pass-For-Test-1', phone_number='0911555777',
            role='loan_officer', branch=branch, district=district,
        )
        LoanRequest.objects.create(
            loan_request_id='LR-UI-1', applicant_name='Big Borrower', phone_number='0911555778',
            category=LoanCategory.objects.create(name='UI Cat'),
            collateral=CollateralType.objects.create(name='UI Coll'),
            amount_requested=Decimal('12000000'), reason='expansion', branch=branch,
            assigned_loan_officer=self.user,
        )
        self.client.force_login(self.user)

    def test_fonts_are_self_hosted(self):
        for url in (reverse('login'), reverse('home')):
            self.client.logout() if url == reverse('login') else self.client.force_login(self.user)
            html = self.client.get(url, follow=True).content.decode()
            self.assertNotIn('fonts.googleapis.com', html, url)
            self.assertIn('css/fonts.css', html, url)

    def test_hub_loads_foundation_stylesheet(self):
        html = self.client.get(reverse('home'), follow=True).content.decode()
        self.assertIn('css/hub_foundation.css', html)

    def test_loan_list_amounts_have_thousands_separators(self):
        resp = self.client.get(reverse('view_loan_requests'))
        self.assertContains(resp, '12,000,000.00')
        self.assertNotContains(resp, '12000000.00')


class AppShellTests(TestCase):
    def setUp(self):
        self.district = District.objects.create(name='Shell Dist')
        self.branch = Branch.objects.create(name='Shell Branch', district=self.district)

    def _user(self, username, role, phone):
        return User.objects.create_user(
            username=username, password='pass-For-Test-1', phone_number=phone,
            role=role, branch=self.branch, district=self.district,
        )

    def test_signed_in_pages_use_the_sidebar_shell(self):
        self.client.force_login(self._user('shell_lo', 'loan_officer', '0911666001'))
        html = self.client.get(reverse('view_loan_requests')).content.decode()
        self.assertIn('class="hub-shell"', html)
        self.assertIn('css/hub_layout.css', html)
        self.assertIn('id="hub-sidebar-toggle"', html)
        self.assertIn('class="page-header"', html)

    def test_login_page_has_no_sidebar_shell(self):
        html = self.client.get(reverse('login')).content.decode()
        self.assertNotIn('class="hub-shell"', html)

    def test_header_search_only_for_people_who_can_open_the_loan_list(self):
        self.client.force_login(self._user('shell_lo2', 'loan_officer', '0911666002'))
        html = self.client.get(reverse('view_loan_requests')).content.decode()
        self.assertIn('class="hub-search"', html)

        self.client.force_login(self._user('shell_fin', 'finance_manager', '0911666003'))
        html = self.client.get(reverse('view_loan_requests_finance_manager'), follow=True).content.decode()
        self.assertNotIn('class="hub-search"', html)

    def test_header_search_runs_the_loan_list_search(self):
        officer = self._user('shell_lo3', 'loan_officer', '0911666004')
        LoanRequest.objects.create(
            loan_request_id='LR-SHELL-1', applicant_name='Findable Person', phone_number='0911666005',
            category=LoanCategory.objects.create(name='Shell Cat'),
            collateral=CollateralType.objects.create(name='Shell Coll'),
            amount_requested=Decimal('1000'), reason='x', branch=self.branch,
            assigned_loan_officer=officer,
        )
        self.client.force_login(officer)
        resp = self.client.get(reverse('view_loan_requests'), {'q': 'Findable'})
        self.assertContains(resp, 'Findable Person')
        self.assertContains(resp, 'value="Findable"')

    def test_new_loan_action_only_for_roles_that_can_create(self):
        self.client.force_login(self._user('shell_lo4', 'loan_officer', '0911666006'))
        self.assertNotContains(self.client.get(reverse('view_loan_requests')), 'New loan request')
        self.client.force_login(self._user('shell_bm', 'branch_manager', '0911666007'))
        self.assertContains(self.client.get(reverse('view_loan_requests')), 'New loan request')
