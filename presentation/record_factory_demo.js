/**
 * DECSI credit factory — narrated walkthrough (12-stage system flow).
 *
 * Correct order (matches the DECSI flowchart / system-flow assessment):
 *   1 Application → 2 Documents → 3 Queue ID → 4 GPS → 5 Estimation
 *   → 6 Appraisal → 7 Authorization → 8 Legal / post-approval
 *   → 9 Processing → 10 Disbursement → 11 Reports → 12 Security
 *
 *   cd presentation && npm run demo
 *
 * Writes:
 *   demo/DECSI_Credit_Factory_Demo.webm   (silent capture)
 *   demo/DECSI_Credit_Factory_Demo.mp4    (music + H.264, if ffmpeg present)
 */
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');
const { spawnSync } = require('child_process');

const BASE = process.env.UAT_BASE || 'http://127.0.0.1:8000';
const PASS = process.env.UAT_PASS || 'Demo@12345';

// Prepared lab files that already sit at the right stage
const DOC_LOAN = Number(process.env.UAT_LOAN || 28); // HK-000002004 — docs / GPS / appraisal
const DOC_QUEUE = process.env.UAT_QUEUE || 'HK-000002004';
const BLD = Number(process.env.UAT_BUILDING || 7);
const COMMITTEE_LOAN = Number(process.env.UAT_COMMITTEE_LOAN || 26); // pack + voted
const PASS_LOAN = Number(process.env.UAT_POST_APPROVAL_LOAN || 22); // DCSI-S0010 awaiting conditions

const OUT_DIR = path.join(__dirname, 'demo');
const MUSIC = path.join(OUT_DIR, 'music', 'bg_ambient.mp3');
const FFMPEG_LOCAL = path.join(OUT_DIR, 'ffmpeg');
fs.mkdirSync(OUT_DIR, { recursive: true });

const STAGES = [
  { n: 1, name: 'Application' },
  { n: 2, name: 'Documents' },
  { n: 3, name: 'Queue number' },
  { n: 4, name: 'GPS field visit' },
  { n: 5, name: 'Collateral estimation' },
  { n: 6, name: 'Loan appraisal' },
  { n: 7, name: 'Authorization' },
  { n: 8, name: 'Legal administration' },
  { n: 9, name: 'Processing workflow' },
  { n: 10, name: 'Disbursement' },
  { n: 11, name: 'Reports & analytics' },
  { n: 12, name: 'Security & compliance' },
];

function titleHtml({ kicker, heading, sub, stage }) {
  const chip = stage
    ? `<div class="chip">Stage ${stage.n} of 12 · ${stage.name}</div>`
    : '';
  return `<!DOCTYPE html><html><head><meta charset="utf-8"/>
<style>
  html,body{margin:0;height:100%;background:#053820;color:#fff;
    font-family:"Source Sans 3","Segoe UI",system-ui,sans-serif;}
  .wrap{height:100%;display:flex;flex-direction:column;justify-content:center;
    padding:64px 72px;background:
      radial-gradient(ellipse at 20% 10%, rgba(13,128,56,.35), transparent 55%),
      radial-gradient(ellipse at 90% 80%, rgba(196,160,53,.12), transparent 45%),
      #053820;}
  .k{letter-spacing:.2em;text-transform:uppercase;font-size:13px;color:#e8d48a;
    font-weight:700;margin:0 0 18px;}
  h1{font-size:40px;line-height:1.12;margin:0 0 14px;font-weight:700;max-width:920px;}
  p{font-size:19px;color:#d7ebe0;margin:0;max-width:760px;line-height:1.45;}
  .chip{display:inline-block;margin-top:28px;padding:8px 14px;border-radius:999px;
    border:1px solid rgba(232,212,138,.45);color:#e8d48a;font-size:13px;font-weight:700;
    letter-spacing:.06em;text-transform:uppercase;}
  .flow{margin-top:28px;display:flex;flex-wrap:wrap;gap:8px;max-width:980px;}
  .flow span{font-size:12px;padding:6px 10px;border-radius:6px;background:rgba(255,255,255,.08);
    color:#cfe8d9;border:1px solid rgba(255,255,255,.1);}
  .flow span.on{background:#0d8038;color:#fff;border-color:#0d8038;font-weight:700;}
</style></head><body><div class="wrap">
  <p class="k">${kicker}</p>
  <h1>${heading}</h1>
  <p>${sub}</p>
  ${chip}
</div></body></html>`;
}

