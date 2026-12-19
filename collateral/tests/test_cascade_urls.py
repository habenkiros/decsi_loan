"""The Region → Zone → Woreda and catalog dropdowns must call their data endpoints.

The staff menu (base.html) builds its own links with {% url ... as name %}. Those names used to be
`zones_url` / `cities_url`, the same as the context the unit-price form passes, so for superusers
(who see the Area menu) the form fetched the Zones admin page instead of zone data and showed
"Error loading zones".
"""
import re

from django.contrib.auth import get_user_model
from django.test import TestCase

from collateral.models import MainWork, SubSubWork, SubWork
from loans.models import City, Region, Zone

User = get_user_model()


class CascadeUrlTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username='cascade.admin', password='CascadePass1!', email='c@example.com', phone_number='0911555777',
        )
        self.client.force_login(self.admin)
        self.region = Region.objects.create(name='Tigray')
        self.zone = Zone.objects.create(name='Mekelle Zone', region=self.region)
        self.city = City.objects.create(name='Mekelle', zone=self.zone)
        self.main = MainWork.objects.create(name='Structure', order=1)
        self.sub = SubWork.objects.create(name='Columns', main_work=self.main, order='1.1')
        self.subsub = SubSubWork.objects.create(name='RC column C25', sub_work=self.sub, order='1.1.1')

    def _js_urls(self, path):
        html = self.client.get(path).content.decode()
        out = {}
        for var in ('zonesUrl', 'citiesUrl', 'subWorksUrl', 'subSubWorksUrl'):
            m = re.search(r'var %s = "([^"]*)"' % var, html)
            if m:
                out[var] = m.group(1).replace('\\u002D', '-')
        return out

    def test_unit_price_form_uses_data_endpoints_for_superuser(self):
        urls = self._js_urls('/collateral/unit-prices/add/')
        self.assertIn('/ajax/load-zones-by-region/', urls['zonesUrl'])
        self.assertIn('/ajax/load-cities-by-zone/', urls['citiesUrl'])
        self.assertIn('/ajax/load-sub-works/', urls['subWorksUrl'])
        self.assertIn('/ajax/load-sub-sub-works/', urls['subSubWorksUrl'])

    def test_cascade_endpoints_return_json(self):
        self.assertEqual(
            self.client.get(f'/hub/ajax/load-zones-by-region/?region_id={self.region.id}').json(),
            [{'id': self.zone.id, 'name': 'Mekelle Zone'}],
        )
        self.assertEqual(
            self.client.get(f'/hub/ajax/load-cities-by-zone/?zone_id={self.zone.id}').json(),
            [{'id': self.city.id, 'name': 'Mekelle'}],
        )
        subsubs = self.client.get(f'/collateral/ajax/load-sub-sub-works/?sub_work_id={self.sub.id}').json()
        self.assertEqual([s['name'] for s in subsubs], ['RC column C25'])

    def test_menu_does_not_reuse_page_context_names(self):
        from pathlib import Path

        base = (Path(__file__).resolve().parents[2] / 'templates' / 'base.html').read_text()
        for name in re.findall(r"\{% url '[a-z_:]+' as ([a-z_]+) %\}", base):
            self.assertTrue(name.startswith(('nav_', 'checkup_')), name)
