"""Customer pages in Tigrinya by default, English one tap away; staff pick their own hub language."""
from unittest import mock

from django.contrib.auth.hashers import make_password
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from applicant_portal.auth import SESSION_APPLICANT_KEY
from applicant_portal.models import ApplicantAccount, ApplicantNotification
from branch_queue import services as queue_services
from loans.models import Branch, District


def _account(phone, lang='ti'):
    return ApplicantAccount.objects.create(
        full_name='Lang Tester', phone_number=phone, customer_number=f'CN{phone[-6:]}',
        password_hash=make_password('Unused-Pass-123!'), preferred_language=lang,
    )


@override_settings(MFA_REQUIRED=False)
class CustomerLanguageTests(TestCase):
    def test_customer_pages_default_to_tigrinya(self):
        res = self.client.get(reverse('applicant_portal:landing'))
        self.assertContains(res, '<html lang="ti">')
        self.assertContains(res, 'ኣርባዕተ ንጹራት ስጉምትታት')  # "Four clear steps"
        self.assertNotContains(res, 'Four clear steps')

    def test_english_when_chosen(self):
        self.client.cookies['decsi_lang'] = 'en'
        res = self.client.get(reverse('applicant_portal:landing'))
        self.assertContains(res, '<html lang="en">')
        self.assertContains(res, 'Four clear steps')

    def test_queue_page_follows_customer_language(self):
        res = self.client.get(reverse('branch_queue:join'))
        self.assertContains(res, 'ናይ ልቓሕ ምኽሪ ቆጸራ ሓዙ')  # "Book a loan consultation"

    def test_customer_choice_does_not_change_the_staff_hub(self):
        self.client.cookies['decsi_lang'] = 'ti'
        res = self.client.get('/hub/login/')
        self.assertEqual(res.wsgi_request.LANGUAGE_CODE, 'en')
        self.assertContains(res, '<html lang="en">')

    def test_switch_remembers_choice_on_cookie_and_account(self):
        account = _account('0911700001', lang='ti')
        session = self.client.session
        session[SESSION_APPLICANT_KEY] = account.pk
        session.save()
        res = self.client.post(reverse('applicant_portal:set_language'), {'lang': 'en', 'next': '/home/'})
        self.assertRedirects(res, '/home/', fetch_redirect_response=False)
        self.assertEqual(res.cookies['decsi_lang'].value, 'en')
        account.refresh_from_db()
        self.assertEqual(account.preferred_language, 'en')

    def test_switch_never_redirects_off_site(self):
        res = self.client.post(reverse('applicant_portal:set_language'), {'lang': 'en', 'next': 'https://evil.example/'})
        self.assertRedirects(res, '/', fetch_redirect_response=False)

    def test_unknown_language_falls_back_to_default(self):
        res = self.client.post(reverse('applicant_portal:set_language'), {'lang': 'xx', 'next': '/'})
        self.assertEqual(res.cookies['decsi_lang'].value, 'ti')

    def test_switch_is_post_only(self):
        self.assertEqual(self.client.get(reverse('applicant_portal:set_language')).status_code, 405)

    def test_signing_page_is_a_customer_page(self):
        from applicant_portal.language import is_customer_page
        from django.urls import resolve
        self.assertTrue(is_customer_page(resolve(reverse('remote_agreement_sign', args=['abc']))))


class CustomerMessageLanguageTests(TestCase):
    def test_notice_and_sms_use_the_account_language(self):
        from applicant_portal.password_reset import issue_password_reset

        ti_account = _account('0911700002', lang='ti')
        en_account = _account('0911700003', lang='en')
        with mock.patch('applicant_portal.password_reset.deliver_sms') as sms:
            issue_password_reset(ti_account)
            issue_password_reset(en_account)
        ti_sms, en_sms = sms.call_args_list[0].args[1], sms.call_args_list[1].args[1]
        self.assertIn('መሕለፊ ቃል', ti_sms)
        self.assertIn('reset code', en_sms)
        self.assertEqual(ApplicantNotification.objects.get(account=ti_account).title, 'ኮድ ምሕዳስ መሕለፊ ቃል ተላኢኹ')
        self.assertEqual(ApplicantNotification.objects.get(account=en_account).title, 'Password reset code sent')

    def test_staff_request_does_not_leak_into_customer_sms(self):
        """A message built while staff (English) are working still goes out in the customer's language."""
        from django.utils import translation

        from applicant_portal.password_reset import issue_password_reset

        account = _account('0911700004', lang='ti')
        with translation.override('en'), mock.patch('applicant_portal.password_reset.deliver_sms') as sms:
            issue_password_reset(account)
            self.assertEqual(translation.get_language(), 'en')
        self.assertIn('መሕለፊ ቃል', sms.call_args.args[1])


