"""
Prepare the training system: one "seat" per trainee, each with its own branch,
accounts for every role, and loans waiting at each step of the loan process.

Usage (training server only):
  python manage.py seed_training_data --training-instance
  python manage.py seed_training_data --training-instance --seats 12 --reset
  TRAINING_PASSWORD=... python manage.py seed_training_data --training-instance

What it creates for seat NN (01, 02 …):
  * branch "Training Branch NN" in "Training District"
  * accounts trn-<role>-NN for every role (trn-bm-01, trn-lo-01, trn-eng-01 …)
  * 17 loans, each parked at a different step (see STAGES), moved there by the
    same screens staff use, so every loan is in a state the system really
    produces
  * a savings group with five members and three walk-ins in the queue

--reset deletes everything in the training branches (loans, collateral,
groups, queue tickets) and builds it again, clears the trainees' two-factor
enrolment and sets the password again. Run it before each training group.
Without --reset a run only adds what is missing and leaves passwords alone.

--sheet FILE writes a CSV listing each seat's loans and who practises on them.
Trainer guide: docs/training/training_data.md

The password is never printed in training materials. It comes from
TRAINING_PASSWORD, or a new one is generated and shown once, right after the accounts are created.

Needs the bank's configuration (products, collateral types, document types,
catalog with unit prices, committee levels) to be loaded first — from the
signed configuration workbook, or with --sample-config on an empty system.
"""
from __future__ import annotations

import base64
import csv
import html
import re
import secrets
import struct
import zlib
from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.test import Client, override_settings
from django.utils import timezone

from loans.models import (
    Branch,
    CollateralType,
    CustomUser,
    Department,
    District,
    LoanCategory,
    LoanRequest,
)

DISTRICT_NAME = 'Training District'
BRANCH_PREFIX = 'Training Branch '
USER_PREFIX = 'trn-'

# (code, role, placement, department key, superuser)
SEAT_ROLES = [
    ('bm', 'branch_manager', 'branch', None, False),
    ('lo', 'loan_officer', 'branch', None, False),
    ('coop', 'cooperative_manager', 'branch', Department.KEY_COOPERATIVE, False),
    ('acct', 'accountant', 'branch', None, False),
    ('eng', 'engineer', 'branch', None, False),
    ('eh', 'engineering_head', 'district', None, False),
    ('dm', 'district_manager', 'district', None, False),
    ('credit', 'credit_head', None, Department.KEY_CREDIT, False),
    ('clo', 'credit_loan_officer', None, Department.KEY_CREDIT, False),
    ('fin', 'finance_manager', None, Department.KEY_FINANCE, False),
    ('legal', 'legal_officer', None, None, False),
    ('risk', 'risk_compliance', None, None, False),
    ('ceo', 'ceo', None, Department.KEY_MANAGEMENT, False),
    ('vp', 'vp', None, Department.KEY_MANAGEMENT, False),
    ('board', 'board_member', None, Department.KEY_BOARD, False),
    ('audit', 'auditor', None, None, False),
    ('admin', 'superadmin', None, None, True),
]

# Each seat gets one loan per stage: (code, business purpose, amount, target
# stage, who practises on it, what they do). Customer numbers are offline
# sample customers (7 + seat + loan), never real DECSI customers.
STAGES = [
    ('intake', 'Restock a grocery shop', '120000', 'intake',
     'coop', 'Approve or reject the intake'),
    ('assign', 'Buy a grain mill for the family business', '180000', 'assign',
     'bm', 'Assign the loan officer and send to engineering'),
    ('eng-assign', 'Expand a tailoring workshop', '150000', 'eng_assign',
     'eh', 'Assign an engineer'),
    ('field', 'Renovate a café', '200000', 'field',
     'eng', 'Register and value the building with photos and GPS, then submit'),
    ('qa', 'Stock for a hardware shop', '220000', 'qa',
     'eh', 'Quality-check the submitted valuation'),
    ('appraisal', 'Working capital for a bakery', '250000', 'appraisal',
     'lo', 'Documents, processing fee, appraisal sheets'),
    ('risk', 'Spare parts shop stock', '230000', 'risk',
     'risk', 'Complete the risk review (then the officer submits to committee)'),
    ('vote-a', 'Poultry farm expansion', '300000', 'vote',
     'acct', 'Review the file and vote with a comment'),
    ('vote-b', 'Buy a three-wheeler for deliveries', '160000', 'vote',
     'bm', 'Return the loan to the officer with comments'),
    ('post-approval', 'Beauty salon equipment', '280000', 'post_approval',
     'lo', 'Conditions, restriction letter, agreement and signatures'),
    ('legal-a', 'Furniture workshop machines', '320000', 'legal',
     'legal', 'Clear the loan for disbursement'),
    ('legal-b', 'Wholesale coffee stock', '260000', 'legal',
     'legal', 'Return the loan with a reason'),
    ('fin-ready', 'Pharmacy stock', '340000', 'finance',
     'fin', 'Approve the disbursement'),
    ('fin-not-ready', 'Honey processing equipment', '210000', 'not_ready',
     'fin', 'Try to approve; say what is missing'),
    ('disburse', 'Construction materials shop', '360000', 'disburse',
     'lo', 'Record the disbursement with the Temenos loan account'),
    ('disbursed', 'Textile retail stock', '240000', 'disbursed',
     'ceo', 'Monitoring, reports and audit trail on a disbursed loan'),
    ('declined', 'Personal car purchase', '400000', 'declined',
     'ceo', 'Declined loan in reports and the audit trail'),
]

