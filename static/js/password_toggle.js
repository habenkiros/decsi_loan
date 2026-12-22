/* Show / hide button on every password field.
 *
 * Adds an eye button inside each <input type="password">, including fields added
 * later (modals, dynamic forms). The field goes back to hidden before its form is
 * submitted, so browsers never store the password as plain text.
 * Opt out on a field with data-no-toggle.
 */
(function () {
  'use strict';

  var EYE = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" focusable="false">' +
    '<path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" ' +
    'd="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/>' +
    '<circle cx="12" cy="12" r="3" fill="none" stroke="currentColor" stroke-width="2"/></svg>';
  var EYE_OFF = '<svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true" focusable="false">' +
    '<path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" ' +
    'd="M10.6 5.1A9.9 9.9 0 0 1 12 5c6.4 0 10 7 10 7a17.6 17.6 0 0 1-3.2 4.1M6.6 6.6A17.4 17.4 0 0 0 2 12s3.6 7 10 7a9.6 9.6 0 0 0 5.4-1.6"/>' +
    '<path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" d="M3 3l18 18"/>' +
    '<path fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/></svg>';

  function setShown(input, btn, shown) {
    input.type = shown ? 'text' : 'password';
    btn.innerHTML = shown ? EYE_OFF : EYE;
    btn.setAttribute('aria-pressed', shown ? 'true' : 'false');
    var label = shown ? 'Hide password' : 'Show password';
    btn.setAttribute('aria-label', label);
    btn.title = label;
  }

  function enhance(input) {
    if (input.dataset.pwToggle || input.hasAttribute('data-no-toggle')) return;
    input.dataset.pwToggle = '1';

    var wrap = document.createElement('span');
    var display = window.getComputedStyle(input).display;
    wrap.className = 'pw-toggle-wrap' + (display === 'block' || input.offsetWidth >= input.parentNode.clientWidth - 4
      ? ' pw-toggle-block' : '');
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    input.classList.add('pw-toggle-input');

    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'pw-toggle-btn';
    setShown(input, btn, false);
    if (input.disabled) btn.disabled = true;
    wrap.appendChild(btn);

    btn.addEventListener('mousedown', function (e) { e.preventDefault(); });  // keep focus in the field
    btn.addEventListener('click', function () {
      var start = input.selectionStart, end = input.selectionEnd;
      setShown(input, btn, input.type === 'password');
      input.focus();
      try { if (start !== null) input.setSelectionRange(start, end); } catch (err) { /* type switch */ }
    });

    if (input.form && !input.form.dataset.pwToggleSubmit) {
      input.form.dataset.pwToggleSubmit = '1';
      input.form.addEventListener('submit', function () {
        var fields = input.form.querySelectorAll('input[data-pw-toggle]');
        Array.prototype.forEach.call(fields, function (f) {
          var b = f.parentNode.querySelector('.pw-toggle-btn');
          if (b && f.type === 'text') setShown(f, b, false);
        });
      });
    }
  }

  function scan(root) {
    var fields = (root || document).querySelectorAll('input[type="password"]');
    Array.prototype.forEach.call(fields, enhance);
  }

  function start() {
    scan(document);
    if (!window.MutationObserver) return;
    new MutationObserver(function (records) {
      records.forEach(function (r) {
        Array.prototype.forEach.call(r.addedNodes, function (node) {
          if (node.nodeType !== 1) return;
          if (node.matches && node.matches('input[type="password"]')) enhance(node);
          else if (node.querySelectorAll) scan(node);
        });
      });
    }).observe(document.body, { childList: true, subtree: true });
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start);
  else start();
})();