class QueueLanguageTests(TestCase):
    def setUp(self):
        district = District.objects.create(name='Lang Dist')
        self.branch = Branch.objects.create(name='Lang Branch', district=district)

    def _join(self, phone, language):
        with mock.patch('applicant_portal.notify.deliver_sms') as sms:
            ticket, err = queue_services.join_queue(
                branch=self.branch, customer_name='Queue Tester', phone_number=phone, language=language,
            )
        self.assertEqual(err, '')
        return ticket, sms.call_args.args[1]

    def test_ticket_sms_in_the_language_booked_in(self):
        ticket, body = self._join('0911700005', 'ti')
        self.assertEqual(ticket.language, 'ti')
        self.assertIn('ቲኬትኩም', body)
        ticket, body = self._join('0911700006', 'en')
        self.assertEqual(ticket.language, 'en')
        self.assertIn('your ticket is', body)

    def test_staff_walk_in_defaults_to_customer_default(self):
        ticket, _body = self._join('0911700007', '')
        self.assertEqual(ticket.language, 'ti')


class CustomerDateTests(TestCase):
    def test_dates_avoid_english_month_names_in_tigrinya(self):
        from datetime import date

        from django.utils import translation

        from applicant_portal.language import customer_date
        from applicant_portal.templatetags.customer_i18n import cdate

        day = date(2026, 9, 1)
        with translation.override('ti'):
            self.assertEqual(customer_date(day), '01/09/2026')
            self.assertEqual(cdate(day, 'M j, Y'), '01/09/2026')
        with translation.override('en'):
            self.assertEqual(customer_date(day), '01 Sep 2026')
            self.assertEqual(cdate(day, 'M j, Y'), 'Sep 1, 2026')


@override_settings(MFA_REQUIRED=False)
class StaffLanguageTests(TestCase):
    def setUp(self):
        from django.contrib.auth import get_user_model

        self.user = get_user_model().objects.create_user(
            username='lang_officer', password='Unused-Pass-123!', role='loan_officer')

    def test_staff_default_to_english(self):
        self.client.force_login(self.user)
        res = self.client.get(reverse('home'))
        self.assertContains(res, '<html lang="en">')

    def test_hub_in_tigrinya_when_the_user_chose_it(self):
        self.user.preferred_language = 'ti'
        self.user.save(update_fields=['preferred_language'])
        self.client.force_login(self.user)
        res = self.client.get(reverse('home'))
        self.assertContains(res, '<html lang="ti">')
        self.assertContains(res, 'ሕቶታት ልቓሕ')  # "Loan requests" in the menu

    def test_hub_switch_saves_on_the_user_not_the_customer_cookie(self):
        self.client.force_login(self.user)
        res = self.client.post(reverse('applicant_portal:set_language'), {'lang': 'ti', 'next': reverse('home')})
        self.assertRedirects(res, reverse('home'), fetch_redirect_response=False)
        self.assertEqual(res.cookies['decsi_hub_lang'].value, 'ti')
        self.assertNotIn('decsi_lang', res.cookies)
        self.user.refresh_from_db()
        self.assertEqual(self.user.preferred_language, 'ti')

    def test_choice_on_the_sign_in_page_carries_into_the_account(self):
        from django.contrib.auth.signals import user_logged_in
        from django.test import RequestFactory

        request = RequestFactory().get('/hub/login/')
        request.COOKIES['decsi_hub_lang'] = 'ti'
        user_logged_in.send(sender=type(self.user), request=request, user=self.user)
        self.user.refresh_from_db()
        self.assertEqual(self.user.preferred_language, 'ti')

    def test_admin_stays_english(self):
        self.user.preferred_language = 'ti'
        self.user.save(update_fields=['preferred_language'])
        self.client.force_login(self.user)
        res = self.client.get('/admin/login/')
        self.assertEqual(res.wsgi_request.LANGUAGE_CODE, 'en')

    def test_daily_digest_in_the_user_language(self):
        from loans.daily_digest import Digest
        from django.utils import translation
        import datetime

        d = Digest(user=self.user, date=datetime.date(2026, 12, 28))
        with translation.override('ti'):
            self.assertNotEqual(d.headline, 'Nothing is waiting on you')
        with translation.override('en'):
            self.assertEqual(d.headline, 'Nothing is waiting on you')
