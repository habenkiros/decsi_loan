#!/usr/bin/env python3
"""Rebuild every user-manual screenshot by walking a loan through the system as each role.

Needs: a fresh test site with seed data (see tools/README.md), Node 22+ and Google Chrome.
Usage:  SEED_PW=... python3 docs/user_manual/tools/make_screenshots.py [--base URL] [--out DIR]

It works only with sample data from `seed_sample_data`: it creates a loan, a group, walk-in
tickets and an online application, and takes seeded loan 10 to disbursement. Never point it
at a live site.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
MANUAL = HERE.parent
ENGINE = HERE / 'capture.js'


# --- tiny PNG writer (no Pillow needed) -------------------------------------------------
def _png(width: int, height: int, pixel) -> bytes:
    raw = b''.join(b'\x00' + b''.join(bytes(pixel(x, y)) for x in range(width)) for y in range(height))

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)

    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(raw, 9)) + chunk(b'IEND', b''))


def sample_document() -> bytes:
    """A grey 'scanned page' with lines — clearly not a real document."""
    def px(x, y):
        if x < 6 or y < 6 or x > 593 or y > 793:
            return (60, 60, 60, 255)
        if 60 < x < 540 and (y % 36) in range(14, 18) and y > 80:
            return (150, 150, 150, 255)
        return (246, 246, 242, 255)
    return _png(600, 800, px)


def signature_data_url() -> str:
    pts = [(10, 40), (30, 15), (45, 42), (65, 12), (85, 45), (105, 18), (130, 40), (150, 22), (175, 36), (195, 28)]

    def near(x, y):
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            if x1 <= x <= x2:
                yy = y1 + (y2 - y1) * (x - x1) / max(1, x2 - x1)
                return abs(y - yy) < 2.2
        return False
    png = _png(210, 60, lambda x, y: (20, 30, 90, 255) if near(x, y) else (255, 255, 255, 0))
    return 'data:image/png;base64,' + base64.b64encode(png).decode()


# --- engine helpers ------------------------------------------------------------------------
class Run:
    def __init__(self, base: str, out: Path, work: Path):
        self.base, self.out, self.work = base, out, work
        self.n = 0
        self.problems: list[str] = []

    def __call__(self, jobs: list[dict]) -> list[dict]:
        self.n += 1
        jf = self.work / f'phase{self.n}.json'
        od = self.work / f'phase{self.n}'
        jf.write_text(json.dumps(jobs))
        env = dict(os.environ, BASE=self.base)
        subprocess.run(['node', str(ENGINE), str(jf), str(od)], env=env, check=True, stdout=subprocess.DEVNULL)
        rep = json.loads((od / '_report.json').read_text())
        for e in rep['errors']:
            self.problems.append(f"phase {self.n} {e.get('job')} {e.get('step', '')}: {e['err']}")
            print('  !', self.problems[-1], file=sys.stderr)
        for png in od.glob('*.png'):
            shutil.move(str(png), str(self.out / png.name))
        return rep['steps']


def at(steps, name):
    for s in steps:
        if s['name'] == name:
            return s
    raise SystemExit(f'step {name} did not run — see errors above')


def num(pattern, text):
    m = re.search(pattern, text or '')
    if not m:
        raise SystemExit(f'could not find {pattern} in {text!r}')
    return int(m.group(1))


def shot(url, name, full=True, maxH=1700, **kw):
    d = {'url': url, 'name': name, 'full': full, 'maxH': maxH}
    d.update(kw)
    return d


def step(url, name, **kw):
    d = {'url': url, 'name': name, 'noshot': True}
    d.update(kw)
    return d


def J(v):
    return json.dumps(v)


# --- the walk-through ----------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument('--base', default=os.environ.get('BASE', 'http://127.0.0.1:8765'))
    ap.add_argument('--out', default=str(MANUAL / 'screenshots'))
    a = ap.parse_args()
    if not os.environ.get('SEED_PW'):
        raise SystemExit('Set SEED_PW to the seed_sample_data password.')
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix='manual-shots-'))
    doc = work / 'sample_document.png'
    doc.write_bytes(sample_document())
    sig = signature_data_url()
    applicant_pw = 'Manual!' + base64.urlsafe_b64encode(os.urandom(9)).decode().replace('-', 'x').replace('_', 'y') + '7'
    run = Run(a.base, out, work)
    D = str(doc)

    print('1/9 sign-in pages, admin screens, set-up')
    run([
        {'user': None, 'shots': [shot('/hub/login/', 'GS-01_login', full=False), shot('/', 'C-01_home', maxH=1500),
                                 shot('/queue/', 'C-09_queue', maxH=1500), shot('/market-portal/', 'M-01_market', maxH=1400)]},
        {'user': 'manual.admin', 'shots': [
            shot('/hub/delegations/', 'ADM-10_delegations', maxH=1500),
            shot('/hub/mfa/setup/', 'GS-02_mfa_setup', maxH=1300),
            shot('/hub/manage_users/', 'ADM-01_users', maxH=1400),
            shot('/hub/create_user/', 'ADM-02_create_user', maxH=1400),
            shot('/hub/manage_loan_categories/', 'ADM-04_categories', maxH=1600),
            shot('/hub/manage_loan_application_document_types/', 'ADM-05_doc_types', maxH=1500),
            shot('/hub/manage_applicant_portal/', 'ADM-06_digital_apply', maxH=2000),
            shot('/hub/manage_process_policy/', 'ADM-07_process_policy', maxH=2000),
            shot('/hub/ops/', 'ADM-08_go_live', maxH=2000),
            # free the seeded branch manager and officer from their sample cover arrangements
            *[step('/hub/delegations/', f'revoke{i}', submit="(()=>{const f=document.querySelector('form[action$=\"/revoke/\"]');if(!f)return 'ERR none left';f.requestSubmit();return 'ok'})()") for i in range(3)],
            step('/hub/manage_loan_categories/', 'group-product', submit="__submit('form:has([name=lending_model])',{name:'Solidarity Group Loan',appraisal_mode:'msme',lending_model:'solidarity',processing_fee_etb:'0',guarantors_required:'0',applicant_summary:'Loans to members of a savings group who guarantee each other.'})"),
        ]},
    ])

    print('2/9 branch manager creates a loan')
    look = "(()=>{const i=document.querySelector('[name=customer_number]');i.value='1021';return __click('Look up')})()"
    fill = "(()=>{const r=__fill('form:has([name=amount_requested])',{customer_history:'existing',category:'MSME Trade',collateral:'Building / House',amount_requested:'220000',reason:'Buy stock for a household-goods shop in Kedamay Weyane market.'});return typeof r==='string'?r:'ok'})()"
    s = run([{'user': 'bm.mekele', 'shots': [
        shot('/hub/create_loan_request/', 'BM-02_create_loan', js=f'{look};{fill}', wait=2500, maxH=1900),
        step('/hub/create_loan_request/', 'create', js=f'{look};{fill}', wait=2500, submit="__click('Create loan request')"),
    ]}])
    loan = num(r'/loan_request/(\d+)/', at(s, 'create')['at'])
    print('   loan', loan)

    print('3/9 intake, officer, engineering, documents, registration')
    req_types = "(()=>{const n=[...document.querySelectorAll('input[type=file]')];return n.length})()"
    s = run([
        {'user': 'coop.manager', 'shots': [
            shot('/hub/view_loan_requests_operation_manager/', 'COOP-01_intake_queue', maxH=1400),
            shot(f'/hub/update_operation_manager_approval/{loan}/', 'COOP-02_intake_approve', maxH=1300),
            step(f'/hub/update_operation_manager_approval/{loan}/', 'intake', submit="__submit('form:has([name=operation_manager_approval])',{operation_manager_approval:'True'})")]},
        {'user': 'bm.mekele', 'shots': [
            shot(f'/hub/loan_request_detail/{loan}/', 'BM-03_detail_after_intake', maxH=1500),
            shot(f'/hub/assign_loan_officer/{loan}/', 'BM-04_assign_officer', maxH=1200, js="(()=>{const r=__fill('form:has([name=assigned_loan_officer])',{assigned_loan_officer:'lo.mekele3'});return typeof r==='string'?r:'ok'})()"),
            step(f'/hub/assign_loan_officer/{loan}/', 'assign', submit="__submit('form:has([name=assigned_loan_officer])',{assigned_loan_officer:'lo.mekele3'})"),
            shot(f'/hub/send_to_engineering_head/{loan}/', 'BM-05_send_engineering', maxH=1200),
            step(f'/hub/send_to_engineering_head/{loan}/', 'send', submit="__click('Send to engineering head')")]},
        {'user': 'eng.head', 'shots': [
            shot('/hub/loans_sent_for_collateral/', 'EH-01_sent_for_collateral', maxH=1400),
            shot(f'/hub/assign_engineer/{loan}/', 'EH-02_assign_engineer', maxH=1200, js="(()=>{const r=__fill('form:has([name=assigned_engineer])',{assigned_engineer:'eng.mekele'});return typeof r==='string'?r:'ok'})()"),
            step(f'/hub/assign_engineer/{loan}/', 'assign-eng', submit="__submit('form:has([name=assigned_engineer])',{assigned_engineer:'eng.mekele'})")]},
        {'user': 'lo.mekele3', 'shots': [
            shot(f'/hub/loan_request/{loan}/documents/', 'LO-03_upload_documents', maxH=1700),
            step(f'/hub/loan_request/{loan}/documents/', 'upload', files=[{'sel': 'form input[type=file]', 'path': D, 'max': 6}],
                 submit="__click('Upload selected files')"),
            shot(f'/hub/loan_request_detail/{loan}/', 'LO-02_documents_tab', maxH=1800,
                 js="(()=>{const t=document.querySelector('[data-tab=documents]');if(t)t.click();return 'ok'})()")]},
        {'user': 'eng.mekele', 'shots': [
            shot('/collateral/', 'ENG-01_dashboard', maxH=1300),
            step(f'/collateral/loan/{loan}/register/', 'pledge', js="document.querySelector('[name=collateral_held_via_poa]').checked=true",
                 submit="(()=>{document.querySelector('form:has([name=poa_grantor_name])').requestSubmit();return 'ok'})()"),
            shot(f'/collateral/loan/{loan}/register/', 'ENG-02_register', js=REGISTER, wait=300, maxH=2300),
            step(f'/collateral/loan/{loan}/register/', 'register', js=REGISTER, wait=300, submit="__click('Register building')"),
            {'url': f'/collateral/loan/{loan}/buildings/', 'name': 'links', 'probe': "[...document.querySelectorAll('a')].map(a=>a.getAttribute('href')).filter(h=>h&&h.includes('/field-visit/')).join(' ')"}]},
    ])
    building = num(r'/building/(\d+)/field-visit/', at(s, 'links')['probe'])
    print('   building', building)

    print('4/9 field visit, photos, submit, engineering QA')
    fv = f'/collateral/building/{building}/field-visit/'
    nxt = "__click('Next')"
    qty = "(()=>{const q=[18,12,8,22,6,3,2,1];document.querySelectorAll('[name^=quantity_]').forEach((e,i)=>e.value=q[i]||1);return 'ok'})()"
    photos = []
    for t in ('front', 'side', 'rear', 'roof', 'interior'):
        photos.append(step(fv + '3/', 'photo-' + t, files=[{'sel': 'input[name=image]', 'path': D}],
                           js=f"(()=>{{const f=document.querySelector('form:has([name=photo_type])');f.photo_type.value='{t}';f.gps_lat.value='13.4891';f.gps_lon.value='39.4753';f.gps_accuracy_m.value='8';return 'ok'}})()",
                           submit="__click('Save photo')"))
    run([
        {'user': 'eng.mekele', 'shots': [
            shot(fv + '1/', 'ENG-03_fv1_site', js=ZONE, wait=300, maxH=2100),
            step(fv + '1/', 'fv1', js=ZONE, wait=300, submit=nxt),
            shot(fv + '2/', 'ENG-04_fv2_boq', js=qty, maxH=2000),
            step(fv + '2/', 'fv2', js=qty, submit=nxt),
            *photos,
            shot(fv + '3/', 'ENG-05_fv3_photos', maxH=2200),
            shot(f'/collateral/loan/{loan}/summary/', 'ENG-06_summary', maxH=2200),
            step(f'/collateral/loan/{loan}/summary/', 'submit-collateral', submit="__click('Submit collateral')"),
            shot('/collateral/offline/setup/', 'ENG-07_offline_setup', maxH=1600)]},
        {'user': 'eng.head', 'shots': [
            shot('/collateral/engineering-qa/', 'EH-03_qa_queue', maxH=1300),
            shot(f'/collateral/loan/{loan}/engineering-qa/', 'EH-04_qa_review', maxH=2400),
            step(f'/collateral/loan/{loan}/engineering-qa/', 'qa-approve',
                 js="(()=>{const t=document.querySelector('main textarea');if(t)t.value='Quantities and prices checked against the woreda rates. Photos match the site.';return 'ok'})()",
                 submit="__click('Approve')"),
            shot('/collateral/catalog/main-work/', 'EH-05_catalog', maxH=1400),
            shot('/collateral/unit-prices/', 'EH-06_unit_prices', maxH=1500)]},
    ])

    print('5/9 post-approval on sample loan 10 (conditions, papers, agreement)')
    PA = '/hub/loan_request/10/post_approval/'
    cond = "(()=>{const f=[...document.querySelectorAll('form[action*=\"/condition/\"]')].find(f=>f.querySelector('[name=evidence_note]'));if(!f)return 'ERR none';f.evidence_note.value='Seen and copied to the file.';f.requestSubmit();return 'ok'})()"
    s = run([{'user': 'lo.mekele2', 'shots': [
        shot(PA, 'LO-08_post_approval', maxH=2600),
        step(PA, 'cond1', submit=cond), step(PA, 'cond2', submit=cond),
        step(PA, 'restriction', files=[{'sel': 'form:has([name=parcel_reference]) input[type=file]', 'path': D}],
             submit="__submit('form:has([name=parcel_reference])',{reference_number:'MK-RES-2026-0418',issuing_office:'Mekelle City Land Administration',parcel_reference:'Plot 14/221',property_location:'Hawelti sub-city, Mekelle',issue_date:'2026-12-16',notes:'Original seen at branch.'})"),
        step(PA, 'verify', submit="(()=>{const b=[...document.querySelectorAll('form[action*=\"/verify/\"] button')].find(b=>b.textContent.trim()=='Verify');if(!b)return 'ERR no verify';if(b.form.note)b.form.note.value='Original checked.';b.form.requestSubmit(b);return 'ok'})()"),
        step(PA, 'agreement', submit="__submit('form[action$=\"/agreement/generate/\"]',{require_guarantor:false,require_branch_manager:true})"),
    ]}])
    sign_url = at(s, 'agreement')['at']
    if '/sign/' not in sign_url:
        raise SystemExit(f'agreement page not reached: {sign_url}')

    print('6/9 signatures, legal, schedule, finance, Temenos')
    signs = []
    for role, name, idn in (('borrower', 'Yared Gebremariam', 'TG-339201'), ('officer', 'Dawit Abraha', ''), ('branch_manager', 'Alem Hailu', '')):
        signs.append(step(sign_url, 'sign-' + role, submit=(
            "(()=>{const f=document.querySelector('form:has([name=signature_data])');"
            f"f.role.value='{role}';f.signer_name.value={J(name)};f.typed_name.value={J(name)};f.signer_id_number.value={J(idn)};"
            f"f.declaration_accepted.checked=true;f.signature_data.value={J(sig)};HTMLFormElement.prototype.submit.call(f);return 'ok'}})()")))
    run([
        {'user': 'lo.mekele2', 'shots': [shot(sign_url, 'LO-09_sign_agreement', maxH=2000), *signs]},
        {'user': 'legal.officer', 'shots': [
            shot('/hub/legal/', 'LEG-01_desk', maxH=1300),
            shot('/hub/legal/loans/10/', 'LEG-02_loan', maxH=1700),
            step('/hub/legal/loans/10/', 'clear', js="(()=>{const t=document.querySelector('main textarea, main input[type=text]');if(t)t.value='Restriction verified with the land office. Cleared.';return 'ok'})()",
                 submit="__click('Clear for disbursement')")]},
        {'user': 'lo.mekele2', 'shots': [
            step(PA, 'schedule', submit="(()=>{document.querySelector('form[action$=\"/confirm_schedule/\"]').requestSubmit();return 'ok'})()"),
            step(PA, 'ready', submit="__submit('form[action$=\"/mark_ready/\"]',{disbursement_notes:'All conditions met; file cleared by Legal.'})")]},
        {'user': 'fin.manager', 'shots': [
            shot('/hub/view_loan_requests_finance_manager/', 'FIN-01_queue', maxH=1300),
            shot('/hub/update_finance_manager_approval/10/', 'FIN-02_approve', maxH=1100, js="(()=>{const r=__fill('form:has([name=finance_disbursement_approval])',{finance_disbursement_approval:'True'});return typeof r==='string'?r:'ok'})()"),
            step('/hub/update_finance_manager_approval/10/', 'finance', submit="__submit('form:has([name=finance_disbursement_approval])',{finance_disbursement_approval:'True'})")]},
        {'user': 'lo.mekele2', 'shots': [
            {'url': PA, 'name': 'LO-10_confirm_disbursement', 'sel': 'details:has(form[action$="/mark_disbursed/"])',
             'js': "document.querySelectorAll('details').forEach(d=>d.open=true)", 'maxH': 1200},
            step(PA, 'disburse', submit="__submit('form:has([name=cbs_loan_account])',{cbs_loan_account:'AA26352X7QKD',cbs_reference:'FT26352R8M1Q',disbursement_notes:'Booked by the CBS team in Temenos.'})")]},
    ])

    print('7/9 group loan, walk-in tickets')
    s = run([{'user': 'lo.mekele3', 'shots': [
        step('/hub/groups/', 'group', submit="__submit('form:has([name=kebele])',{name:'Selam Women Traders',branch:'#1',kebele:'Hawelti 05',meeting_day:'Tuesday',formed_on:'2026-09-01',notes:'Savings group, meets weekly at the kebele hall.'})"),
        *[step('/hub/queue/board/', 'ticket-' + p, submit=f"__submit('form:has([name=\"w-customer_name\"])',{{'w-customer_name':{J(n)},'w-phone_number':'{p}','w-category':{J(c)},'w-note':{J(note)}}})")
          for n, p, c, note in (('Kiros Gebremedhin', '0914300101', 'MSME Trade', 'New shop stock'),
                                ('Letay Hailu', '0914300102', 'MSME Agriculture', 'Expand poultry farm'),
                                ('Berhe Woldu', '0914300103', 'Not sure', 'Ask about loan options'))],
        shot('/hub/queue/board/', 'LO-11_consultation_queue', maxH=2000),
    ]}])
    group = num(r'/groups/(\d+)/', at(s, 'group')['at'])
    members = [('Selam Tesfay', '0914400201', 'leader', 'Grain retail', '4200'), ('Mebrat Gidey', '0914400202', 'secretary', 'Injera baking', '3100'),
               ('Tsega Abraha', '0914400203', 'treasurer', 'Vegetable stall', '2800'), ('Hirut Kahsay', '0914400204', 'member', 'Spice trade', '2500'),
               ('Almaz Berhe', '0914400205', 'member', 'Tailoring', '1900')]
    amounts = "(()=>{const a=[30000,25000,25000,20000,15000];document.querySelectorAll('[name^=amount_]').forEach((e,i)=>e.value=a[i]||10000);return 'ok'})()"
    s = run([{'user': 'lo.mekele3', 'shots': [
        *[step(f'/hub/groups/{group}/', 'member-' + p, submit=f"__submit('form:has([name=\"m-full_name\"])',{{'m-full_name':{J(n)},'m-phone_number':'{p}','m-role':'{r}','m-business_activity':{J(b)},'m-savings_balance':'{sv}'}})")
          for n, p, r, b, sv in members],
        shot(f'/hub/groups/{group}/', 'LO-12_group_detail', maxH=2200),
        step(f'/hub/groups/{group}/', 'application', js=amounts,
             submit="__submit('form:has([name=\"a-purpose\"])',{'a-category':'Solidarity','a-purpose':'Working capital for members small trades','a-term_months':'12','a-annual_rate_pct':'18','a-officer':'lo.mekele3'})"),
    ]}])
    app = num(r'/groups/applications/(\d+)/', at(s, 'application')['at'])
    vals = {}
    for i, (inc, exp, debt, rec) in enumerate([(14000, 8000, 0, 30000), (11000, 6500, 1200, 25000), (10000, 6000, 0, 25000), (9000, 5600, 800, 20000), (7000, 4400, 0, 15000)], 1):
        vals.update({f'income_{i}': str(inc), f'expenses_{i}': str(exp), f'debt_{i}': str(debt), f'recommended_{i}': str(rec)})
    vals.update({'recommendation': 'approve', 'appraisal_comment': 'All five members trade in Hawelti market and have saved with the group for over a year.'})
    run([{'user': 'lo.mekele3', 'shots': [
        step(f'/hub/groups/applications/{app}/', 'group-appraisal', js="document.querySelectorAll('[name=cohesion]').forEach(c=>c.checked=true)",
             submit=f"__submit('form:has([name=income_1])',{J(vals)},'Save')"),
        shot(f'/hub/groups/applications/{app}/', 'LO-13_group_application', maxH=2400)]}])

    print('8/9 customer applies online')
    reg_look = "(()=>{document.querySelector('#id_customer_number').value='1013';return __click('Look up')})()"
    reg_submit = (f"(()=>{{const p=document.querySelector('#id_password');p.value={J(applicant_pw)};document.querySelector('[name=password_confirm]').value={J(applicant_pw)};"
                  "document.querySelector('[name=accept_terms]').checked=true;return __click('Register')})()")
    run([{'user': None, 'shots': [
        shot('/register/', 'C-02_register', js=reg_look, wait=2500, maxH=1700),
        step('/register/', 'register', js=reg_look, wait=2500, submit=reg_submit)]}])
    cust = {'user': 'customer', 'portal': 'apply', 'login': '0911000013', 'password': applicant_pw}
    s = run([dict(cust, shots=[step('/apply/new/', 'new', submit="(()=>{const f=[...document.querySelectorAll('main form')].find(f=>f.method=='post');f.requestSubmit();return 'ok'})()")])])
    appurl = re.sub(r'/details/.*$', '', at(s, 'new')['at'])
    det = "(async()=>{const r=__fill('form:has([name=amount_requested])',{customer_history:'existing',category:'MSME Trade',collateral:'Building / House',district:'Mekelle District'});if(typeof r==='string')return r;await new Promise(z=>setTimeout(z,1500));const r2=__fill('form:has([name=amount_requested])',{branch:'#1',amount_requested:'180000',reason:'Restock clothing shop ahead of the holiday season.'});return typeof r2==='string'?r2:'ok'})()"
    run([dict(cust, shots=[
        shot(appurl + '/details/', 'C-04_details', js=det, wait=300, maxH=1800),
        step(appurl + '/details/', 'details', js=det, wait=300, submit="(()=>{document.querySelector('form:has([name=amount_requested])').requestSubmit();return 'ok'})()"),
        step(appurl + '/documents/', 'docs', files=[{'sel': 'input[type=file][name^=doc_type_]', 'path': D, 'max': 6}],
             submit="(()=>{document.querySelector('input[name=doc_type_1]').form.requestSubmit();return 'ok'})()"),
        step(appurl + '/documents/', 'guarantor', files=[{'sel': 'input[name=g-guarantee_document]', 'path': D}],
             submit="__submit('form:has([name=g-full_name])',{'g-full_name':'Gebru Mehari','g-phone_number':'0914777001','g-relationship':'family','g-id_number':'TG-118822','g-address':'Mekelle, Kedamay Weyane','g-monthly_income_etb':'9500'})"),
        shot(appurl + '/documents/', 'C-05_documents', maxH=2200),
        step(appurl + '/payment/', 'pay', submit="__submit(document.querySelector('form:has([name=phone])')?'form:has([name=phone])':0,{phone:'0911000013'},'Send payment request')"),
        shot(appurl + '/payment/', 'C-06_fee', maxH=1700),
        step(appurl + '/payment/', 'check', submit="__click('I approved it')"),
        step(appurl + '/submit/', 'submit', submit="(()=>{const r=__click('Submit application','main');return r.startsWith('ERR')?'ok':r})()"),
        shot(appurl + '/', 'C-08_status', maxH=2200)])])

    print('9/9 role screens')
    run([
        {'user': 'lo.mekele3', 'shots': [shot('/hub/', 'GS-03_home', full=False)]},
        {'user': 'lo.mekele1', 'shots': [
            shot('/hub/view_loan_requests/', 'GS-05_loan_list', maxH=1300),
            shot('/hub/loan_request_detail/9/', 'GS-06_loan_detail', maxH=1500, js="(()=>{const t=document.querySelector('[data-tab=overview]');if(t)t.click();return 'ok'})()"),
            shot('/hub/delegations/', 'GS-07_delegations', maxH=1500),
            shot('/hub/loan_request/5/appraisal/step/1/', 'LO-04_appraisal_sheet1', maxH=1700),
            shot('/hub/loan_request/5/appraisal/step/3/', 'LO-05_appraisal_sheet3', maxH=1700),
            shot('/hub/loan_request/5/appraisal/step/6/', 'LO-06_appraisal_sheet6', maxH=2200),
            shot('/hub/loan_request_detail/9/', 'LO-07_committee_tab', maxH=1600, js="(()=>{const t=document.querySelector('[data-tab=committee]');if(t)t.click();return 'ok'})()")]},
        {'user': 'bm.adigrat', 'shots': [shot('/collateral/unlock-queue/', 'BM-06_unlock_queue', maxH=1100)]},
        {'user': 'acct.mekele', 'shots': [
            shot('/hub/view_loan_requests_manager/?queue=my_votes', 'CM-01_my_votes', maxH=1300),
            shot('/hub/loan_request_detail_manager/9/', 'CM-02_vote', maxH=2400)]},
        {'user': 'credit.lo', 'shots': [shot('/hub/create_loan_request/', 'HO-01_create', maxH=1600)]},
        {'user': 'credit.head', 'shots': [
            shot('/hub/manage_approval_committees/', 'HO-02_committees', maxH=1800),
            shot('/hub/add_approval_committee_level/', 'HO-03_add_level', maxH=1600)]},
        {'user': 'risk.officer', 'shots': [shot('/hub/risk/', 'RISK-01_desk', maxH=1600), shot('/hub/compliance/', 'RISK-02_compliance', maxH=1400)]},
        {'user': 'ceo', 'shots': [shot('/hub/', 'MGT-01_dashboard', maxH=1500), shot('/hub/reports/branch_dashboard/', 'MGT-02_reports', maxH=2400)]},
    ])

    if run.problems:
        print(f'\nDone with {len(run.problems)} problem(s) — check the screenshots listed above.', file=sys.stderr)
        sys.exit(1)
    print(f'\nDone. Screenshots in {out}')


# Building registration: region → zone → woreda lists load one after another.
REGISTER = """(async()=>{const f=document.querySelector('form:has([name=site_gps_lat])');const sl=f.querySelectorAll('select');const w=ms=>new Promise(r=>setTimeout(r,ms));
const pick=async(s,txt)=>{const o=[...s.options].find(o=>o.text.includes(txt))||s.options[1];s.value=o.value;s.dispatchEvent(new Event('change',{bubbles:true}));await w(1300)};
await pick(sl[0],'Tigray');await pick(sl[1],'Mekelle');await pick(sl[2],'Mekelle');
const v={name:'Two-storey shop and house',construction_type:'Reinforced concrete',floors:'2',owner_name:'DEMO Customer 1021',title_or_parcel_ref:'MK-T-5521',kebele_or_site:'Kedamay Weyane 07',site_gps_lat:'13.4890',site_gps_lon:'39.4752'};
for(const[k,x] of Object.entries(v)){f.querySelector('[name='+k+']').value=x}return 'ok'})()"""
ZONE = """(async()=>{const f=document.querySelector('form:has([name=site_gps_lat])');const sl=f.querySelectorAll('select');const w=ms=>new Promise(r=>setTimeout(r,ms));
const o=[...sl[1].options].find(o=>o.text.includes('Mekelle'));if(o&&sl[1].value!==o.value){sl[1].value=o.value;sl[1].dispatchEvent(new Event('change',{bubbles:true}));await w(1300);sl[2].selectedIndex=1;sl[2].dispatchEvent(new Event('change',{bubbles:true}))}return 'ok'})()"""

if __name__ == '__main__':
    main()