function mapHtml(activeN) {
  const items = STAGES.map(
    (s) => `<span class="${s.n === activeN ? 'on' : ''}">${s.n}. ${s.name}</span>`,
  ).join('');
  return `<!DOCTYPE html><html><head><meta charset="utf-8"/>
<style>
  html,body{margin:0;height:100%;background:#053820;color:#fff;
    font-family:"Source Sans 3","Segoe UI",system-ui,sans-serif;}
  .wrap{height:100%;display:flex;flex-direction:column;justify-content:center;padding:56px 64px;}
  .k{letter-spacing:.2em;text-transform:uppercase;font-size:13px;color:#e8d48a;font-weight:700;}
  h1{font-size:34px;margin:12px 0 8px;}
  p{color:#d7ebe0;font-size:17px;max-width:720px;line-height:1.45;}
  .flow{margin-top:28px;display:flex;flex-wrap:wrap;gap:8px;max-width:1000px;}
  .flow span{font-size:13px;padding:8px 12px;border-radius:6px;background:rgba(255,255,255,.08);
    color:#cfe8d9;border:1px solid rgba(255,255,255,.1);}
  .flow span.on{background:#0d8038;color:#fff;border-color:#0d8038;font-weight:700;}
</style></head><body><div class="wrap">
  <p class="k">DECSI credit factory · end-to-end</p>
  <h1>One file travels twelve stages</h1>
  <p>Staff intake or Digital Apply → documents → GPS collateral → appraisal → committee → legal closing → Finance books to CBS.</p>
  <div class="flow">${items}</div>
</div></body></html>`;
}

async function ensureChromeHud(page) {
  await page.addStyleTag({
    content: `
      #seqela-demo-bar,#seqela-demo-caption{pointer-events:none!important;}
      body{padding-top:44px!important;}
      #seqela-demo-bar{
        position:fixed;top:0;left:0;right:0;z-index:2147483646;
        background:rgba(5,56,32,.94);color:#fff;
        font:600 13px/1.3 "Source Sans 3",system-ui,sans-serif;
        padding:10px 18px;display:flex;justify-content:space-between;align-items:center;
        border-bottom:2px solid #c4a035;
      }
      #seqela-demo-bar .r{color:#e8d48a;letter-spacing:.04em;}
      #seqela-demo-caption{
        position:fixed;left:18px;right:18px;bottom:16px;z-index:2147483647;
        background:#064420;color:#fff;padding:12px 16px;
        font:600 16px/1.35 "Source Sans 3",system-ui,sans-serif;
        border-radius:8px;box-shadow:0 8px 24px rgba(0,0,0,.25);
        border-left:4px solid #c4a035;
      }
    `,
  }).catch(() => {});
}

async function setStage(page, stage) {
  await ensureChromeHud(page);
  await page.evaluate((s) => {
    let bar = document.getElementById('seqela-demo-bar');
    if (!bar) {
      bar = document.createElement('div');
      bar.id = 'seqela-demo-bar';
      (document.body || document.documentElement).appendChild(bar);
    }
    bar.innerHTML =
      `<span>DECSI Loan Hub · credit factory</span>` +
      `<span class="r">Stage ${s.n} of 12 · ${s.name}</span>`;
  }, stage).catch(() => {});
}

async function caption(page, text, ms = 3200) {
  await ensureChromeHud(page);
  await page.evaluate((t) => {
    let el = document.getElementById('seqela-demo-caption');
    if (!el) {
      el = document.createElement('div');
      el.id = 'seqela-demo-caption';
      (document.body || document.documentElement).appendChild(el);
    }
    el.textContent = t;
  }, text).catch(() => {});
  await page.waitForTimeout(ms);
}

async function dwell(page, ms = 1800) {
  await page.waitForTimeout(ms);
}

