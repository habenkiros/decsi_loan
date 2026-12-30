"""Help / user-manual routes for hub, Digital Apply, and market portal."""

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse


User = get_user_model()


class HubHelpTests(TestCase):
    def setUp(self):
        self.client = Client()
        self.user = User.objects.create_user(
            username='helpstaff',
            password='StaffPass1!',
            phone_number='0911000999',
            role='loan_officer',
            is_staff=True,
        )

    def test_help_requires_login(self):
        resp = self.client.get('/hub/help/')
        self.assertIn(resp.status_code, (301, 302))
        self.assertIn('/hub/login', resp.url)

    def test_help_index_ok(self):
        self.client.login(username='helpstaff', password='StaffPass1!')
        resp = self.client.get(reverse('help_index'))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'User manuals')
        self.assertNotContains(resp, 'Amharic')
        self.assertNotContains(resp, 'Tigrigna')

    def test_help_chapter_customers(self):
        self.client.login(username='helpstaff', password='StaffPass1!')
        resp = self.client.get(reverse('help_chapter', kwargs={'slug': '14-customers'}))
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Digital Apply')

    def test_help_index_lists_my_role_chapters_first(self):
        self.client.login(username='helpstaff', password='StaffPass1!')
        resp = self.client.get(reverse('help_index'))
        self.assertContains(resp, 'Your chapters')
        mine = resp.context['my_chapters']
        self.assertEqual([c[0] for c in mine], ['01_getting_started.md', '03_loan_officer.md'])

    def test_every_chapter_renders_and_links_resolve(self):
        from loans.manual_html import CHAPTERS, render_chapter
        self.client.login(username='helpstaff', password='StaffPass1!')
        for name, _label in CHAPTERS:
            html = render_chapter(name)
            self.assertNotIn('.md"', html, name)
            resp = self.client.get(reverse('help_chapter', kwargs={'slug': name[:-3].replace('_', '-')}))
            self.assertEqual(resp.status_code, 200, name)

    def test_every_screenshot_in_the_manual_exists(self):
        import re
        from loans.manual_html import CHAPTERS, MANUAL_DIR
        for name, _label in CHAPTERS:
            for img in re.findall(r'\(screenshots/([^)]+)\)', (MANUAL_DIR / name).read_text()):
                self.assertTrue((MANUAL_DIR / 'screenshots' / img).exists(), f'{name}: {img}')

    def test_help_combined_html(self):
        self.client.login(username='helpstaff', password='StaffPass1!')
        resp = self.client.get(reverse('help_manual_html'))
        self.assertEqual(resp.status_code, 200)
        self.assertIn('text/html', resp['Content-Type'])


class ApplicantHelpTests(TestCase):
    def test_public_help_index(self):
        resp = self.client.get('/help/')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'Digital Apply')
        self.assertNotContains(resp, 'Amharic')
        self.assertNotContains(resp, 'Tigrigna')

    def test_public_help_hides_admin(self):
        resp = self.client.get('/help/13-administrator/')
        self.assertEqual(resp.status_code, 404)

    def test_customer_chapter(self):
        resp = self.client.get('/help/14-customers/')
        self.assertEqual(resp.status_code, 200)

    def test_customer_chapter_does_not_link_to_staff_chapters(self):
        resp = self.client.get('/help/14-customers/')
        self.assertNotContains(resp, '/help/03-loan-officer/')
        self.assertNotContains(resp, '../03-loan-officer/')

    def test_amharic_and_tigrigna_removed(self):
        self.assertEqual(self.client.get('/help/03-customers-am/').status_code, 404)
        self.assertEqual(self.client.get('/help/03-customers-ti/').status_code, 404)


class MarketPortalRemovedTests(TestCase):
    def test_market_portal_gone(self):
        self.assertEqual(self.client.get('/market-portal/').status_code, 404)
        self.assertEqual(self.client.get('/market-portal/help/').status_code, 404)
