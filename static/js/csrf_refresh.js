/* Keep form CSRF tokens current.
 *
 * Django gives out a new CSRF token at every sign-in. A page that was opened
 * before that (another tab, a page served from the offline cache, or one
 * restored with the Back button) still carries the old token, so its first
 * submit fails with "CSRF verification failed" and only works after a refresh.
 *
 * Just before any form is submitted, copy the current csrftoken cookie into
 * its csrfmiddlewaretoken field. Django accepts the cookie value as the form
 * token, so the submit uses whatever the browser holds right now.
 */
(function () {
  'use strict';

  function readCookie(name) {
    var parts = document.cookie ? document.cookie.split(';') : [];
    for (var i = 0; i < parts.length; i++) {
      var c = parts[i].trim();
      if (c.indexOf(name + '=') === 0) {
        return decodeURIComponent(c.substring(name.length + 1));
      }
    }
    return '';
  }

  function refreshForm(form) {
    if (!form || !form.querySelectorAll) return;
    var token = readCookie('csrftoken');
    if (!token) return;
    var inputs = form.querySelectorAll('input[name="csrfmiddlewaretoken"]');
    for (var i = 0; i < inputs.length; i++) {
      inputs[i].value = token;
    }
  }

  // Capture phase so the token is fixed before other submit handlers run.
  document.addEventListener('submit', function (e) { refreshForm(e.target); }, true);

  // form.submit() from scripts skips the submit event; cover it too.
  var nativeSubmit = HTMLFormElement.prototype.submit;
  HTMLFormElement.prototype.submit = function () {
    refreshForm(this);
    return nativeSubmit.apply(this, arguments);
  };

  window.HubCsrf = { token: function () { return readCookie('csrftoken'); }, refreshForm: refreshForm };
})();
