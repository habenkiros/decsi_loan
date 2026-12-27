"""Delegation maker-checker and maximum cover length (access review finding 4)."""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from loans import delegation
from loans.models import Branch, District, StaffDelegation

User = get_user_model()


class DelegationControlTests(TestCase):
    def setUp(self):
        self.district = District.objects.create(name='Ctl District')
        self.branch = Branch.objects.create(name='Ctl Branch', district=self.district)
        self.officer = User.objects.create_user(
            username='ctl_lo', password='x', role='loan_officer',
            phone_number='0912000001', branch=self.branch, district=self.district,
        )
        self.cover = User.objects.create_user(
            username='ctl_cover', password='x', role='loan_officer',
            phone_number='0912000002', branch=self.branch, district=self.district,
        )
        self.admin_a = User.objects.create_user(
            username='ctl_admin_a', password='x', role='admin', phone_number='0912000003',
        )
        self.admin_b = User.objects.create_user(
            username='ctl_admin_b', password='x', role='admin', phone_number='0912000004',
        )

    def _pending(self, principal, delegate, days=5, created_by=None):
        now = timezone.now()
        return StaffDelegation.objects.create(
            principal=principal, delegate=delegate,
            scopes=[delegation.SCOPE_APPRAISAL],
            starts_at=now, ends_at=now + timedelta(days=days),
            created_by=created_by or principal,
            status=StaffDelegation.STATUS_PENDING, is_active=False,
        )

    def _approve(self, user, d):
        c = Client()
        c.force_login(user)
        resp = c.post(reverse('approve_delegation', args=[d.id]))
        d.refresh_from_db()
        return resp

    def test_other_admin_can_approve(self):
        d = self._pending(self.officer, self.cover)
        self._approve(self.admin_a, d)
        self.assertEqual(d.status, StaffDelegation.STATUS_APPROVED)

    def test_admin_cannot_approve_own_cover(self):
        d = self._pending(self.admin_a, self.admin_b)
        self._approve(self.admin_a, d)
        self.assertEqual(d.status, StaffDelegation.STATUS_PENDING)
        self._approve(self.admin_b, d)  # delegate cannot sign themselves in either
        self.assertEqual(d.status, StaffDelegation.STATUS_PENDING)

    def test_requester_cannot_approve(self):
        d = self._pending(self.officer, self.cover, created_by=self.admin_a)
        self._approve(self.admin_a, d)
        self.assertEqual(d.status, StaffDelegation.STATUS_PENDING)
        self._approve(self.admin_b, d)
        self.assertEqual(d.status, StaffDelegation.STATUS_APPROVED)

    def test_superuser_also_bound(self):
        root = User.objects.create_superuser(
            username='ctl_root', password='x', phone_number='0912000005',
        )
        d = self._pending(root, self.admin_a)
        self._approve(root, d)
        self.assertEqual(d.status, StaffDelegation.STATUS_PENDING)

    def test_list_hides_approve_for_own_request(self):
        self._pending(self.admin_a, self.admin_b)
        c = Client()
        c.force_login(self.admin_a)
        html = c.get(reverse('manage_delegations')).content.decode()
        self.assertIn('another admin must approve it', html)

    def test_request_longer_than_max_refused(self):
        c = Client()
        c.force_login(self.officer)
        now = timezone.now()
        resp = c.post(reverse('manage_delegations'), {
            'delegate': self.cover.id,
            'scopes': [delegation.SCOPE_APPRAISAL],
            'starts_at': now.strftime('%Y-%m-%dT%H:%M'),
            'ends_at': (now + timedelta(days=45)).strftime('%Y-%m-%dT%H:%M'),
            'reason': 'Long leave',
        })
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'at most 30 days')
        self.assertFalse(StaffDelegation.objects.filter(principal=self.officer).exists())

    @override_settings(DELEGATION_MAX_DAYS=60)
    def test_max_days_is_a_setting(self):
        d = self._pending(self.officer, self.cover, days=45)
        self._approve(self.admin_a, d)
        self.assertEqual(d.status, StaffDelegation.STATUS_APPROVED)

    def test_old_long_request_cannot_be_approved(self):
        d = self._pending(self.officer, self.cover, days=90)
        self._approve(self.admin_a, d)
        self.assertEqual(d.status, StaffDelegation.STATUS_PENDING)
