"""Order numbers are filled automatically when adding; CSRF failures get a clear page."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
from django.urls import reverse

from collateral.forms import MainWorkForm, SubSubWorkForm, SubWorkForm
from collateral.models import MainWork, SubSubWork, SubWork
from loans.auto_order import next_child_decimal, next_child_label
from loans.forms import DepartmentForm, LoanApplicationDocumentTypeForm
from loans.models import Department, LoanApplicationDocumentType


class AutoOrderHelperTests(TestCase):
    def test_child_decimal_steps(self):
        self.assertEqual(next_child_decimal(Decimal('1'), None), Decimal('1.1'))
        self.assertEqual(next_child_decimal(Decimal('1'), Decimal('1.3')), Decimal('1.4'))
        # After 1.9 keep sorting below 2: 1.91, 1.92 …
        self.assertEqual(next_child_decimal(Decimal('1'), Decimal('1.9')), Decimal('1.91'))
        self.assertEqual(next_child_decimal(Decimal('1'), Decimal('1.91')), Decimal('1.92'))

    def test_child_label(self):
        self.assertEqual(next_child_label('1.1', []), '1.1.1')
        self.assertEqual(next_child_label('1.1', ['1.1.1', '1.1.9', 'x', '0']), '1.1.10')


class AutoOrderFormTests(TestCase):
    def test_add_forms_hide_order(self):
        for form in (MainWorkForm(), SubWorkForm(), SubSubWorkForm(),
                     DepartmentForm(), LoanApplicationDocumentTypeForm()):
            self.assertNotIn('order', form.fields)
            self.assertNotIn('sort_order', form.fields)

    def test_catalog_numbers_follow_parent(self):
        MainWork.objects.create(name='Foundation', order=1)
        form = MainWorkForm(data={'name': 'Concrete'})
        self.assertTrue(form.is_valid(), form.errors)
        concrete = form.save()
        self.assertEqual(concrete.order, 2)

        form = SubWorkForm(data={'main_work': concrete.pk, 'name': 'Columns'})
        self.assertTrue(form.is_valid(), form.errors)
        columns = form.save()
        self.assertEqual(columns.order, Decimal('2.1'))
        beams = SubWorkForm(data={'main_work': concrete.pk, 'name': 'Beams'})
        self.assertTrue(beams.is_valid())
        self.assertEqual(beams.save().order, Decimal('2.2'))

        for expected, name in (('2.1.1', 'C25'), ('2.1.2', 'C30')):
            form = SubSubWorkForm(data={'sub_work': columns.pk, 'name': name, 'unit_measure': 'm³'})
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.save().order, expected)

    def test_edit_keeps_order_when_blank_and_allows_change(self):
        item = MainWork.objects.create(name='Roof', order=5)
        form = MainWorkForm(data={'name': 'Roofing', 'order': ''}, instance=item)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().order, 5)
        form = MainWorkForm(data={'name': 'Roofing', 'order': '3'}, instance=item)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().order, 3)

    def test_department_and_document_type(self):
        Department.objects.filter(key__in=[Department.KEY_BOARD, Department.KEY_FINANCE]).delete()
        top = Department.objects.order_by('-sort_order').values_list('sort_order', flat=True).first() or 0
        Department.objects.create(key=Department.KEY_FINANCE, name='Finance', sort_order=top + 7)
        form = DepartmentForm(data={'key': Department.KEY_BOARD, 'name': 'Board', 'is_active': 'on'})
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.save().sort_order, top + 8)

        top = LoanApplicationDocumentType.objects.order_by('-order').values_list('order', flat=True).first() or 0
        form = LoanApplicationDocumentTypeForm(data={
            'name': 'Auto-order test doc', 'is_required': 'on',
            'content_validation_min_matches': 1, 'identity_match_strict': '',
        })
        if form.is_valid():
            self.assertEqual(form.save().order, top + 1)
        else:
            self.assertNotIn('order', form.errors)


@override_settings(MFA_REQUIRED=False)
class CsrfFailurePageTests(TestCase):
    def test_stale_token_shows_friendly_page(self):
        user = get_user_model().objects.create_superuser('csrf.admin', 'c@example.com', 'x-Test-pw-123')
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        res = client.post(reverse('manage_departments'), {'key': 'k', 'name': 'n'})
        self.assertEqual(res.status_code, 403)
        self.assertContains(res, 'This page was out of date', status_code=403)
        self.assertFalse(Department.objects.filter(key='k').exists())

    def test_base_pages_load_token_refresh_script(self):
        res = self.client.get(reverse('login'))
        self.assertContains(res, 'js/csrf_refresh.js')


@override_settings(MFA_REQUIRED=False)
class CatalogIndexPageTests(TestCase):
    def test_catalog_page_shows_labelled_sections_with_counts(self):
        user = get_user_model().objects.create_superuser('cat.admin', 'cat@example.com', 'x-Test-pw-123')
        self.client.force_login(user)
        mw = MainWork.objects.create(name='Foundation', order=1)
        sw = SubWork.objects.create(main_work=mw, name='Footing', order=Decimal('1.1'))
        SubSubWork.objects.create(sub_work=sw, name='Excavation', order='1.1.1')
        res = self.client.get(reverse('collateral:catalog_index'))
        self.assertEqual(res.status_code, 200)
        for text in ('Main work', 'Sub work', 'Sub-sub work', 'Unit prices', 'Open list', '+ Add',
                     '1. Foundation', 'without any price yet'):
            self.assertContains(res, text)
        self.assertEqual(res.context['sub_sub_work_count'], 1)
        self.assertEqual(res.context['unpriced_sub_sub_count'], 1)
