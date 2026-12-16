"""UI foundation: self-hosted fonts and readable amounts."""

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
