#!/usr/bin/env node
// User-manual screenshot engine: drives headless Chrome over the DevTools protocol.
// Usage: node capture.js <jobs.json> <outdir>   (env: BASE, SEED_PW, CHROME)
//
// jobs.json = [{ user, portal: 'hub'|'apply', login, password, theme, w, h, shots: [step, ...] }, ...]
// Each job signs in once (user null = not signed in), then runs its steps in order.
// A step may have:
//   url      page to open (relative to BASE)
//   js       script to run after load (may return a promise)
//   files    [{sel, path, max}] set file inputs
//   submit   script that submits a form (waits for the next page)
//   probe    script whose return value is stored in the report (no screenshot)
//   noshot   true = no screenshot (the page's flash messages are stored instead)
//   name     screenshot file name (without .png)
//   full     true = whole page (up to maxH px); sel = one element only
// Report: <outdir>/_report.json with every step's URL, title/heading or messages, and errors.
'use strict';
const { spawn } = require('child_process');
const fs = require('fs');
const path = require('path');
const os = require('os');

const BASE = process.env.BASE || 'http://127.0.0.1:8765';
const PW = process.env.SEED_PW || '';
const CHROME = process.env.CHROME || 'google-chrome';
const PORT = Number(process.env.CDP_PORT || 9447);
const [jobsFile, outDir] = process.argv.slice(2);
if (!jobsFile || !outDir) { console.error('usage: node capture.js jobs.json outdir'); process.exit(2); }
const jobs = JSON.parse(fs.readFileSync(jobsFile, 'utf8'));
fs.mkdirSync(outDir, { recursive: true });
const W = 1366, H = 860;
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const FILL = fs.readFileSync(path.join(__dirname, 'fill.js'), 'utf8');
const MSG = `[...document.querySelectorAll('.flash-messages li,.messages li,.errorlist li,[role=alert]')].map(e=>e.textContent.trim()).filter(Boolean).join(' / ').slice(0,400)`;

