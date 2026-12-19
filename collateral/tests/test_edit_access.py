"""Only a loan's field team may change its collateral; others may at most read it."""

from __future__ import annotations

import json
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from collateral.models import Building, OtherCollateralItem
from collateral.policy import clear_policy_cache
from loans.models import (
    Branch,
    City,
    CollateralEstimationConfig,
    CollateralType,
    District,
    LoanCategory,
    LoanRequest,
    Region,
    Zone,
)

User = get_user_model()


class CollateralEditAccessTests(TestCase):
    def setUp(self):
        region = Region.objects.create(name='Tigray EA')
        zone = Zone.objects.create(name='Mekelle EA', region=region)
        self.city = City.objects.create(name='Hawelti EA', zone=zone)
        d1 = District.objects.create(name='District EA 1')
        d2 = District.objects.create(name='District EA 2')
        self.branch = Branch.objects.create(name='Branch EA 1', district=d1)
        other_branch = Branch.objects.create(name='Branch EA 2', district=d2)

        def user(name, role, **kw):
            return User.objects.create_user(username=name, password='pass', role=role, **kw)

        self.officer = user('ea_lo', 'loan_officer', branch=self.branch)
        self.other_officer = user('ea_lo2', 'loan_officer', branch=self.branch)
        self.bm = user('ea_bm', 'branch_manager', branch=self.branch)
        self.other_bm = user('ea_bm2', 'branch_manager', branch=other_branch)
        self.board = user('ea_board', 'board_member')
        self.vp_it = user('ea_vpit', 'vp_it')
        self.finance = user('ea_fin', 'finance_manager')
        self.accountant_elsewhere = user('ea_acct2', 'accountant', branch=other_branch)
        self.dm_elsewhere = user('ea_dm2', 'district_manager', district=d2)
        self.admin = user('ea_admin', 'admin')

        self.loan = LoanRequest.objects.create(
            loan_request_id='LR-EA-001',
            applicant_name='Edit Access Applicant',
            phone_number='0911000111',
            amount_requested=Decimal('200000'),
            reason='Working capital',
            category=LoanCategory.objects.create(name='MSME EA'),
            branch=self.branch,
            collateral=CollateralType.objects.create(name='Building EA'),
            operation_manager_approval=True,
            finance_approval=True,
            queue_approved=True,
            assigned_loan_officer=self.officer,
        )
        CollateralEstimationConfig.objects.all().delete()
        CollateralEstimationConfig.objects.create(mode=CollateralEstimationConfig.MODE_LOAN_OFFICER)
        clear_policy_cache()
        self.building = Building.objects.create(
            loan_request=self.loan, name='EA Building', construction_type='RC', floors=1, city=self.city,
        )
        self.item = OtherCollateralItem.objects.create(loan_request=self.loan, name='EA vehicle')

    def _edit_building(self, user):
        self.client.force_login(user)
        return self.client.post(reverse('collateral:building_edit', args=[self.building.pk]), {
            'name': 'Changed by %s' % user.username, 'construction_type': 'RC', 'floors': 1, 'city': self.city.pk,
        })

    def test_read_only_and_unrelated_roles_cannot_change_a_building(self):
        for u in (self.board, self.vp_it, self.finance, self.other_officer, self.other_bm,
                  self.accountant_elsewhere, self.dm_elsewhere):
            r = self._edit_building(u)
            self.assertIn(r.status_code, (403, 404), u.username)
            self.building.refresh_from_db()
            self.assertEqual(self.building.name, 'EA Building', u.username)

    def test_field_team_can_change_a_building(self):
        for u in (self.officer, self.bm, self.admin):
            r = self._edit_building(u)
            self.assertEqual(r.status_code, 302, u.username)
            self.building.refresh_from_db()
            self.assertEqual(self.building.name, 'Changed by %s' % u.username)

    def test_read_only_roles_cannot_add_or_delete(self):
        for u in (self.board, self.vp_it, self.finance):
            self.client.force_login(u)
            r = self.client.post(reverse('collateral:building_add', args=[self.loan.pk]), {'name': 'x'})
            self.assertEqual(r.status_code, 403, u.username)
            r = self.client.post(reverse('collateral:building_delete', args=[self.building.pk]))
            self.assertEqual(r.status_code, 403, u.username)
            r = self.client.post(reverse('collateral:other_collateral_delete', args=[self.item.pk]))
            self.assertEqual(r.status_code, 403, u.username)
            r = self.client.post(reverse('collateral:collateral_submit', args=[self.loan.pk]))
            self.assertEqual(r.status_code, 403, u.username)
        self.assertEqual(Building.objects.filter(loan_request=self.loan).count(), 1)
        self.assertTrue(OtherCollateralItem.objects.filter(pk=self.item.pk).exists())

    def test_management_can_still_read_collateral(self):
        for u in (self.board, self.finance):
            self.client.force_login(u)
            r = self.client.get(reverse('collateral:building_list', args=[self.loan.pk]))
            self.assertEqual(r.status_code, 200, u.username)
            self.assertContains(r, 'View only')
            self.assertNotContains(r, reverse('collateral:building_edit', args=[self.building.pk]))

    def test_field_team_sees_edit_controls(self):
        self.client.force_login(self.officer)
        r = self.client.get(reverse('collateral:building_list', args=[self.loan.pk]))
        self.assertNotContains(r, 'View only')
        self.assertContains(r, reverse('collateral:building_edit', args=[self.building.pk]))

    def test_other_branch_and_district_cannot_read(self):
        for u in (self.accountant_elsewhere, self.dm_elsewhere, self.other_bm):
            self.client.force_login(u)
            r = self.client.get(reverse('collateral:building_list', args=[self.loan.pk]))
            self.assertEqual(r.status_code, 404, u.username)
            r = self.client.get(reverse('collateral:dossier_json', args=[self.loan.pk]))
            self.assertEqual(r.status_code, 404, u.username)

    def test_offline_sync_refuses_read_only_roles(self):
        self.client.force_login(self.board)
        r = self.client.post(reverse('collateral:offline_sync'), data=json.dumps({
            'kind': 'building_site', 'loan_request_id': self.loan.pk, 'visit_kind': 'building',
            'subject_id': self.building.pk, 'fields': {'name': 'offline change'},
        }), content_type='application/json')
        self.assertEqual(r.status_code, 403)