# Customer names rotate per seat, so head-office roles (who see every seat)
# can tell the seats' loans apart.
NAMES = [
    'Abrehet Gebru', 'Gebremedhin Teklay', 'Letay Kidane', 'Haftom Gidey', 'Mebrat Hailu',
    'Kahsay Berhe', 'Lemlem Gebrezgabiher', 'Tsega Woldu', 'Hadush Asefa', 'Rahwa Tesfay',
    'Goitom Abraha', 'Semhar Kiros', 'Berhane Mesele', 'Freweyni Alem', 'Tewolde Gebreyesus',
    'Mehret Hagos', 'Yemane Tekle', 'Azeb Gebremariam', 'Kibrom Haile', 'Senait Tsegay',
    'Mulu Gebreslassie', 'Teklehaimanot Asgedom', 'Hiwet Abadi', 'Desta Weldegebriel',
    'Tirhas Mekonnen', 'Fitsum Gebrehiwet', 'Mihret Kahsu', 'Gidey Tsehaye', 'Ruta Berhane',
    'Amanuel Hailemariam', 'Kidan Gebremeskel', 'Brhane Assefa', 'Selamawit Gebru',
    'Negasi Kiros', 'Yordanos Tesfamariam', 'Hagos Gebrekidan', 'Eden Woldemichael',
]


def customer_name(seat, index):
    return NAMES[((seat - 1) * 5 + index - 1) % len(NAMES)]


STAGE_ORDER = [
    'intake', 'assign', 'eng_assign', 'field', 'qa', 'appraisal', 'risk', 'vote',
    'post_approval', 'legal', 'not_ready', 'finance', 'disburse', 'disbursed',
]


# 5×7 letters for the "TRAINING SAMPLE" label drawn on the sample pictures.
_FONT = {
    'A': ('01110', '10001', '10001', '11111', '10001', '10001', '10001'),
    'E': ('11111', '10000', '10000', '11110', '10000', '10000', '11111'),
    'G': ('01110', '10001', '10000', '10111', '10001', '10001', '01111'),
    'I': ('01110', '00100', '00100', '00100', '00100', '00100', '01110'),
    'L': ('10000', '10000', '10000', '10000', '10000', '10000', '11111'),
    'M': ('10001', '11011', '10101', '10101', '10001', '10001', '10001'),
    'N': ('10001', '11001', '10101', '10011', '10001', '10001', '10001'),
    'P': ('11110', '10001', '10001', '11110', '10000', '10000', '10000'),
    'R': ('11110', '10001', '10001', '11110', '10100', '10010', '10001'),
    'S': ('01111', '10000', '10000', '01110', '00001', '00001', '11110'),
    'T': ('11111', '00100', '00100', '00100', '00100', '00100', '00100'),
    ' ': ('00000',) * 7,
}


class _Canvas:
    def __init__(self, width, height, colour):
        self.w, self.h = width, height
        self.px = [bytearray(bytes(colour) * width) for _ in range(height)]

    def rect(self, x0, y0, x1, y1, colour):
        x0, x1 = max(0, int(x0)), min(self.w, int(x1))
        c = bytes(colour)
        for y in range(max(0, int(y0)), min(self.h, int(y1))):
            self.px[y][x0 * 3:x1 * 3] = c * max(0, x1 - x0)

    def text(self, x, y, label, colour, scale=2):
        for ch in label:
            for r, bits in enumerate(_FONT.get(ch, _FONT[' '])):
                for c, bit in enumerate(bits):
                    if bit == '1':
                        self.rect(x + c * scale, y + r * scale, x + (c + 1) * scale, y + (r + 1) * scale, colour)
            x += 6 * scale

    def png(self, seed):
        self.px[0][0:4] = seed.to_bytes(4, 'big')  # every file stays unique

        def chunk(tag, data):
            c = struct.pack('>I', len(data)) + tag + data
            return c + struct.pack('>I', zlib.crc32(tag + data) & 0xFFFFFFFF)

        raw = b''.join(b'\x00' + bytes(row) for row in self.px)
        return (b'\x89PNG\r\n\x1a\n'
                + chunk(b'IHDR', struct.pack('>IIBBBBB', self.w, self.h, 8, 2, 0, 0, 0))
                + chunk(b'IDAT', zlib.compress(raw, 6))
                + chunk(b'IEND', b''))


