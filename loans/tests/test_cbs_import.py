"""CBS loan file import: reading, matching, preview, apply, duplicates, stale figures, PAR."""
import io
import shutil
import tempfile
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from collateral.models import CollateralAftercare
from loans import cbs_import as ci
from loans.models import (
    Branch,
    CbsImportBatch,
    CbsImportSettings,
    CbsLoanPosition,
    CbsLoanSnapshot,
    CollateralType,
    District,
    LoanArrearsEvent,
    LoanCategory,
    LoanNotification,
    LoanRequest,
)

User = get_user_model()

HEADER = 'account_number,as_of_date,principal_outstanding,interest_outstanding,total_outstanding,days_past_due,status,closed_date,reference\n'


def csv_bytes(*lines, header=HEADER):
    return (header + ''.join(line + '\n' for line in lines)).encode()


class _Base(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._media = tempfile.mkdtemp(prefix='cbs-import-test-')
        cls._media_override = override_settings(MEDIA_ROOT=cls._media)
        cls._media_override.enable()

    @classmethod
    def tearDownClass(cls):
        cls._media_override.disable()
        shutil.rmtree(cls._media, ignore_errors=True)
        super().tearDownClass()

    def setUp(self):
        self.today = timezone.localdate()
        self.district = District.objects.create(name='CBS Dist')
        self.branch = Branch.objects.create(name='CBS Branch', district=self.district)
        self.category = LoanCategory.objects.create(name='CBS Cat')
        self.coll = CollateralType.objects.create(name='CBS Coll')
        mk = lambda name, role, **kw: User.objects.create_user(  # noqa: E731
            username=name, password='pass', phone_number=f'09{abs(hash(name)) % 10**8:08d}', role=role, **kw)
        self.finance = mk('cbs_fin', 'finance_manager')
        self.officer = mk('cbs_lo', 'loan_officer', branch=self.branch)
        self.bm = mk('cbs_bm', 'branch_manager', branch=self.branch)
        self.a = self.loan('CBS-A', '0101LD001', '100000')
        self.b = self.loan('CBS-B', '0101LD002', '50000')
        self.c = self.loan('CBS-C', '0101LD003', '40000')

    def loan(self, code, account, amount, **kw):
        return LoanRequest.objects.create(
            loan_request_id=code, applicant_name=f'Borrower {code}', phone_number='0911000000',
            category=self.category, collateral=self.coll, amount_requested=Decimal(amount), reason='x',
            branch=self.branch, district=self.district, assigned_loan_officer=self.officer,
            committee_status=LoanRequest.COMMITTEE_APPROVED, disbursement_status=LoanRequest.DISBURSE_DISBURSED,
            disbursed_at=timezone.now() - timedelta(days=60), cbs_loan_account=account, **kw)

    def batch(self, data, name='loans.csv', as_of=None):
        return ci.create_batch(data, name, self.finance, as_of=as_of or self.today)


class ReadingTests(_Base):
    def test_csv_keeps_leading_zeros_and_aliases(self):
        data = b'Loan Account;Balance;DPD;Report Date\n0101LD001;1.234,00;0;2026-12-28\n'
        rows, missing = ci.parse_rows(ci.read_rows(data, 'x.csv'))
        self.assertEqual(missing, [])
        self.assertEqual(rows[0]['values']['account_number'], '0101LD001')
        self.assertEqual(rows[0]['values']['days_past_due'], 0)
        self.assertEqual(rows[0]['values']['as_of_date'], '2026-12-28')

    def test_xlsx(self):
        from openpyxl import Workbook

        wb = Workbook()
        ws = wb.active
        ws.append(['account_number', 'total_outstanding', 'days_past_due'])
        ws.append(['0101LD001', 90000, 12])
        buf = io.BytesIO()
        wb.save(buf)
        batch = self.batch(buf.getvalue(), 'loans.xlsx')
        self.assertEqual(batch.status, CbsImportBatch.STATUS_PREVIEW, batch.error)
        self.assertEqual(batch.preview['counts']['matched'], 1)

    def test_column_map_from_settings(self):
        CbsImportSettings.objects.create(column_map={'account_number': 'ARRANGEMENT', 'days_past_due': 'OD.DAYS'})
        batch = self.batch(b'ARRANGEMENT,OD.DAYS\n0101LD001,40\n')
        self.assertEqual(batch.status, CbsImportBatch.STATUS_PREVIEW, batch.error)
        ch = batch.preview['matched'][0]['changes']
        self.assertEqual(ch[0], {'what': 'arrears', 'from': 'current', 'to': 'dpd_60', 'worse': True})

    def test_missing_account_column_fails(self):
        batch = self.batch(b'name,balance\nX,100\n')
        self.assertEqual(batch.status, CbsImportBatch.STATUS_FAILED)
        self.assertIn('CBS loan account', batch.error)

    def test_bad_values_are_reported_per_row(self):
        batch = self.batch(csv_bytes('0101LD001,,abc,,,5,active,,', '0101LD002,,,,,-3,active,,'))
        self.assertEqual(batch.preview['counts']['bad'], 2)
        self.assertEqual(batch.preview['counts']['matched'], 0)

    def test_dpd_mapping(self):
        f = ci.arrears_from_dpd
        self.assertEqual([f(d, 'active') for d in (0, 1, 30, 31, 60, 61, 90, 91)],
                         ['current', 'dpd_30', 'dpd_30', 'dpd_60', 'dpd_60', 'dpd_90', 'dpd_90', 'npl'])
        self.assertEqual(f(None, 'written_off'), 'npl')
        self.assertIsNone(f(None, 'active'))


class PreviewApplyTests(_Base):
    def test_preview_saves_nothing(self):
        batch = self.batch(csv_bytes(f'0101LD001,{self.today},90000,1000,91000,45,active,,', '9999LD,,,,10,0,active,,'))
        c = batch.preview['counts']
        self.assertEqual((c['matched'], c['unknown'], c['missing'], c['worse']), (1, 1, 2, 1))
        self.a.refresh_from_db()
        self.assertEqual(self.a.arrears_status, 'current')
        self.assertFalse(CbsLoanSnapshot.objects.exists())

    def test_apply_updates_arrears_balance_history_and_alerts(self):
        batch = self.batch(csv_bytes(f'0101LD001,{self.today},90000,1000,91000,45,active,,',
                                     f'0101LD002,{self.today},20000,,,0,active,,'))
        s = ci.apply_batch(batch, self.finance)
        self.assertEqual((s['snapshots'], s['arrears_changed'], s['worse'], s['balances']), (2, 1, 1, 2))
        self.a.refresh_from_db()
        self.assertEqual(self.a.arrears_status, 'dpd_60')
        ev = LoanArrearsEvent.objects.get(loan_request=self.a)
        self.assertEqual((ev.from_status, ev.to_status, ev.source), ('current', 'dpd_60', 'cbs_sync'))
        pos = CbsLoanPosition.objects.get(loan_request=self.b)
        self.assertEqual(pos.total_outstanding, Decimal('20000'))  # principal only → total
        care = CollateralAftercare.objects.get(loan_request=self.a)
        self.assertEqual((care.cbs_balance, care.cbs_balance_as_of), (Decimal('91000'), self.today))
        notified = set(LoanNotification.objects.filter(kind=LoanNotification.KIND_CBS_ARREARS)
                       .values_list('user__username', flat=True))
        self.assertEqual(notified, {'cbs_lo', 'cbs_bm'})
        batch.refresh_from_db()
        self.assertEqual(batch.status, CbsImportBatch.STATUS_APPLIED)
        with self.assertRaises(ValueError):
            ci.apply_batch(batch, self.finance)

    def test_file_wins_over_manual_arrears(self):
        self.a.arrears_status = 'dpd_90'
        self.a.save(update_fields=['arrears_status'])
        ci.apply_batch(self.batch(csv_bytes(f'0101LD001,{self.today},,,50000,0,active,,')), self.finance)
        self.a.refresh_from_db()
        self.assertEqual(self.a.arrears_status, 'current')

    def test_same_file_twice_is_refused(self):
        data = csv_bytes(f'0101LD001,{self.today},,,50000,0,active,,')
        ci.apply_batch(self.batch(data), self.finance)
        again = self.batch(data)
        self.assertEqual(again.status, CbsImportBatch.STATUS_FAILED)
        self.assertIn('already applied', again.error)

    def test_older_figures_are_skipped(self):
        ci.apply_batch(self.batch(csv_bytes(f'0101LD001,{self.today},,,50000,0,active,,')), self.finance)
        old = self.batch(csv_bytes(f'0101LD001,{self.today - timedelta(days=5)},,,70000,40,active,,'))
        self.assertEqual(old.preview['counts']['older'], 1)
        ci.apply_batch(old, self.finance)
        pos = CbsLoanPosition.objects.get(loan_request=self.a)
        self.assertEqual(pos.total_outstanding, Decimal('50000'))

    def test_duplicate_account_rows(self):
        batch = self.batch(csv_bytes(f'0101LD001,{self.today},,,50000,0,active,,',
                                     f'0101LD001,{self.today},,,60000,0,active,,'))
        self.assertEqual(batch.preview['counts']['duplicates'], 1)

    def test_closed_loan_waits_for_finance_then_confirms(self):
        batch = self.batch(csv_bytes(f'0101LD003,{self.today},0,0,0,0,Closed,{self.today},FT26001'))
        self.assertEqual(batch.preview['counts']['closed'], 1)
        ci.apply_batch(batch, self.finance)
        pos = CbsLoanPosition.objects.get(loan_request=self.c)
        self.assertTrue(pos.repaid_pending)
        self.assertFalse(CollateralAftercare.objects.get(loan_request=self.c).is_repaid)
        c = Client()
        c.force_login(self.finance)
        self.assertContains(c.get(reverse('cbs_repaid_pending')), 'FT26001')
        self.assertContains(c.get(reverse('collections_loan', args=[self.c.pk])), 'waiting for Finance')
        r = c.post(reverse('cbs_repaid_pending'), {'position': [pos.pk]})
        self.assertEqual(r.status_code, 302)
        care = CollateralAftercare.objects.get(loan_request=self.c)
        self.assertTrue(care.is_repaid)
        self.assertEqual(care.repaid_cbs_reference, 'FT26001')
        pos.refresh_from_db()
        self.assertFalse(pos.repaid_pending)
        # Repaid loans are no longer expected in the file.
        later = self.batch(csv_bytes(f'0101LD001,{self.today},,,50000,0,active,,'))
        self.assertNotIn('CBS-C', [m['loan_code'] for m in later.preview['missing']])

    def test_mismatches(self):
        batch = self.batch(csv_bytes(f'0101LD001,{self.today},,,30000,0,Written Off,,',
                                     f'0101LD002,{self.today},,,500,0,closed,{self.today},'))
        by_code = {m['loan_code']: m['mismatches'] for m in batch.preview['matched']}
        self.assertIn('written off', by_code['CBS-A'][0])
        self.assertIn('balance', by_code['CBS-B'][0])
        ci.apply_batch(batch, self.finance)
        self.a.refresh_from_db()
        self.assertEqual(self.a.arrears_status, 'npl')

    def test_link_unknown_account(self):
        d = self.loan('CBS-D', '', '30000')
        batch = self.batch(csv_bytes(f'0202LD777,{self.today},,,25000,0,active,,'))
        self.assertEqual(batch.preview['counts']['unknown'], 1)
        self.assertIn(d.pk, [x['loan_id'] for x in batch.preview['no_account']])
        ci.link_account(batch, d.pk, '0202LD777', self.finance)
        d.refresh_from_db()
        self.assertEqual(d.cbs_loan_account, '0202LD777')
        self.assertEqual(batch.preview['counts']['matched'], 1)
        with self.assertRaises(ValueError):
            ci.link_account(batch, self.a.pk, '0202LD777', self.finance)  # already has an account


class StaleFolderReportTests(_Base):
    def test_stale_warning_once_a_day(self):
        ci.apply_batch(self.batch(csv_bytes(f'0101LD001,{self.today - timedelta(days=5)},,,50000,0,active,,')),
                       self.finance)
        self.assertEqual(ci.stale_info()['days'], 5)
        self.assertTrue(ci.warn_if_stale())
        self.assertFalse(ci.warn_if_stale())

    def test_fresh_figures_no_warning(self):
        ci.apply_batch(self.batch(csv_bytes(f'0101LD001,{self.today},,,50000,0,active,,')), self.finance)
        self.assertIsNone(ci.stale_info())
        self.assertFalse(ci.warn_if_stale())

    def test_import_folder(self):
        folder = Path(tempfile.mkdtemp(prefix='cbs-inbox-'))
        self.addCleanup(shutil.rmtree, folder, True)
        (folder / 'good.csv').write_bytes(csv_bytes(f'0101LD001,{self.today},,,50000,10,active,,'))
        (folder / 'bad.csv').write_bytes(b'nothing,useful\n1,2\n')
        (folder / 'notes.txt').write_text('ignored')
        with override_settings(CBS_IMPORT_DIR=str(folder)):
            got = ci.process_folder()
        self.assertEqual(got, {'applied': 1, 'failed': 1, 'duplicates': 0})
        self.assertTrue((folder / 'processed' / 'good.csv').exists())
        self.assertTrue((folder / 'failed' / 'bad.csv').exists())
        self.assertTrue((folder / 'notes.txt').exists())
        self.a.refresh_from_db()
        self.assertEqual(self.a.arrears_status, 'dpd_30')
        self.assertEqual(LoanNotification.objects.filter(kind=LoanNotification.KIND_CBS_IMPORT,
                                                         user=self.finance).count(), 2)

    def test_par_uses_cbs_balance(self):
        from loans.management_report import portfolio_quality

        self.a.arrears_status = 'npl'
        self.a.save(update_fields=['arrears_status'])
        ci.apply_batch(self.batch(csv_bytes(f'0101LD001,{self.today},,,25000,120,active,,',
                                            f'0101LD002,{self.today},,,25000,0,active,,')), self.finance)
        q = portfolio_quality(LoanRequest.objects.all())
        # A 25,000 out of 25,000 + 25,000 + C at its approved 40,000.
        self.assertEqual(q['amount'], Decimal('90000'))
        self.assertEqual(q['par90']['amount'], Decimal('25000'))
        self.assertEqual((q['with_cbs'], q['without_cbs']), (2, 1))


class PageTests(_Base):
    def test_upload_preview_apply_pages(self):
        c = Client()
        c.force_login(self.finance)
        self.assertEqual(c.get(reverse('cbs_import')).status_code, 200)
        self.assertEqual(c.get(reverse('cbs_import_template')).status_code, 200)
        up = SimpleUploadedFile('loans.csv', csv_bytes(f'0101LD001,{self.today},,,50000,35,active,,'),
                                content_type='text/csv')
        r = c.post(reverse('cbs_import'), {'file': up, 'as_of': self.today.isoformat()})
        batch = CbsImportBatch.objects.get()
        self.assertRedirects(r, reverse('cbs_import_detail', args=[batch.pk]))
        page = c.get(reverse('cbs_import_detail', args=[batch.pk]))
        self.assertContains(page, 'Nothing is saved yet')
        self.assertContains(page, 'CBS-A')
        c.post(reverse('cbs_import_apply', args=[batch.pk]))
        self.a.refresh_from_db()
        self.assertEqual(self.a.arrears_status, 'dpd_60')
        loan_page = c.get(reverse('monitoring_loan', args=[self.a.pk]))
        self.assertContains(loan_page, 'CBS position')
        self.assertContains(loan_page, '50,000.00')

    def test_settings_save(self):
        c = Client()
        c.force_login(self.finance)
        c.post(reverse('cbs_import_settings'), {'col_account_number': 'ARR.ID', 'stale_after_days': '5'})
        cfg = CbsImportSettings.objects.get()
        self.assertEqual((cfg.column_map, cfg.stale_after_days, cfg.alert_on_worse_arrears),
                         ({'account_number': 'ARR.ID'}, 5, False))

    def test_only_finance_and_admins(self):
        c = Client()
        c.force_login(self.officer)
        self.assertEqual(c.get(reverse('cbs_import')).status_code, 302)
        self.assertEqual(c.get(reverse('cbs_repaid_pending')).status_code, 302)

    def test_discard(self):
        batch = self.batch(csv_bytes(f'0101LD001,{self.today},,,50000,35,active,,'))
        ci.discard_batch(batch)
        self.assertEqual(batch.status, CbsImportBatch.STATUS_DISCARDED)
        with self.assertRaises(ValueError):
            ci.apply_batch(batch, self.finance)
