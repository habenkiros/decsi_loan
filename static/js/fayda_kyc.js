(function (global) {
  function csrfToken() {
    var el = document.querySelector('[name=csrfmiddlewaretoken]');
    if (el && el.value) return el.value;
    var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    return m ? decodeURIComponent(m[1]) : '';
  }

  function $(id) {
    return id ? document.getElementById(id) : null;
  }

  function init(opts) {
    var finEl = $(opts.finId);
    var btn = $(opts.lookupBtnId);
    var statusEl = $(opts.statusId);
    var card = $(opts.cardId);
    var otpPanel = $(opts.otpPanelId);
    var otpEl = $(opts.otpId);
    var otpBtn = $(opts.otpBtnId);
    if (!finEl || !btn) return;

    var challengeId = '';

    function setStatus(msg, ok, warn) {
      if (!statusEl) return;
      statusEl.textContent = msg || '';
      statusEl.style.color = warn ? '#9a3412' : (ok ? '#0a6b2e' : '#9b2c2c');
    }

    function showOtp(show) {
      if (!otpPanel) return;
      otpPanel.hidden = !show;
      otpPanel.style.display = show ? '' : 'none';
    }

    function isEmpty(el) {
      if (!el) return true;
      var v = (el.value || '').trim();
      return !v || v === '0953333311';
    }

    function fill(p) {
      if (!p) return;
      var nameEl = $(opts.nameId);
      var phoneEl = $(opts.phoneId);
      if (nameEl && p.name && (opts.fillNameAlways || isEmpty(nameEl))) nameEl.value = p.name;
      if (phoneEl && p.phone_number && (opts.fillPhoneAlways || isEmpty(phoneEl))) phoneEl.value = p.phone_number;
      if (opts.fillNameAlways && nameEl && p.name) nameEl.value = p.name;
      if (opts.fillPhoneAlways && phoneEl && p.phone_number) phoneEl.value = p.phone_number;
      if (card) {
        var setTxt = function (id, val) {
          var n = $(id);
          if (n) n.textContent = val || '—';
        };
        setTxt(opts.cardNameId, p.name);
        setTxt(opts.cardPhoneId, p.phone_number);
        setTxt(opts.cardDobId, [p.gender, p.date_of_birth, p.age ? ('age ' + p.age) : ''].filter(Boolean).join(' · '));
        setTxt(opts.cardAddrId, p.home_address);
        var cmpEl = $(opts.compareId);
        if (cmpEl) {
          var cmp = p.cbs_compare || {};
          if (cmp.compared) {
            cmpEl.hidden = false;
            cmpEl.textContent = cmp.summary || '';
            cmpEl.style.color = cmp.match === false ? '#9a3412' : '#0a6b2e';
          } else {
            cmpEl.hidden = true;
          }
        }
        card.hidden = false;
        card.style.display = '';
      }
    }

    function customerNumber() {
      var el = $(opts.customerNumberId);
      return el ? (el.value || '').trim() : '';
    }

    function lookup() {
      var fin = (finEl.value || '').trim();
      if (fin.replace(/\D/g, '').length < 12) {
        setStatus('Enter a 12-digit Fayda FIN.', false);
        return;
      }
      setStatus('Checking Fayda…', true);
      btn.disabled = true;
      var url = opts.lookupUrl + (opts.lookupUrl.indexOf('?') >= 0 ? '&' : '?') +
        'fin=' + encodeURIComponent(fin) +
        '&customer_number=' + encodeURIComponent(customerNumber());
      fetch(url, { credentials: 'same-origin', headers: { 'Accept': 'application/json' } })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
        .then(function (res) {
          btn.disabled = false;
          if (!res.ok || !res.j.ok) {
            setStatus((res.j && res.j.error) || 'Fayda ID not found.', false);
            if (card) {
              card.hidden = true;
              card.style.display = 'none';
            }
            showOtp(false);
            return;
          }
          if (res.j.otp_required) {
            setStatus(res.j.message || 'Request the OTP, then enter it.', true);
            showOtp(true);
            if (otpEl) otpEl.focus();
            return;
          }
          showOtp(false);
          setStatus(res.j.message || 'Fayda identity verified.', true, (res.j.data_source || {}).code === 'fallback');
          fill(res.j.profile || {});
        })
        .catch(function () {
          btn.disabled = false;
          setStatus('Fayda lookup failed. Try again.', false);
        });
    }

    function sendOtp() {
      var fin = (finEl.value || '').trim();
      setStatus('Sending OTP…', true);
      fetch(opts.otpUrl, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Accept': 'application/json',
          'Content-Type': 'application/json',
          'X-CSRFToken': csrfToken()
        },
        body: JSON.stringify({
          action: 'send',
          fin: fin,
          customer_number: customerNumber()
        })
      })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
        .then(function (res) {
          if (!res.ok || !res.j.ok) {
            setStatus((res.j && (res.j.error || res.j.message)) || 'Could not send OTP.', false);
            return;
          }
          challengeId = res.j.challenge_id || '';
          showOtp(true);
          setStatus(res.j.message || 'OTP sent.', true);
          if (otpEl) otpEl.focus();
        })
        .catch(function () { setStatus('OTP send failed.', false); });
    }

    function verifyOtp() {
      var fin = (finEl.value || '').trim();
      var otp = otpEl ? (otpEl.value || '').trim() : '';
      if (!otp) {
        setStatus('Enter the OTP from Fayda.', false);
        return;
      }
      if (otpBtn) otpBtn.disabled = true;
      fetch(opts.otpUrl, {
        method: 'POST',
        credentials: 'same-origin',
        headers: {
          'Accept': 'application/json',
          'Content-Type': 'application/json',
          'X-CSRFToken': csrfToken()
        },
        body: JSON.stringify({
          action: 'verify',
          fin: fin,
          otp: otp,
          challenge_id: challengeId,
          customer_number: customerNumber()
        })
      })
        .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, j: j }; }); })
        .then(function (res) {
          if (otpBtn) otpBtn.disabled = false;
          if (!res.ok || !res.j.ok) {
            setStatus((res.j && (res.j.error || res.j.message)) || 'OTP did not match.', false);
            return;
          }
          showOtp(false);
          setStatus(res.j.message || 'Fayda identity verified.', true);
          fill(res.j.profile || {});
        })
        .catch(function () {
          if (otpBtn) otpBtn.disabled = false;
          setStatus('OTP verify failed.', false);
        });
    }

    btn.addEventListener('click', function () {
      if (opts.otpFirst) {
        sendOtp();
      } else {
        lookup();
      }
    });
    finEl.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        btn.click();
      }
    });
    if (otpBtn) otpBtn.addEventListener('click', verifyOtp);
    if (otpEl) {
      otpEl.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') {
          e.preventDefault();
          verifyOtp();
        }
      });
    }
    var sendBtn = $(opts.sendOtpBtnId);
    if (sendBtn) sendBtn.addEventListener('click', sendOtp);
  }

  global.FaydaKyc = { init: init };
})(window);