def _png(width=320, height=240, seed=0):
    """Small valid PNG for training: a sample document (portrait), a signature
    (short strip) or a site photo of a house (landscape). Each carries a
    "TRAINING SAMPLE" label so nobody mistakes it for a real file."""
    import math

    ink, grey, label = (40, 48, 60), (200, 205, 212), (190, 30, 45)
    if height <= 80:  # signature
        cv = _Canvas(width, height, (255, 255, 255))
        cv.rect(8, height - 12, width - 8, height - 11, grey)
        phase = (seed % 17) / 3
        prev = None
        for x in range(14, width - 14):
            y = int(height / 2 - 4 + math.sin(x / 9 + phase) * 9 * math.sin(x / 37 + phase))
            lo, hi = (y, y) if prev is None else (min(prev, y), max(prev, y))
            cv.rect(x, lo - 1, x + 2, hi + 2, (20, 40, 120))
            prev = y
        return cv.png(seed)

    if height > width:  # document / ID card
        cv = _Canvas(width, height, (247, 248, 250))
        cv.rect(10, 10, width - 10, height - 10, (255, 255, 255))
        cv.rect(10, 10, width - 10, 42, (31, 93, 58))
        cv.rect(20, 54, 70, 114, (214, 220, 228))      # photo box
        cv.rect(34, 66, 56, 88, (170, 178, 190))       # head
        cv.rect(28, 92, 62, 114, (170, 178, 190))      # shoulders
        y = 58
        for i in range(4):                             # lines beside the photo
            cv.rect(80, y, width - 20 - (seed + i * 13) % 40, y + 6, grey)
            y += 14
        y = 128
        while y < height - 50:                         # body text lines
            cv.rect(20, y, width - 20 - (seed * 7 + y) % 60, y + 5, grey)
            y += 13
        cv.text(max(4, (width - 15 * 12) // 2), height - 38, 'TRAINING SAMPLE', label)
        cv.rect(20, height - 18, width - 20, height - 16, label)
        return cv.png(seed)

    # site photo: sky, ground, a house — each seed a different scene, so the
    # reused-photo check does not see the training photos as copies.
    import random

    rnd = random.Random(seed * 7919 + 17)
    sky = (rnd.randint(150, 210), rnd.randint(190, 230), rnd.randint(220, 250))
    cv = _Canvas(width, height, sky)
    ground = int(height * rnd.uniform(0.45, 0.8))
    cv.rect(0, ground, width, height, (rnd.randint(110, 170), rnd.randint(130, 180), rnd.randint(70, 120)))
    for _ in range(rnd.randint(3, 7)):                               # trees, neighbours, shadows
        x = rnd.randint(0, width - 20)
        w, h = rnd.randint(10, 70), rnd.randint(15, 110)
        shade = rnd.randint(30, 200)
        cv.rect(x, max(0, ground - h), x + w, ground + rnd.randint(0, 25), (shade // 2, shade, shade // 3))
    hw, hh = rnd.randint(width // 4, width * 2 // 3), rnd.randint(45, max(50, ground - 30))
    hx0 = rnd.randint(0, max(1, width - hw)); hx1 = hx0 + hw
    wall = (rnd.randint(170, 240), rnd.randint(150, 230), rnd.randint(120, 210))
    cv.rect(hx0, ground - hh, hx1, ground, wall)
    roof = (rnd.randint(90, 180), rnd.randint(40, 100), rnd.randint(30, 80))
    steps = rnd.randint(10, 30)
    for k in range(steps):
        cv.rect(hx0 - 8 + k * 3, ground - hh - k * 2, hx1 + 8 - k * 3, ground - hh + 2 - k * 2, roof)
    for _ in range(rnd.randint(1, 4)):                               # windows / door
        wx = rnd.randint(hx0 + 4, max(hx0 + 5, hx1 - 28))
        wy = rnd.randint(ground - hh + 6, max(ground - hh + 7, ground - 24))
        cv.rect(wx, wy, wx + rnd.randint(12, 26), wy + rnd.randint(12, 24),
                (rnd.randint(60, 140), rnd.randint(90, 170), rnd.randint(120, 220)))
    cv.rect(0, height - 26, width, height, (255, 255, 255))
    cv.text(8, height - 20, 'TRAINING SAMPLE', label)
    return cv.png(seed)


def _pdf(seed=0):
    """One-page PDF placeholder (for document types that accept PDF only)."""
    text = f'Training document {seed}'.encode()
    stream = b'BT /F1 18 Tf 72 720 Td (' + text + b') Tj ET'
    objs = [
        b'<< /Type /Catalog /Pages 2 0 R >>',
        b'<< /Type /Pages /Kids [3 0 R] /Count 1 >>',
        b'<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R '
        b'/Resources << /Font << /F1 5 0 R >> >> >>',
        b'<< /Length ' + str(len(stream)).encode() + b' >>\nstream\n' + stream + b'\nendstream',
        b'<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>',
    ]
    out = bytearray(b'%PDF-1.4\n')
    offsets = []
    for i, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f'{i} 0 obj\n'.encode() + body + b'\nendobj\n'
    xref = len(out)
    out += f'xref\n0 {len(objs) + 1}\n0000000000 65535 f \n'.encode()
    for off in offsets:
        out += f'{off:010d} 00000 n \n'.encode()
    out += f'trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n'.encode()
    return bytes(out)


class StepFailed(CommandError):
    pass


class Driver:
    """Runs real views in-process as a given user (no network, no password)."""

    def __init__(self, host):
        self.host = host
        self.clients = {}

    def client(self, user):
        c = self.clients.get(user.pk)
        if c is None:
            c = Client(HTTP_HOST=self.host)
            c.force_login(user)
            self.clients[user.pk] = c
        return c

    def get(self, user, url):
        r = self.client(user).get(url, follow=True)
        if r.status_code != 200:
            raise StepFailed(f'{user.username} GET {url} -> {r.status_code}')
        return r

    def post(self, user, url, data=None, label='', expect_change=None):
        c = self.client(user)
        r = c.post(url, data or {})
        if r.status_code in (301, 302) and expect_change is not None and not expect_change():
            # Only render the next page when we need its message to explain a failure.
            r = c.get(r['Location'], follow=True)
        body = r.content.decode('utf8', 'ignore') if r.status_code not in (301, 302) else ''
        msgs = [html.unescape(re.sub(r'<[^>]+>', '', m)).strip()
                for m in re.findall(r'<li class="flash-[a-z]+">(.*?)</li>', body, re.S)]
        errors = [html.unescape(re.sub(r'<[^>]+>', '', m)).strip()
                  for m in re.findall(r'<li class="flash-error">(.*?)</li>', body, re.S)]
        if r.status_code >= 400:
            raise StepFailed(f'{label or url}: HTTP {r.status_code} as {user.username}. {msgs}')
        if expect_change is not None and not expect_change():
            form_errors = ' | '.join(
                re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', e))).strip()[:160]
                for e in re.findall(r'<ul class="errorlist[^"]*"[^>]*>(.*?)</ul>', body, re.S)[:5]
            )
            raise StepFailed(f'{label or url}: did not take effect as {user.username}. '
                             f'Messages: {msgs or "none"}. Form errors: {form_errors or "none"}')
        return r, msgs, errors


class Command(BaseCommand):
    help = 'Prepare training seats: accounts per role and loans at every step (training server only).'

    def add_arguments(self, parser):
        parser.add_argument('--training-instance', action='store_true',
                            help='Required. Confirms this is the training server, not production.')
        parser.add_argument('--seats', type=int, default=12, help='Number of trainee seats (default 12).')
        parser.add_argument('--reset', action='store_true',
                            help='Delete all training-branch data and build it again (before each group).')
        parser.add_argument('--sample-config', action='store_true',
                            help='Load the sample configuration first (only on an empty system).')
        parser.add_argument('--only-accounts', action='store_true', help='Create accounts and branches only.')
        parser.add_argument('--sheet', metavar='FILE',
                            help='Write the seat sheet (CSV: seat, loan ID, who practises, what to do) to FILE.')

    # ------------------------------------------------------------------ entry
    def handle(self, *args, **opts):
        if not opts['training_instance']:
            raise CommandError(
                'This command replaces training data. Run it only on the training server, '
                'with --training-instance.'
            )
        seats = opts['seats']
        if not 1 <= seats <= 40:
            raise CommandError('--seats must be between 1 and 40.')

        if opts['sample_config']:
            self._load_sample_config()
        self.config = self._read_config()

        password = (settings_env('TRAINING_PASSWORD') or '').strip()
        generated = False
        if not password and (opts['reset'] or not CustomUser.objects.filter(username__startswith=USER_PREFIX).exists()):
            password = 'Trn-' + secrets.token_urlsafe(9).replace('-', 'x').replace('_', 'y') + '7!'
            generated = True
        self.reset_accounts = opts['reset']

        with transaction.atomic():
            district = self._district()
            if opts['reset']:
                self._reset(district)
            seat_users = {}
            for n in range(1, seats + 1):
                seat_users[n] = self._seat_accounts(n, district, password)
        self.stdout.write(self.style.SUCCESS(f'Accounts ready: {seats} seat(s) × {len(SEAT_ROLES)} roles'))
        if generated:
            # Shown now, not at the end: if a later step fails, the accounts
            # already carry this password and a re-run will not change it.
            self.stdout.write(self.style.WARNING(
                f'  Password for every training account (shown once): {password}'
            ))

        if not opts['only_accounts']:
            host = _allowed_host()
            from unittest import mock

            # The sample documents are blank placeholder images: reading text from
            # them (Tesseract, English + Amharic) takes seconds each and finds nothing.
            no_ocr = mock.patch('loans.services.document_auth._ocr_image', return_value='')
            # Nothing leaves the server while seeding: no e-mail, no SMS.
            quiet = override_settings(
                MFA_REQUIRED=False,
                EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend',
                APPLICANT_SMS_URL='',
            )
            with quiet, no_ocr:
                driver = Driver(host)
                for n in range(1, seats + 1):
                    self._seat_loans(driver, n, seat_users[n])
                    self._seat_extras(driver, n, seat_users[n])
                    self.stdout.write(f'  seat {n:02d}: {len(STAGES)} loans, a savings group and 3 walk-ins ready')

            self._quiet_notifications()

        if opts['sheet']:
            rows = self._seat_sheet(seats)
            with open(opts['sheet'], 'w', newline='', encoding='utf-8') as fh:
                w = csv.writer(fh)
                w.writerow(['Seat', 'Step', 'Loan ID', 'Customer', 'Customer no.', 'Sign in as', 'Exercise'])
                w.writerows(rows)
            self.stdout.write(f'  Seat sheet: {opts["sheet"]} ({len(rows)} rows)')

        self.stdout.write('')
        self.stdout.write(self.style.SUCCESS('Training data ready.'))
        self.stdout.write('  Accounts: trn-<role>-NN, for example trn-lo-01, trn-bm-01, trn-eng-01, trn-fin-01')
        if generated:
            self.stdout.write('  Password: the one shown above, after "Accounts ready".')
        elif password:
            self.stdout.write('  Password: the value of TRAINING_PASSWORD')
        else:
            self.stdout.write('  Passwords unchanged (use --reset or TRAINING_PASSWORD to set a new one).')
        self.stdout.write('  Trainees set up two-factor sign-in with their own phone at first sign-in.')

    # ------------------------------------------------------------------ config
    def _load_sample_config(self):
        from loans.management.commands.seed_sample_data import Command as Sample

        if LoanRequest.objects.exclude(branch__name__startswith=BRANCH_PREFIX).exists():
            raise CommandError('--sample-config is only for an empty system: loans already exist.')
        s = Sample(stdout=self.stdout, stderr=self.stderr)
        geo = s._seed_geography()
        s._seed_categories()
        s._seed_collateral_types()
        s._seed_document_types()
        s._seed_configs()
        s._seed_collateral_catalog(geo['cities'])
        s._seed_committee({})

    def _read_config(self):
        from collateral.models import SubSubWork, SubWorkUnitPrice

        cat = (LoanCategory.objects.filter(name__icontains='trade').first()
               or LoanCategory.objects.order_by('pk').first())
        building = (CollateralType.objects.filter(name__icontains='building').first()
                    or CollateralType.objects.order_by('pk').first())
        price = SubWorkUnitPrice.objects.filter(sub_sub_work__isnull=False).select_related('city').first()
        missing = [n for n, v in (('a loan product', cat), ('a building collateral type', building),
                                  ('catalog unit prices', price)) if not v]
        if missing:
            raise CommandError(
                'Load the bank configuration first (missing: ' + ', '.join(missing) + '). '
                'Use the configuration workbook / import_migration_pack, or --sample-config on an empty system.'
            )
        from loans.collateral_config import allows_engineering_team
        if not allows_engineering_team():
            raise CommandError(
                'The engineer exercises need collateral valuation by the engineering team. '
                'Set Admin → Collateral estimation config → mode to "Engineering Team" or "Both", then run again.'
            )
        return {'category': cat, 'building': building, 'city': price.city,
                'sub_sub_works': list(SubSubWork.objects.filter(subworkunitprice__city=price.city).distinct()[:6])}

    # ------------------------------------------------------------------ accounts
    def _district(self):
        d, _ = District.objects.get_or_create(name=DISTRICT_NAME)
        return d

    def _branch(self, n, district):
        b, _ = Branch.objects.get_or_create(name=f'{BRANCH_PREFIX}{n:02d}', defaults={'district': district})
        if b.district_id != district.id:
            b.district = district
            b.save(update_fields=['district'])
        return b

    def _seat_accounts(self, n, district, password):
        branch = self._branch(n, district)
        depts = {d.key: d for d in Department.objects.all()}
        users = {}
        for code, role, place, dept_key, superuser in SEAT_ROLES:
            username = f'{USER_PREFIX}{code}-{n:02d}'
            u, created = CustomUser.objects.get_or_create(username=username)
            u.role = role
            u.first_name = role.replace('_', ' ').title()
            u.last_name = f'Seat {n:02d}'
            u.email = f'{username}@training.local'
            u.phone_number = f'0919{n:02d}{SEAT_ROLES.index((code, role, place, dept_key, superuser)):04d}'
            u.branch = branch if place == 'branch' else None
            u.district = district if place in ('branch', 'district') else None
            u.department = depts.get(dept_key) if dept_key else None
            u.is_superuser = superuser
            u.is_staff = superuser
            u.is_active = True
            if password and (created or self.reset_accounts or not u.has_usable_password()):
                u.set_password(password)
            if created or self.reset_accounts:
                # A new group starts clean: each trainee enrols two-factor with their own phone.
                u.mfa_enabled = False
                u.mfa_secret_encrypted = ''
                u.failed_login_attempts = 0
                u.lockout_until = None
            u.save()
            users[code] = u
        users['branch'] = branch
        return users

    # ------------------------------------------------------------------ hand-outs
    def _quiet_notifications(self):
        """Seeding sends hundreds of notifications; trainees start with an empty bell."""
        from loans.models import LoanNotification

        LoanNotification.objects.filter(
            user__username__startswith=USER_PREFIX, is_read=False,
        ).update(is_read=True)

    def _seat_sheet(self, seats):
        rows = []
        for n in range(1, seats + 1):
            branch = Branch.objects.filter(name=f'{BRANCH_PREFIX}{n:02d}').first()
            loans = {
                l.reason: l for l in LoanRequest.objects.filter(branch=branch)
            } if branch else {}
            for code, purpose, _amount, _target, who, task in STAGES:
                loan = loans.get(f'{purpose} [training {code}]')
                if loan is None:
                    continue
                rows.append([f'{n:02d}', code, loan.loan_request_id, loan.applicant_name,
                             loan.customer_number or '', f'{USER_PREFIX}{who}-{n:02d}', task])
        return rows

    # ------------------------------------------------------------------ reset
    def _reset(self, district):
        branches = Branch.objects.filter(name__startswith=BRANCH_PREFIX, district=district)
        from branch_queue.models import QueueTicket
        from group_lending.models import GroupLoanApplication, LoanGroup

        QueueTicket.objects.filter(branch__in=branches).delete()
        GroupLoanApplication.objects.filter(group__branch__in=branches).delete()
        LoanGroup.objects.filter(branch__in=branches).delete()
        loans = LoanRequest.objects.filter(branch__in=branches)
        count = loans.count()
        loans.delete()
        self.stdout.write(f'  Reset: removed {count} training loan(s)')

    # ------------------------------------------------------------------ loans
    def _seat_loans(self, driver, n, users):
        branch = users['branch']
        existing = set(LoanRequest.objects.filter(branch=branch).values_list('reason', flat=True))
        for i, (code, purpose, amount, target, _who, _task) in enumerate(STAGES, start=1):
            reason = f'{purpose} [training {code}]'
            if reason in existing:
                continue
            ctx = {'n': n, 'i': i, 'name': customer_name(n, i), 'reason': reason, 'amount': amount,
                   'users': users}
            loan = self._create(driver, ctx)
            ctx['loan'] = loan
            self._advance(driver, ctx, target)

    GROUP_MEMBERS = [
        ('Selam Tesfay', 'leader', 'Grain retail', '4200'),
        ('Mebrat Gidey', 'secretary', 'Injera baking', '3100'),
        ('Tsega Abraha', 'treasurer', 'Vegetable stall', '2800'),
        ('Hirut Kahsay', 'member', 'Spice trade', '2500'),
        ('Almaz Berhe', 'member', 'Tailoring', '1900'),
    ]
    WALK_INS = [
        ('Kiros Gebremedhin', 'New shop stock'),
        ('Letay Hailu', 'Expand a poultry farm'),
        ('Berhe Woldu', 'Asks about loan options'),
    ]

    def _seat_extras(self, driver, n, users):
        """A savings group with members (for the group-loan exercise) and walk-ins in the queue."""
        from branch_queue.models import QueueTicket
        from group_lending.models import GroupMember, LoanGroup

        branch, lo = users['branch'], users['lo']
        bm = users['bm']  # group loan requests are for branch and district managers
        if not LoanGroup.objects.filter(branch=branch).exists():
            driver.post(bm, '/hub/groups/', {
                'name': f'Selam Women Traders {n:02d}', 'branch': branch.pk, 'kebele': 'Hawelti 05',
                'meeting_day': 'Tuesday', 'formed_on': (date.today() - timedelta(days=400)).isoformat(),
                'notes': 'Savings group, meets weekly at the kebele hall.',
            }, label='create savings group', expect_change=lambda: LoanGroup.objects.filter(branch=branch).exists())
            group = LoanGroup.objects.filter(branch=branch).latest('pk')
            for k, (name, role, business, saving) in enumerate(self.GROUP_MEMBERS, start=1):
                driver.post(bm, f'/hub/groups/{group.pk}/', {
                    'action': 'add_member', 'm-full_name': name, 'm-phone_number': f'0915{n:02d}{k:04d}', 'm-role': role,
                    'm-business_activity': business, 'm-savings_balance': saving,
                }, label='add group member')
            if GroupMember.objects.filter(group=group).count() != len(self.GROUP_MEMBERS):
                raise StepFailed(f'savings group for seat {n:02d} is missing members')
        if not QueueTicket.objects.filter(branch=branch).exists():
            for k, (name, note) in enumerate(self.WALK_INS, start=1):
                driver.post(lo, '/hub/queue/board/', {
                    'branch': branch.pk, 'action': 'add_walk_in', 'w-customer_name': name,
                    'w-phone_number': f'0916{n:02d}{k:04d}', 'w-category': self.config['category'].pk,
                    'w-note': note,
                }, label='walk-in ticket')
            if QueueTicket.objects.filter(branch=branch).count() != len(self.WALK_INS):
                raise StepFailed(f'walk-in tickets for seat {n:02d} were not created')

    def _create(self, driver, ctx):
        u = ctx['users']
        cfg = self.config
        cn = f'7{ctx["n"]:02d}{ctx["i"]:03d}'
        before = LoanRequest.objects.count()
        driver.post(u['bm'], '/hub/create_loan_request/', {
            'customer_number': cn,
            'applicant_name': ctx['name'],
            'phone_number': f'0914{ctx["n"]:02d}{ctx["i"]:04d}',
            'customer_history': 'existing' if ctx['i'] % 2 else 'new',
            'category': cfg['category'].pk,
            'collateral': cfg['building'].pk,
            'amount_requested': ctx['amount'],
            'reason': ctx['reason'],
        }, label=f'create loan {ctx["name"]}', expect_change=lambda: LoanRequest.objects.count() > before)
        loan = LoanRequest.objects.filter(branch=u['branch'], reason=ctx['reason']).latest('pk')
        # Training customers get readable names instead of "DEMO Customer 70101".
        LoanRequest.objects.filter(pk=loan.pk).update(applicant_name=ctx['name'])
        return loan

    def _advance(self, driver, ctx, target):
        if target == 'declined':
            return self._decline(driver, ctx)
        steps = STAGE_ORDER[:STAGE_ORDER.index(target)]
        for s in steps:
            getattr(self, f'_do_{s}')(driver, ctx)

    def _reload(self, ctx):
        ctx['loan'].refresh_from_db()
        return ctx['loan']

    # Step implementations: each moves the loan out of the named stage.
    def _do_intake(self, driver, ctx):
        loan = ctx['loan']
        driver.post(ctx['users']['coop'], f'/hub/update_operation_manager_approval/{loan.pk}/',
                    {'operation_manager_approval': 'True'}, label='cooperative intake',
                    expect_change=lambda: self._reload(ctx).operation_manager_approval)

    def _do_assign(self, driver, ctx):
        loan, u = ctx['loan'], ctx['users']
        driver.post(u['bm'], f'/hub/assign_loan_officer/{loan.pk}/',
                    {'assigned_loan_officer': u['lo'].pk}, label='assign officer',
                    expect_change=lambda: self._reload(ctx).assigned_loan_officer_id == u['lo'].pk)
        driver.post(u['bm'], f'/hub/send_to_engineering_head/{loan.pk}/', {}, label='send to engineering',
                    expect_change=lambda: self._reload(ctx).sent_to_engineering_at is not None)

    def _do_eng_assign(self, driver, ctx):
        loan, u = ctx['loan'], ctx['users']
        driver.post(u['eh'], f'/hub/assign_engineer/{loan.pk}/',
                    {'assigned_engineer': u['eng'].pk}, label='assign engineer',
                    expect_change=lambda: self._reload(ctx).assigned_engineer_id == u['eng'].pk)

    def _do_field(self, driver, ctx):
        """Engineer registers the building, records the field visit with photos and submits."""
        from collateral.models import Building

        loan, u, n = ctx['loan'], ctx['users'], ctx['n']
        eng = u['eng']
        base = f'/collateral/loan/{loan.pk}/register/'
        driver.post(eng, base, {'action': 'save_pledge', 'collateral_held_via_poa': '0',
                                'poa_attorney_name': ctx['name']}, label='collateral pledge')
        lat = Decimal('13.4890') + Decimal(n) / 1000
        driver.post(eng, base, {
            'action': 'add_building',
            'name': f'{ctx["name"]} shop and house',
            'construction_type': 'Reinforced concrete',
            'floors': '2',
            'owner_name': ctx['name'],
            'title_or_parcel_ref': f'TRN-{n:02d}-{ctx["i"]:03d}',
            'kebele_or_site': f'Kebele {ctx["i"]:02d}',
            'city': self.config['city'].pk,
            'site_gps_lat': str(lat),
            'site_gps_lon': '39.4752',
            'site_gps_accuracy_m': '8',
            'site_gps_source': 'manual',
        }, label='register building', expect_change=lambda: Building.objects.filter(loan_request=loan).exists())
        b = Building.objects.filter(loan_request=loan).latest('pk')
        ctx['building'] = b
        fv = f'/collateral/building/{b.pk}/field-visit/'
        driver.post(eng, fv + '1/', {
            'action': 'save', 'name': b.name, 'construction_type': b.construction_type or 'Reinforced concrete',
            'floors': str(b.floors or 2), 'owner_name': b.owner_name or ctx['name'],
            'title_or_parcel_ref': b.title_or_parcel_ref or '', 'kebele_or_site': b.kebele_or_site or '',
            'city': self.config['city'].pk, 'site_gps_lat': str(lat), 'site_gps_lon': '39.4752',
            'site_gps_accuracy_m': '8', 'site_gps_source': 'device',
        }, label='field visit: site')
        quantities = [18, 12, 8, 22, 6, 3, 2, 1]
        driver.post(eng, fv + '2/', {
            'action': 'save', 'city': self.config['city'].pk,
            **{f'quantity_{k}': str(q) for k, q in enumerate(quantities)},
        }, label='field visit: quantities')
        for k, ptype in enumerate(('front', 'side', 'rear', 'roof', 'interior')):
            photo = SimpleUploadedFile(f'{ptype}.png', _png(seed=n * 1000 + ctx['i'] * 40 + 20 + k), content_type='image/png')
            driver.post(eng, fv + '3/', {
                'action': 'upload_photo', 'photo_type': ptype, 'image': photo,
                'gps_lat': str(lat), 'gps_lon': '39.4752', 'gps_accuracy_m': '8',
            }, label=f'field visit: {ptype} photo')
        self._submit_collateral(driver, ctx)

    def _submit_collateral(self, driver, ctx):
        loan = ctx['loan']
        driver.post(ctx['users']['eng'], f'/collateral/loan/{loan.pk}/collateral-submit/', {},
                    label='submit collateral', expect_change=lambda: bool(self._reload(ctx).collateral_submitted_at))

    def _do_qa(self, driver, ctx):
        loan = ctx['loan']
        driver.post(ctx['users']['eh'], f'/collateral/loan/{loan.pk}/engineering-qa/', {
            'action': 'approve',
            'review_note': 'Quantities and prices checked against the woreda rates. Photos match the site.',
        }, label='engineering check', expect_change=lambda: (
            self._reload(ctx).collateral_engineering_status == LoanRequest.ENG_COLLATERAL_APPROVED))

    def _do_appraisal(self, driver, ctx):
        """Officer: documents, fee, document review, appraisal sheets (ends waiting for Risk)."""
        from loans.management.commands.seed_sample_data import Command as Sample
        from loans.models import LoanRequestDocument

        loan, u, n = ctx['loan'], ctx['users'], ctx['n']
        lo = u['lo']
        from loans.models import LoanApplicationDocumentType

        url = f'/hub/loan_request/{loan.pk}/documents/'
        page = driver.get(lo, url).content.decode('utf8', 'ignore')
        type_ids = sorted({int(x) for x in re.findall(r'name="doc_type_(\d+)"', page)})
        types = LoanApplicationDocumentType.objects.in_bulk(type_ids)
        files = {}
        for k, tid in enumerate(type_ids, start=1):
            seed = n * 1000 + ctx['i'] * 40 + k
            allowed = types[tid].get_allowed_extensions_list() if tid in types else []
            if allowed and 'png' not in allowed and 'pdf' in allowed:
                files[f'doc_type_{tid}'] = SimpleUploadedFile(f'document-{k}.pdf', _pdf(seed),
                                                              content_type='application/pdf')
            else:
                files[f'doc_type_{tid}'] = SimpleUploadedFile(f'document-{k}.png', _png(200, 260, seed=seed),
                                                              content_type='image/png')
        driver.post(lo, url, files, label='upload documents',
                    expect_change=lambda: LoanRequestDocument.objects.filter(loan_request=loan).exists())
        for doc in LoanRequestDocument.objects.filter(loan_request=loan):
            driver.post(lo, f'/hub/loan_request/{loan.pk}/documents/{doc.pk}/authenticate/', {
                'auth_action': 'verify', 'auth_verdict': 'authentic',
                'auth_notes': 'Original seen at the branch.',
            }, label='verify document')
        self._settle_fee(driver, ctx)
        driver.post(lo, f'/hub/loan_request/{loan.pk}/proceed_to_collateral/', {}, label='documents reviewed',
                    expect_change=lambda: bool(self._reload(ctx).documents_reviewed_at))
        # The appraisal sheets have hundreds of fields; fill them with the same
        # realistic content the sample data uses (sheets 1–7).
        sample = Sample(stdout=_Quiet(), stderr=_Quiet())
        sample._seed_full_appraisal(self._reload(ctx), {
            'officer': lo, 'amount': ctx['amount'], 'applicant': ctx['name'], 'reason': ctx['reason'],
            'category': self.config['category'].name, 'score': '76.00', 'band': 'acceptable',
            'with_building': True,
        }, 100 + ctx['i'], timezone.now())

    def _settle_fee(self, driver, ctx):
        loan, u = self._reload(ctx), ctx['users']
        if loan.processing_fee_satisfied():
            return
        url = f'/hub/loan_request/{loan.pk}/processing-fee/'
        driver.post(u['lo'], url, {'action': 'request', 'phone': loan.phone_number}, label='request fee')
        driver.post(u['lo'], url, {'action': 'check'}, label='check fee')
        if not self._reload(ctx).processing_fee_satisfied():
            driver.post(u['bm'], url, {'action': 'waive', 'reason': 'Training loan: fee waived by branch manager.'},
                        label='waive fee', expect_change=lambda: self._reload(ctx).processing_fee_satisfied())

    def _do_risk(self, driver, ctx):
        """Risk clears the file; the officer submits it to committee."""
        loan, u = ctx['loan'], ctx['users']
        driver.post(u['risk'], f'/hub/risk/loans/{loan.pk}/review/', {
            'action': 'clear', 'risk_review_note': 'Cash flow and collateral checked. No sanctions or PEP match.',
        }, label='risk review', expect_change=lambda: bool(self._reload(ctx).risk_reviewed_at))
        driver.post(u['lo'], f'/hub/loan_request/{loan.pk}/submit_to_committee/',
                    {'committee_submission_notes': 'Appraisal complete. Recommend approval.'},
                    label='submit to committee',
                    expect_change=lambda: self._reload(ctx).committee_status == LoanRequest.COMMITTEE_PENDING)

    def _do_vote(self, driver, ctx):
        """Every committee level approves, using the seat's own voters for each level."""
        from loans.committee import user_can_vote_at_level
        from loans.models import LoanCommitteeVote

        u = ctx['users']
        url = driver_vote_url(ctx['loan'])
        voters = [u[c] for c in ('bm', 'acct', 'dm', 'credit', 'clo', 'fin', 'ceo', 'vp', 'board')]
        comments = {
            'bm': 'Good repayment history and the collateral covers the loan.',
            'acct': 'Cash flow supports the instalment.',
        }
        for _ in range(12):
            loan = self._reload(ctx)
            if loan.committee_status != LoanRequest.COMMITTEE_PENDING:
                break
            level = loan.current_approval_level
            voted = set(LoanCommitteeVote.objects.filter(loan_request=loan, approval_level=level)
                        .values_list('member_id', flat=True))
            eligible = [v for v in voters if v.pk not in voted and user_can_vote_at_level(v, loan, level)]
            if not eligible:
                raise StepFailed(f'no seat voter left for {level.name} on {loan.loan_request_id}')
            v = eligible[0]
            code = v.username.split('-')[1]
            driver.post(v, url, {'vote': 'approve', 'amount_supported': ctx['amount'],
                                 'comments': comments.get(code, 'Approve.')}, label=f'committee vote ({v.username})')
        if self._reload(ctx).committee_status != LoanRequest.COMMITTEE_APPROVED:
            raise StepFailed(f'committee did not approve {ctx["loan"].loan_request_id} '
                             f'(status {self._reload(ctx).committee_status!r})')

    def _do_post_approval(self, driver, ctx):
        """Officer: conditions, collateral restriction letter, agreement and signatures (ends at Legal)."""
        from loans.models import AppraisalCondition

        loan, u, n = ctx['loan'], ctx['users'], ctx['n']
        lo = u['lo']
        pa = f'/hub/loan_request/{loan.pk}/post_approval/'
        for cond in AppraisalCondition.objects.filter(appraisal__loan_request=loan):
            driver.post(lo, f'{pa}condition/{cond.pk}/', {
                'fulfilled': '1', 'evidence_note': 'Seen and copied to the file.',
            }, label='condition evidence')
        driver.post(lo, f'{pa}collateral_legal/upload/', {
            'kind': 'collateral_restriction',
            'reference_number': f'TRN-RES-{n:02d}{ctx["i"]:03d}',
            'issuing_office': 'Mekelle City Land Administration',
            'parcel_reference': f'Plot {n}/{ctx["i"]}',
            'property_location': 'Hawelti sub-city, Mekelle',
            'issue_date': (date.today() - timedelta(days=2)).isoformat(),
            'notes': 'Original seen at the branch.',
            'file': SimpleUploadedFile('restriction.png', _png(200, 260, seed=n * 1000 + ctx['i'] * 40 + 30),
                                       content_type='image/png'),
        }, label='restriction letter')
        doc = self._legal_docs(loan).first()
        if doc is not None:
            driver.post(lo, f'{pa}collateral_legal/{doc.pk}/verify/', {'approve': '1', 'note': 'Original checked.'},
                        label='verify restriction letter')
        r, _m, _e = driver.post(lo, f'{pa}agreement/generate/', {'require_branch_manager': '1'},
                                label='generate agreement')
        agreement = self._agreement(loan)
        if agreement is None:
            raise StepFailed(f'agreement not generated for {loan.loan_request_id}')
        sign_url = f'{pa}agreement/{agreement.pk}/sign/'
        signature = 'data:image/png;base64,' + base64.b64encode(_png(210, 60, seed=n * 7 + ctx['i'])).decode()
        for role, name, idn in (('borrower', ctx['name'], f'TG-{n:02d}{ctx["i"]:04d}'),
                                ('officer', lo.get_full_name(), ''),
                                ('branch_manager', u['bm'].get_full_name(), '')):
            driver.post(lo, sign_url, {
                'role': role, 'signer_name': name, 'typed_name': name, 'signer_id_number': idn,
                'declaration_accepted': '1', 'signature_data': signature,
            }, label=f'sign agreement ({role})')
        if self._agreement(loan).status != 'fully_signed':
            raise StepFailed(f'agreement for {loan.loan_request_id} is not fully signed')

    def _legal_docs(self, loan):
        from loans.models import LoanCollateralLegalDocument as CollateralLegalDocument
        return CollateralLegalDocument.objects.filter(loan_request=loan).order_by('-pk')

    def _agreement(self, loan):
        from loans.models import LoanAgreement
        return LoanAgreement.objects.filter(loan_request=loan).order_by('-pk').first()

    def _do_legal(self, driver, ctx):
        loan = ctx['loan']
        driver.post(ctx['users']['legal'], f'/hub/legal/loans/{loan.pk}/action/', {
            'action': 'clear', 'note': 'Restriction verified with the land office. Cleared.',
        }, label='legal clearance', expect_change=lambda: bool(self._reload(ctx).legal_cleared_at))

    def _do_not_ready(self, driver, ctx):
        """Officer confirms the repayment schedule and marks the loan ready for Finance."""
        loan, lo = ctx['loan'], ctx['users']['lo']
        pa = f'/hub/loan_request/{loan.pk}/post_approval/'
        driver.post(lo, f'{pa}confirm_schedule/', {}, label='confirm schedule',
                    expect_change=lambda: bool(self._reload(ctx).schedule_confirmed_at))
        driver.post(lo, f'{pa}mark_ready/', {'disbursement_notes': 'All conditions met; file cleared by Legal.'},
                    label='mark ready for finance',
                    expect_change=lambda: bool(self._reload(ctx).ready_for_disbursement_at))

    def _do_finance(self, driver, ctx):
        loan = ctx['loan']
        driver.post(ctx['users']['fin'], f'/hub/update_finance_manager_approval/{loan.pk}/',
                    {'finance_disbursement_approval': 'True'}, label='finance approval',
                    expect_change=lambda: self._reload(ctx).finance_disbursement_approval)

    def _do_disburse(self, driver, ctx):
        loan, n = ctx['loan'], ctx['n']
        driver.post(ctx['users']['lo'], f'/hub/loan_request/{loan.pk}/post_approval/mark_disbursed/', {
            'cbs_loan_account': f'AA{n:02d}TRN{ctx["i"]:05d}',
            'cbs_reference': f'FT{n:02d}TRN{ctx["i"]:05d}',
            'disbursement_notes': 'Booked by the CBS team in Temenos.',
        }, label='record disbursement', expect_change=lambda: bool(self._reload(ctx).disbursed_at))

    def _decline(self, driver, ctx):
        """A complete file that the committee declines (for reports and the declined list)."""
        for step in STAGE_ORDER[:STAGE_ORDER.index('vote')]:
            getattr(self, f'_do_{step}')(driver, ctx)
        from loans.committee import user_can_vote_at_level

        u = ctx['users']
        url = driver_vote_url(ctx['loan'])
        for code in ('bm', 'acct', 'dm'):
            loan = self._reload(ctx)
            if loan.committee_status != LoanRequest.COMMITTEE_PENDING:
                break
            if user_can_vote_at_level(u[code], loan, loan.current_approval_level):
                driver.post(u[code], url, {
                    'vote': 'decline',
                    'comments': 'Purpose is personal consumption, outside our MSME products.',
                }, label=f'committee decline ({code})')
        if self._reload(ctx).committee_status != LoanRequest.COMMITTEE_DECLINED:
            raise StepFailed(f'committee did not decline {ctx["loan"].loan_request_id}')


class _Quiet:
    def write(self, *a, **k):
        pass

    def flush(self):
        pass


def driver_vote_url(loan):
    return f'/hub/loan_request/{loan.pk}/committee_vote/'


def settings_env(name):
    import os
    return os.environ.get(name, '')


def _allowed_host():
    hosts = [h for h in getattr(settings, 'ALLOWED_HOSTS', []) if h and h != '*' and not h.startswith('.')]
    return hosts[0] if hosts else 'localhost'
