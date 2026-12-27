"""Branch and district managers open only loan files in their own scope."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from loans.models import Branch, District, StaffDelegation
from loans.tests import test_appraisal_lock as lock_tests

User = get_user_model()


class ManagerLoanScopeTests(TestCase):
    def setUp(self):
        lock_tests.AppraisalLockTests.setUp(self)  # loan in "Lock Branch" / "Lock Dist"
        self.home_district = self.branch.district
        self.other_district = District.objects.create(name='Far Dist')
        self.other_branch = Branch.objects.create(name='Far Branch', district=self.other_district)
        self.sister_branch = Branch.objects.create(name='Sister Branch', district=self.home_district)
        self.url = reverse('loan_request_detail', args=[self.loan.id])

    def _user(self, username, role, branch=None, district=None):
        return User.objects.create_user(
            username=username, password='pass', phone_number=f'09{abs(hash(username)) % 10**8:08d}',
            role=role, branch=branch, district=district,
        )

    def _get(self, user):
        c = Client()
        c.force_login(user)
        return c.get(self.url)

    def test_branch_manager_own_branch_only(self):
        own = self._user('bm_own', 'branch_manager', self.branch, self.home_district)
        far = self._user('bm_far', 'branch_manager', self.other_branch, self.other_district)
        sister = self._user('bm_sister', 'branch_manager', self.sister_branch, self.home_district)
        self.assertEqual(self._get(own).status_code, 200)
        self.assertRedirects(self._get(far), reverse('view_loan_requests'), fetch_redirect_response=False)
        self.assertEqual(self._get(sister).status_code, 302)  # same district, different branch

    def test_district_manager_own_district_only(self):
        self.loan.district = self.home_district
        self.loan.save(update_fields=['district'])
        own = self._user('dm_own', 'district_manager', None, self.home_district)
        far = self._user('dm_far', 'district_manager', None, self.other_district)
        self.assertEqual(self._get(own).status_code, 200)
        self.assertEqual(self._get(far).status_code, 302)

    def test_district_level_branch_manager_sees_the_district(self):
        dbm = self._user('bm_district', 'branch_manager', None, self.home_district)
        far = self._user('bm_district_far', 'branch_manager', None, self.other_district)
        self.assertEqual(self._get(dbm).status_code, 200)
        self.assertEqual(self._get(far).status_code, 302)

    def test_manager_covering_another_manager_through_delegation(self):
        principal = self._user('bm_principal', 'branch_manager', self.branch, self.home_district)
        cover = self._user('bm_cover', 'branch_manager', self.sister_branch, self.home_district)
        self.assertEqual(self._get(cover).status_code, 302)
        now = timezone.now()
        StaffDelegation.objects.create(
            principal=principal, delegate=cover, scopes=['assign_officer'],
            starts_at=now - timedelta(hours=1), ends_at=now + timedelta(days=1),
            status=StaffDelegation.STATUS_APPROVED, is_active=True,
        )
        self.assertEqual(self._get(cover).status_code, 200)

    def test_head_office_and_oversight_roles_unchanged(self):
        for role in ('credit_head', 'risk_compliance', 'auditor', 'ceo'):
            u = self._user(f'ho_{role}', role, None, self.other_district)
            self.assertEqual(self._get(u).status_code, 200, role)
