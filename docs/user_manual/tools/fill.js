// Helpers injected into every page by capture.js.
// __fill(form, {name: value}) fills a form; __submit(form, values, buttonText) fills and submits it.
// form = CSS selector or index into document.forms. Select values match the option value, or part of
// the option text, or '#n' for the n-th option. Returns an 'ERR …' string when something is missing.
window.__form = function (sel) {
  return typeof sel === 'number' ? document.querySelectorAll('form')[sel] : document.querySelector(sel);
};
window.__fill = function (sel, vals) {
  const f = window.__form(sel);
  if (!f) return 'ERR no form ' + sel;
  for (const [k, v] of Object.entries(vals || {})) {
    const els = f.querySelectorAll(`[name="${k}"]`);
    if (!els.length) return 'ERR no field ' + k;
    const e = els[0];
    if (e.type === 'checkbox') { e.checked = !!v; continue; }
    if (e.type === 'radio') { const r = [...els].find((x) => x.value == v); if (r) r.checked = true; continue; }
    if (e.tagName === 'SELECT') {
      let o;
      if (String(v).startsWith('#')) o = e.options[Number(String(v).slice(1))];
      else o = [...e.options].find((x) => x.value == v) || [...e.options].find((x) => x.text.trim().toLowerCase().includes(String(v).toLowerCase()));
      if (!o) return 'ERR no option ' + k + '=' + v;
      e.value = o.value; e.dispatchEvent(new Event('change', { bubbles: true })); continue;
    }
    e.value = v; e.dispatchEvent(new Event('input', { bubbles: true }));
  }
  return f;
};
window.__submit = function (sel, vals, btnText) {
  const f = window.__fill(sel, vals);
  if (typeof f === 'string') return f;
  const b = btnText ? [...f.querySelectorAll('button,input[type=submit]')].find((x) => (x.textContent || x.value).trim().includes(btnText)) : null;
  if (btnText && !b) return 'ERR no button ' + btnText;
  f.requestSubmit(b || undefined);
  return 'ok';
};
// Click the first button whose text contains `text` (optionally inside `scope`), submitting its form.
window.__click = function (text, scope) {
  const root = scope ? document.querySelector(scope) : document;
  const b = root && [...root.querySelectorAll('button,input[type=submit]')].find((x) => (x.textContent || x.value).trim().includes(text));
  if (!b) return 'ERR no button ' + text;
  if (b.form && (b.type === 'submit' || b.tagName === 'INPUT')) b.form.requestSubmit(b); else b.click();
  return 'ok';
};