async function softScroll(page) {
  await page.evaluate(async () => {
    const step = Math.max(180, Math.floor(window.innerHeight * 0.35));
    const max = Math.min(document.body.scrollHeight, window.innerHeight * 2.2);
    for (let y = 0; y < max; y += step) {
      window.scrollTo({ top: y, behavior: 'smooth' });
      await new Promise((r) => setTimeout(r, 450));
    }
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }).catch(() => {});
  await page.waitForTimeout(700);
}

async function go(page, urlPath) {
  const url = urlPath.startsWith('http') ? urlPath : `${BASE}${urlPath}`;
  await page.goto(url, { waitUntil: 'domcontentloaded', timeout: 45000 });
  await page.waitForTimeout(600);
}

async function showTitle(page, opts, ms = 3400) {
  await page.setContent(titleHtml(opts), { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(ms);
}

async function showMap(page, activeN, ms = 3800) {
  await page.setContent(mapHtml(activeN), { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(ms);
}

async function login(page, user) {
  await go(page, '/hub/login/');
  await page.fill('input[name="username"]', user);
  await page.fill('input[name="password"]', PASS);
  await Promise.all([
    page.waitForNavigation({ waitUntil: 'domcontentloaded', timeout: 30000 }).catch(() => null),
    page.click('button[type="submit"], input[type="submit"]'),
  ]);
  await page.waitForTimeout(800);
}

async function logout(page) {
  await go(page, '/hub/logout/').catch(() => null);
  await page.waitForTimeout(400);
}

function findFfmpeg() {
  if (fs.existsSync(FFMPEG_LOCAL)) return FFMPEG_LOCAL;
  const which = spawnSync('which', ['ffmpeg'], { encoding: 'utf8' });
  if (which.status === 0) return which.stdout.trim();
  return null;
}

function muxMusic(videoPath, musicPath, outMp4) {
  const ffmpeg = findFfmpeg();
  if (!ffmpeg) {
    console.warn('ffmpeg not found — leaving silent WebM only');
    return null;
  }
  if (!fs.existsSync(musicPath)) {
    console.warn('music missing:', musicPath);
    return null;
  }
  // Loop music, fade in/out, keep under voice/captions; H.264 for PowerPoint/Teams
  const args = [
    '-y',
    '-i', videoPath,
    '-stream_loop', '-1',
    '-i', musicPath,
    '-filter_complex',
    '[1:a]volume=0.16,afade=t=in:st=0:d=2.5[a]',
    '-map', '0:v:0',
    '-map', '[a]',
    '-c:v', 'libx264',
    '-preset', 'fast',
    '-crf', '20',
    '-pix_fmt', 'yuv420p',
    '-c:a', 'aac',
    '-b:a', '160k',
    '-shortest',
    '-movflags', '+faststart',
    outMp4,
  ];
  console.log('Muxing music →', outMp4);
  const r = spawnSync(ffmpeg, args, { stdio: 'inherit' });
  if (r.status !== 0) {
    console.warn('ffmpeg mux failed with', r.status);
    return null;
  }
  // Soft fade-out on the last 3 seconds (second pass, in-place safe via temp)
  const probe = spawnSync(ffmpeg, ['-i', outMp4, '-hide_banner'], { encoding: 'utf8' });
  const blob = `${probe.stderr || ''}${probe.stdout || ''}`;
  const m = blob.match(/Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)/);
  if (m) {
    const dur = Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]);
    const fadeStart = Math.max(0, dur - 3);
    const tmp = `${outMp4}.fade.mp4`;
    const fade = spawnSync(
      ffmpeg,
      [
        '-y', '-i', outMp4,
        '-af', `afade=t=out:st=${fadeStart}:d=3`,
        '-c:v', 'copy', '-c:a', 'aac', '-b:a', '160k',
        '-movflags', '+faststart', tmp,
      ],
      { stdio: 'inherit' },
    );
    if (fade.status === 0 && fs.existsSync(tmp)) {
      fs.renameSync(tmp, outMp4);
    }
  }
  return outMp4;
}

(async () => {
  const browser = await chromium.launch({
    headless: true,
    args: ['--no-sandbox', '--disable-dev-shm-usage'],
  });
  const context = await browser.newContext({
    viewport: { width: 1280, height: 720 },
    recordVideo: { dir: OUT_DIR, size: { width: 1280, height: 720 } },
  });
  const page = await context.newPage();
  page.setDefaultTimeout(45000);

  // ---- Opening ----
  await showTitle(page, {
    kicker: 'Seqela  ·  Dedebit Credit and Saving Institution S.C.',
    heading: 'DECSI credit factory — product walkthrough',
    sub: 'From application to CBS disbursement: the twelve stages DECSI credit staff already know, running in one system.',
  }, 4200);
  await showMap(page, 0, 4500);

  // ============================================================
  // 1 · Application
  // ============================================================
  const s1 = STAGES[0];
  await showTitle(page, {
    kicker: 'Stage 1 of 12',
    heading: 'Application',
    sub: 'Customers start on Digital Apply. Branch staff can also register a file in the hub with CBS customer lookup.',
    stage: s1,
  }, 3200);

  await go(page, '/');
  await setStage(page, s1);
  await caption(page, 'Digital Apply is the public front door — separate from the staff hub.', 3600);
  await softScroll(page);

  await go(page, '/register/');
  await setStage(page, s1);
  await caption(page, 'Applicants register, pick a product, pay the processing fee, and submit documents online.', 3400);

  await go(page, '/hub/login/');
  await setStage(page, s1);
  await caption(page, 'Branch staff sign in at /hub/login/ — not the customer portal.', 2800);
  await login(page, 'bm.mekele');
  await setStage(page, s1);
  await caption(page, 'Branch manager Alem is in. Intake, committee votes, and post-approval live here.', 3200);

  await go(page, '/hub/create_loan_request/');
  await setStage(page, s1);
  await caption(page, 'Staff create: customer number lookup is labelled demo vs live CBS.', 3600);
  await softScroll(page);
  if (await page.locator('input[name="customer_number"]').count()) {
    await page.fill('input[name="customer_number"]', '2000050041');
    await page.fill('input[name="applicant_name"]', 'Tekeste Gebre Trading');
    await page.fill('input[name="phone_number"]', '0945517351');
    const hist = page.locator('select[name="customer_history"]');
    if (await hist.count()) await hist.selectOption({ index: 1 }).catch(() => null);
    const cat = page.locator('select[name="category"]');
    if (await cat.count() && (await cat.locator('option').count()) > 1) {
      await cat.selectOption({ index: 1 });
    }
    const coll = page.locator('select[name="collateral"]');
    if (await coll.count() && (await coll.locator('option').count()) > 1) {
      await coll.selectOption({ index: 1 });
    }
    await page.fill('input[name="amount_requested"]', '350000');
    const reason = page.locator('textarea[name="reason"]');
    if (await reason.count()) {
      await reason.fill('Working capital for inventory replenishment — factory demo.');
    }
    await caption(page, 'Submit issues the queue number that follows this file for its whole life.', 2800);
    await Promise.all([
      page.waitForNavigation({ waitUntil: 'domcontentloaded', timeout: 30000 }).catch(() => null),
      page.click('button[type="submit"], input[type="submit"]'),
    ]);
    await dwell(page, 1200);
    await setStage(page, s1);
    await caption(page, 'New file created. The rest of this walkthrough follows prepared file ' + DOC_QUEUE + '.', 3800);
  }

  // ============================================================
  // 2 · Documents
  // ============================================================
  const s2 = STAGES[1];
  await showTitle(page, {
    kicker: 'Stage 2 of 12',
    heading: 'Documents',
    sub: 'Per-product checklist. English + Amharic OCR. Officer verifies or rejects before appraisal.',
    stage: s2,
  }, 3000);

  await logout(page);
  await login(page, 'lo.mekele1');
  await go(page, `/hub/loan_request/${DOC_LOAN}/documents/`);
  await setStage(page, s2);
  await caption(page, `Documents for ${DOC_QUEUE} — checklist, upload, authenticate.`, 3800);
  await softScroll(page);
  await caption(page, 'Verified documents can prefill appraisal Sheet 1. Exceptions must clear before committee.', 3600);

  // ============================================================
  // 3 · Queue number
  // ============================================================
  const s3 = STAGES[2];
  await showTitle(page, {
    kicker: 'Stage 3 of 12',
    heading: 'Loan queue number',
    sub: 'HK-######### is issued automatically on staff create, Digital Apply, and imports. It is the ticket for every desk.',
    stage: s3,
  }, 3000);

  await go(page, '/hub/view_loan_requests/');
  await setStage(page, s3);
  await caption(page, 'Branch queue lists every HK- / DCSI- ID with status and officer.', 3800);
  await softScroll(page);

  // ============================================================
  // 4 · GPS
  // ============================================================
  const s4 = STAGES[3];
  await showTitle(page, {
    kicker: 'Stage 4 of 12',
    heading: 'GPS field visit',
    sub: 'Site coordinates, photo EXIF, map tiles. Offline tablet sync for branches with weak connectivity.',
    stage: s4,
  }, 3000);

  await go(page, `/collateral/building/${BLD}/field-visit/1/`);
  await setStage(page, s4);
  await caption(page, 'Field visit on the pledged building — capture GPS and site photos.', 4000);
  await softScroll(page);

  await go(page, `/collateral/loan/${DOC_LOAN}/land/`);
  await setStage(page, s4);
  await caption(page, 'Land and other collateral use the same GPS evidence pack.', 3200);

  // ============================================================
  // 5 · Collateral estimation
  // ============================================================
  const s5 = STAGES[4];
  await showTitle(page, {
    kicker: 'Stage 5 of 12',
    heading: 'Collateral estimation',
    sub: 'BOQ catalog, unit prices, building / land / movable totals. Engineering QA locks the value into appraisal.',
    stage: s5,
  }, 3000);

  await go(page, `/collateral/loan/${DOC_LOAN}/summary/`);
  await setStage(page, s5);
  await caption(page, 'Estimation summary — grand total feeds appraisal Sheet 5.', 3800);
  await softScroll(page);

  await logout(page);
  await login(page, 'eng.mekele');
  await go(page, '/collateral/engineering-qa/');
  await setStage(page, s5);
  await caption(page, 'Engineering QA — valuers approve or return the estimate before credit.', 3800);
  await softScroll(page);

  // ============================================================
  // 6 · Appraisal
  // ============================================================
  const s6 = STAGES[5];
  await showTitle(page, {
    kicker: 'Stage 6 of 12',
    heading: 'Loan appraisal',
    sub: 'Seven-step MSME cashflow or corporate mode: character, cashflow, E&S, collateral, recommendation, schedule.',
    stage: s6,
  }, 3200);

  await logout(page);
  await login(page, 'lo.mekele1');

  await go(page, `/hub/loan_request/${DOC_LOAN}/appraisal/step/1/`);
  await setStage(page, s6);
  await caption(page, 'Sheet 1 — customer and business. Fields labelled banking / document / officer source.', 4000);
  await softScroll(page);

  await go(page, `/hub/loan_request/${DOC_LOAN}/appraisal/step/3/`);
  await setStage(page, s6);
  await caption(page, 'Cashflow and capacity — DSCR, stress, recommended installment.', 3600);
  await softScroll(page);

  await go(page, `/hub/loan_request/${DOC_LOAN}/appraisal/step/5/`);
  await setStage(page, s6);
  await caption(page, 'Collateral sheet pulls the engineering total into the credit paper.', 3400);

  await go(page, `/hub/loan_request/${DOC_LOAN}/appraisal/step/7/`);
  await setStage(page, s6);
  await caption(page, 'Recommendation and schedule. Officer submits when gates are clear.', 3600);

  // ============================================================
  // 7 · Authorization
  // ============================================================
  const s7 = STAGES[6];
  await showTitle(page, {
    kicker: 'Stage 7 of 12',
    heading: 'Authorization',
    sub: 'Amount-routed committees: branch → district → head office → management. Votes, return-to-officer, delegations.',
    stage: s7,
  }, 3200);

  await logout(page);
  await login(page, 'bm.mekele');
  await go(page, `/hub/loan_request/${COMMITTEE_LOAN}/committee_appraisal/`);
  await setStage(page, s7);
  await caption(page, 'Committee appraisal pack — full credit story for voters.', 4000);
  await softScroll(page);

  await go(page, `/hub/loan_request/${COMMITTEE_LOAN}/committee_vote/`);
  await setStage(page, s7);
  await caption(page, 'Cast approve / decline. Tied votes and returns are handled in product.', 3600);

  await logout(page);
  await login(page, 'credit.head');
  await go(page, '/hub/manage_approval_committees/');
  await setStage(page, s7);
  await caption(page, 'Credit head configures levels and amount bands for each committee.', 3800);
  await softScroll(page);

  // ============================================================
  // 8 · Legal administration
  // ============================================================
  const s8 = STAGES[7];
  await showTitle(page, {
    kicker: 'Stage 8 of 12',
    heading: 'Legal administration',
    sub: 'After committee Approved: collateral restriction, POA, title, mortgage, notary — blockers until verified.',
    stage: s8,
  }, 3200);

  await logout(page);
  await login(page, 'bm.mekele');
  await go(page, `/hub/loan_request/${PASS_LOAN}/post_approval/`);
  await setStage(page, s8);
  await caption(page, 'Post-approval closing pack on DCSI-S0010 — legal papers before money moves.', 4200);
  await softScroll(page);
  await caption(page, 'Digital agreement and remote OTP signing sit on the same file.', 3400);

  // ============================================================
  // 9 · Processing workflow
  // ============================================================
  const s9 = STAGES[8];
  await showTitle(page, {
    kicker: 'Stage 9 of 12',
    heading: 'Processing workflow',
    sub: 'Role queues, notifications, risk desk, compliance gates, and status tracking across the file.',
    stage: s9,
  }, 3000);

  await go(page, '/hub/post_approval/');
  await setStage(page, s9);
  await caption(page, 'Post-approval queue — every file waiting on conditions or signatures.', 3600);

  await go(page, '/hub/notifications/');
  await setStage(page, s9);
  await caption(page, 'In-app notifications keep officers on SLA — appraisal aging and committee delays.', 3600);

  await logout(page);
  await login(page, 'risk.officer');
  await go(page, '/hub/risk/');
  await setStage(page, s9);
  await caption(page, 'Risk desk reviews files before or beside committee, per policy.', 3400);

  // ============================================================
  // 10 · Disbursement
  // ============================================================
  const s10 = STAGES[9];
  await showTitle(page, {
    kicker: 'Stage 10 of 12',
    heading: 'Disbursement',
    sub: 'Finance confirms readiness, previews the CBS payload, then books. Mock ledger in this lab; live Temenos at cutover.',
    stage: s10,
  }, 3400);

  await logout(page);
  await login(page, 'fin.manager');
  await go(page, '/hub/view_loan_requests_finance_manager/');
  await setStage(page, s10);
  await caption(page, 'Finance disbursement queue — only files that cleared legal and conditions.', 3800);
  await softScroll(page);

  await go(page, `/hub/update_finance_manager_approval/${PASS_LOAN}/`);
  await setStage(page, s10);
  await caption(page, 'CBS book preview and ready-to-book blockers — customer number, conditions, signatures.', 4200);
  await softScroll(page);

  // ============================================================
  // 11 · Reports & analytics
  // ============================================================
  const s11 = STAGES[10];
  await showTitle(page, {
    kicker: 'Stage 11 of 12',
    heading: 'Reports & analytics',
    sub: 'Classic branch reports plus Credit Intelligence — pipeline, collateral, aging, officer load.',
    stage: s11,
  }, 3000);

  await logout(page);
  await login(page, 'admin');
  await go(page, '/hub/view_report/');
  await setStage(page, s11);
  await caption(page, 'Classic reports — filters and exports for branch and HO.', 3400);

  await go(page, '/hub/credit-intelligence/');
  await setStage(page, s11);
  await caption(page, 'Credit Intelligence — portfolio health and operational aging in one place.', 4000);
  await softScroll(page);

  // ============================================================
  // 12 · Security & compliance
  // ============================================================
  const s12 = STAGES[11];
  await showTitle(page, {
    kicker: 'Stage 12 of 12',
    heading: 'Security & compliance',
    sub: 'Roles, MFA, audit log, Fraud/AML desk, and the go-live ops page IT uses at cutover.',
    stage: s12,
  }, 3200);

  await go(page, '/hub/mfa/setup/');
  await setStage(page, s12);
  await caption(page, 'TOTP MFA for staff. Production install sets MFA_REQUIRED=True.', 3400);

  await go(page, '/hub/security/audit/');
  await setStage(page, s12);
  await caption(page, 'Security audit log — login, lockout, MFA, idle timeout, admin actions.', 3400);

  await logout(page);
  await login(page, 'risk.officer');
  await go(page, '/hub/compliance/');
  await setStage(page, s12);
  await caption(page, 'Fraud / AML desk — cases from document and banking anomalies.', 3800);
  await softScroll(page);

  await logout(page);
  await login(page, 'admin');
  await go(page, '/hub/ops/');
  await setStage(page, s12);
  await caption(page, 'Go-live ops — license, MFA, CBS, Chapa, SMTP, SMS, backup. IT clears blockers here.', 4200);
  await softScroll(page);

  await go(page, '/hub/partners/');
  await setStage(page, s12);
  await caption(page, 'Seqela Market (staff) — price bands that support collateral valuation.', 3200);

  await logout(page);
  await go(page, '/market-portal/');
  await caption(page, 'Public market portal — dealers submit area and product prices.', 3200);

  await go(page, '/healthz/');
  await caption(page, 'Load balancers hit /healthz/ — JSON ok when Postgres is up.', 2800);

  // ---- Close ----
  await showMap(page, 12, 4000);
  await showTitle(page, {
    kicker: 'Seqela  ·  DECSI Loan Hub',
    heading: 'Factory is in the product. Cutover is configuration.',
    sub: 'UAT cases: presentation/decsi_factory_test_cases.html · Lab: http://localhost:8000 · Accounts: bm.mekele / lo.mekele1 / Demo@12345',
  }, 4800);

  const video = page.video();
  await page.close();
  await context.close();
  await browser.close();

  let webm = path.join(OUT_DIR, 'DECSI_Credit_Factory_Demo.webm');
  if (video) {
    const src = await video.path();
    if (src && src !== webm && fs.existsSync(src)) {
      fs.renameSync(src, webm);
    } else if (src && fs.existsSync(src)) {
      webm = src;
    }
  }
  console.log('Wrote', webm);

  const mp4 = path.join(OUT_DIR, 'DECSI_Credit_Factory_Demo.mp4');
  const muted = path.join(OUT_DIR, 'DECSI_Credit_Factory_Demo_silent.webm');
  try {
    if (webm !== muted && fs.existsSync(webm)) {
      fs.copyFileSync(webm, muted);
    }
  } catch (_) { /* ignore */ }

  const done = muxMusic(webm, MUSIC, mp4);
  if (done) {
    // Also rebuild webm with audio for browsers that prefer webm
    const ffmpeg = findFfmpeg();
    if (ffmpeg) {
      const webmOut = path.join(OUT_DIR, 'DECSI_Credit_Factory_Demo.webm');
      const args = [
        '-y', '-i', muted, '-stream_loop', '-1', '-i', MUSIC,
        '-filter_complex',
        '[1:a]volume=0.18,afade=t=in:st=0:d=2[a]',
        '-map', '0:v:0', '-map', '[a]',
        '-c:v', 'copy', '-c:a', 'libopus', '-b:a', '128k', '-shortest',
        webmOut,
      ];
      const r = spawnSync(ffmpeg, args, { stdio: 'inherit' });
      if (r.status === 0) console.log('Wrote', webmOut, '(with music)');
      else console.log('WebM+audio remux skipped; MP4 is the deliverable:', done);
    }
    console.log('Deliverable:', done);
  }
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
