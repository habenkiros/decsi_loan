(function () {
  var timeout = parseInt(document.body.getAttribute('data-idle-timeout') || '0', 10);
  var warning = parseInt(document.body.getAttribute('data-idle-warning') || '120', 10);
  var keepaliveUrl = document.body.getAttribute('data-idle-keepalive') || '';
  if (!timeout || timeout <= 0 || !keepaliveUrl) return;

  var lastActivity = Date.now();
  var warned = false;
  var banner;
  var guardRunning = false;

  var leaving = false;

  function csrfToken() {
    return decodeURIComponent((document.cookie.match(/(?:^|; )csrftoken=([^;]+)/) || [])[1] || '');
  }

  function goToLogin() {
    // End the server session first. Other tabs or background requests may have kept
    // it alive, and the sign-in page would then treat this user as still signed in.
    if (leaving) return;
    leaving = true;
    var login = document.body.getAttribute('data-idle-login') || '/hub/login/';
    var logoutUrl = document.body.getAttribute('data-idle-logout') || '';
    var here = window.location.pathname + window.location.search;
    var target = login + (login.indexOf('?') === -1 ? '?' : '&') + 'next=' + encodeURIComponent(here);
    function go() { window.location.href = target; }
    function goPlain() { window.location.href = login; }
    if (!logoutUrl) { goPlain(); return; }
    try {
      fetch(logoutUrl, {
        method: 'POST',
        headers: { 'X-CSRFToken': csrfToken(), 'X-Requested-With': 'XMLHttpRequest' },
        credentials: 'same-origin',
      }).then(function (r) { if (r.ok) { go(); } else { goPlain(); } }, goPlain);
    } catch (e) {
      goPlain();
    }
  }

  function ping() {
    var csrf = csrfToken();
    try {
      fetch(keepaliveUrl, {
        method: 'POST',
        headers: {
          'X-CSRFToken': csrf,
          'X-Requested-With': 'XMLHttpRequest',
        },
        credentials: 'same-origin',
      });
    } catch (e) {}
  }

  function showWarning(secondsLeft) {
    if (!banner) {
      banner = document.createElement('div');
      banner.setAttribute('role', 'alertdialog');
      banner.style.cssText = 'position:fixed;z-index:9999;left:50%;bottom:1.5rem;transform:translateX(-50%);max-width:28rem;background:#14241c;color:#fff;padding:0.85rem 1.1rem;border-radius:8px;font:500 0.95rem/1.4 system-ui,sans-serif;';
      document.body.appendChild(banner);
    }
    banner.textContent = 'Your session will end in ' + secondsLeft + ' seconds due to inactivity. Move the mouse or press a key to stay signed in.';
    banner.hidden = false;
  }

  function hideWarning() {
    if (banner) banner.hidden = true;
    warned = false;
  }

  function onActivity() {
    lastActivity = Date.now();
    if (warned) {
      hideWarning();
      ping();
    }
  }

  ['mousemove', 'keydown', 'click', 'touchstart'].forEach(function (evt) {
    document.addEventListener(evt, onActivity, { passive: true });
  });

  setInterval(function () {
    var idle = (Date.now() - lastActivity) / 1000;
    var left = Math.max(0, Math.floor(timeout - idle));
    if (left <= 0) {
      // Offline field pages: the sign-in page cannot load and the form would be lost.
      // The page's guard (collateral_offline.js) says whether to stay; the server
      // still ends the session, and uploads ask for sign-in when back online.
      if (typeof window.HubIdleGuard === 'function') {
        if (guardRunning) return;
        guardRunning = true;
        Promise.resolve(window.HubIdleGuard()).then(function (stay) {
          guardRunning = false;
          if (stay) {
            lastActivity = Date.now();
            hideWarning();
          } else {
            goToLogin();
          }
        }, function () {
          guardRunning = false;
          goToLogin();
        });
        return;
      }
      goToLogin();
      return;
    }
    if (left <= warning) {
      warned = true;
      showWarning(left);
    }
  }, 1000);
})();