async function main() {
  const prof = fs.mkdtempSync(path.join(os.tmpdir(), 'manual-cdp-'));
  const chrome = spawn(CHROME, ['--headless=new', `--remote-debugging-port=${PORT}`, `--user-data-dir=${prof}`,
    '--no-first-run', '--hide-scrollbars', '--force-device-scale-factor=1', '--lang=en-US', 'about:blank'], { stdio: 'ignore' });
  let ver;
  for (let i = 0; i < 60 && !ver; i++) { try { ver = await (await fetch(`http://127.0.0.1:${PORT}/json/version`)).json(); } catch { await sleep(250); } }
  if (!ver) throw new Error('Chrome did not start');
  const ws = new WebSocket(ver.webSocketDebuggerUrl);
  await new Promise((r) => ws.addEventListener('open', r));
  let id = 0; const pending = new Map(); const waiters = [];
  ws.addEventListener('message', (ev) => {
    const m = JSON.parse(ev.data);
    if (m.id && pending.has(m.id)) { const p = pending.get(m.id); pending.delete(m.id); m.error ? p.rej(new Error(JSON.stringify(m.error))) : p.res(m.result); return; }
    if (m.method === 'Page.javascriptDialogOpening') { // confirm()/alert(): always answer OK
      ws.send(JSON.stringify({ id: ++id, method: 'Page.handleJavaScriptDialog', params: { accept: true }, sessionId: m.sessionId })); return;
    }
    for (const w of waiters.slice()) if (w.method === m.method && w.sid === m.sessionId) { waiters.splice(waiters.indexOf(w), 1); w.res(m.params); }
  });
  const send = (method, params = {}, sessionId) => new Promise((res, rej) => { const i = ++id; pending.set(i, { res, rej }); ws.send(JSON.stringify({ id: i, method, params, sessionId })); });
  const waitFor = (method, sid, ms = 20000) => Promise.race([new Promise((res) => waiters.push({ method, sid, res })), sleep(ms)]);
  const report = { steps: [], errors: [] };

  for (const job of jobs) {
    const jw = job.w || W, jh = job.h || H;
    const { browserContextId } = await send('Target.createBrowserContext');
    const { targetId } = await send('Target.createTarget', { url: 'about:blank', browserContextId });
    const { sessionId: s } = await send('Target.attachToTarget', { targetId, flatten: true });
    await send('Page.enable', {}, s); await send('Runtime.enable', {}, s);
    await send('Page.addScriptToEvaluateOnNewDocument', { source: FILL }, s);
    const metrics = (height) => send('Emulation.setDeviceMetricsOverride', { width: jw, height, deviceScaleFactor: 1, mobile: !!job.mobile }, s);
    await metrics(jh);
    const ev = async (expr) => {
      const r = await send('Runtime.evaluate', { expression: expr, awaitPromise: true, returnByValue: true }, s);
      if (r.exceptionDetails) throw new Error('script error: ' + (r.exceptionDetails.exception?.description || r.exceptionDetails.text));
      return r.result.value;
    };
    const go = async (url) => { const w = waitFor('Page.loadEventFired', s); await send('Page.navigate', { url: url.startsWith('http') ? url : BASE + url }, s); await w; await sleep(job.settle || 600); };
    const theme = job.theme || 'light';
    const label = job.user || '(public)';
    try {
      if (job.user) {
        await go(job.portal === 'apply' ? '/login/' : '/hub/login/');
        const w = waitFor('Page.loadEventFired', s);
        const ok = await ev(`(()=>{const p=document.querySelector('input[type=password]');const u=document.querySelector('#username')||p&&p.form.querySelector('input[type=text],input[type=tel],input:not([type])');if(!u||!p)return 'no form';u.value=${JSON.stringify(job.login || job.user)};p.value=${JSON.stringify(job.password || PW)};p.form.requestSubmit();return 'ok'})()`);
        if (ok !== 'ok') throw new Error('login form not found');
        await w; await sleep(700);
        const where = await ev('location.pathname');
        if (/login/.test(where)) throw new Error(`login failed (still on ${where}): ${await ev(MSG)}`);
      }
      for (const st of job.shots || []) {
        const tag = st.name || st.url || '?';
        try {
          if (st.url) await go(st.url);
          await ev(`try{document.documentElement.setAttribute('data-theme','${theme}')}catch(e){}`);
          if (st.js) { const r = await ev(st.js); if (typeof r === 'string' && r.startsWith('ERR')) throw new Error(r); await sleep(st.wait || 400); }
          if (st.files) {
            const { root } = await send('DOM.getDocument', { depth: 1 }, s);
            for (const f of st.files) {
              const { nodeIds } = await send('DOM.querySelectorAll', { nodeId: root.nodeId, selector: f.sel }, s);
              if (!nodeIds.length) throw new Error('no file input ' + f.sel);
              for (const nid of nodeIds.slice(0, f.max || 50)) await send('DOM.setFileInputFiles', { nodeId: nid, files: [f.path] }, s);
            }
          }
          if (st.submit) {
            const w2 = waitFor('Page.loadEventFired', s);
            const r = await ev(st.submit);
            if (typeof r === 'string' && r.startsWith('ERR')) throw new Error(r);
            await w2; await sleep(st.wait || 700);
          }
          const at = await ev(`location.pathname+location.search`);
          if (st.probe) { report.steps.push({ job: label, name: tag, at, probe: await ev(st.probe) }); continue; }
          if (st.noshot) { report.steps.push({ job: label, name: tag, at, messages: await ev(MSG) }); continue; }
          let clip = null;
          if (st.sel) {
            const r = await ev(`(()=>{const e=document.querySelector(${JSON.stringify(st.sel)});if(!e)return null;e.scrollIntoView({block:'start'});const b=e.getBoundingClientRect();return {x:b.left+scrollX,y:b.top+scrollY,w:b.width,h:b.height}})()`);
            if (!r) throw new Error('element not found ' + st.sel);
            clip = { x: Math.max(0, r.x - 8), y: Math.max(0, r.y - 8), width: Math.min(r.w + 16, jw), height: Math.min(r.h + 16, st.maxH || 1800), scale: 1 };
          }
          let grown = false;
          if (st.full) {
            const ph = await ev(`Math.min(document.documentElement.scrollHeight, ${st.maxH || 2400})`);
            if (ph > jh) { await metrics(ph); grown = true; await sleep(350); }
          }
          const img = await send('Page.captureScreenshot', Object.assign({ format: 'png' }, clip ? { clip, captureBeyondViewport: true } : {}), s);
          if (grown) await metrics(jh);
          fs.writeFileSync(path.join(outDir, st.name + '.png'), Buffer.from(img.data, 'base64'));
          report.steps.push({ job: label, name: tag, at, heading: await ev(`(document.querySelector('h1,h2')||{}).textContent?.trim()||document.title`) });
        } catch (e) { report.errors.push({ job: label, step: tag, err: String(e.message || e) }); }
      }
    } catch (e) { report.errors.push({ job: label, err: String(e.message || e) }); }
    await send('Target.disposeBrowserContext', { browserContextId });
  }
  fs.writeFileSync(path.join(outDir, '_report.json'), JSON.stringify(report, null, 2));
  console.log(JSON.stringify({ steps: report.steps.length, errors: report.errors }, null, 1));
  ws.close();
  await new Promise((r) => { chrome.once('exit', r); chrome.kill(); setTimeout(r, 5000); });
  try { fs.rmSync(prof, { recursive: true, force: true, maxRetries: 5, retryDelay: 200 }); } catch { /* temp folder; ignore */ }
}
main().catch((e) => { console.error(e); process.exit(1); });
