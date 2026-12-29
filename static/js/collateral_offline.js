/**
 * Collateral offline PWA: queue field actions offline, sync with production retries.
 */
(function () {
  'use strict';

  var cfg = window.COLLATERAL_OFFLINE || {};
  var csrfToken = cfg.csrfToken || '';
  var syncUrl = cfg.syncUrl || '/collateral/offline/sync/';
  var pingUrl = cfg.pingUrl || '/collateral/offline/ping/';
  var bundleUrlTpl = cfg.bundleUrlTpl || '/collateral/offline/bundle/{id}/';
  var swUrl = cfg.swUrl || '/collateral/sw.js';
  var SYNC_TIMEOUT_MS = 30000;
  var AUTO_RETRY_INTERVAL_MS = 5000;
  var SYNC_CONCURRENCY = 3;
  var REACHABLE_TTL_MS = 8000;
  var syncInFlight = false;
  var syncAgainOpts = null;
  var autoRetryTimer = null;
  var lastReachableAt = 0;
  var lastReachable = false;
  // Server reachable but nobody signed in (session ended while in the field).
  var lastAuthOk = true;
  var LAST_USER_KEY = 'collateral_offline_last_user';
  var loginUrl = cfg.loginUrl || '/hub/login/';

  function rememberedUser() {
    try { return window.localStorage.getItem(LAST_USER_KEY) || ''; } catch (e) { return ''; }
  }

  function rememberUser(username) {
    if (!username) return;
    try { window.localStorage.setItem(LAST_USER_KEY, username); } catch (e) { /* private mode */ }
  }

  function isLoginResponse(res) {
    if (!res) return false;
    if (res.redirected && /\/login\//.test(res.url || '')) return true;
    var type = (res.headers && res.headers.get('content-type')) || '';
    // Django answers a stale/missing CSRF token with an HTML 403 page.
    return res.status === 403 && type.indexOf('application/json') === -1;
  }

  function showSignIn(show) {
    var link = $('offline-signin-link');
    if (!link) return;
    link.hidden = !show;
    if (show) {
      link.href = loginUrl + '?next=' + encodeURIComponent(window.location.pathname + window.location.search);
    }
  }

  function $(id) { return document.getElementById(id); }

  function setStatus(text, kind) {
    var el = $('offline-status-text');
    var banner = $('offline-status-banner');
    if (el) el.textContent = text;
    if (banner) {
      banner.classList.remove('offline-online', 'offline-offline', 'offline-syncing', 'offline-warn');
      banner.classList.add(kind || 'offline-online');
    }
  }

  var KIND_LABEL = { photo: 'Photo', building_site: 'Site details', asset_site: 'Site details', boq: 'Quantities (BOQ)' };

  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function whenText(iso) {
    var t = Date.parse(iso || '');
    if (isNaN(t)) return '';
    var d = new Date(t);
    return d.toLocaleDateString() + ' ' + d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  }

  function isGpsError(row) {
    return (row.kind === 'photo' || row.kind === 'building_site' || row.kind === 'asset_site') &&
      /gps|attestation/i.test(row.last_error || '');
  }

  function attestAndRetry(row, note) {
    var p = row.kind === 'photo' ? '' : 'site_';
    return CollateralOfflineDB.updateItem(row.id, function (r) {
      r.fields = r.fields || {};
      r.fields[p + 'gps_weak_ack'] = '1';
      // Marked so reviewers can see the note was written at upload, not on site.
      r.fields[p + 'gps_attestation_note'] = ('[added at upload] ' + note).slice(0, 500);
    }).then(function () {
      return CollateralOfflineDB.resetForManualRetry(row.id);
    }).then(function () {
      return runSync({ force: true, silent: false });
    });
  }

  function queueRowNode(row) {
    var li = el('li', 'offline-queue-item offline-queue-' + (row.status || 'pending'));
    if (row.image && row.image.data_base64) {
      var img = el('img', 'offline-queue-thumb');
      img.alt = '';
      img.src = 'data:' + (row.image.type || 'image/jpeg') + ';base64,' + row.image.data_base64;
      li.appendChild(img);
    }
    var body = el('div', 'offline-queue-body');
    var caption = (row.fields && row.fields.caption) || '';
    caption = caption.replace(/\s*offline:\S+/g, '');
    body.appendChild(el('strong', null, (KIND_LABEL[row.kind] || row.kind) + (caption ? ' — ' + caption : '')));
    body.appendChild(el('span', 'offline-queue-when', ' saved ' + whenText(row.created_at)));
    var state;
    if (row.status === 'abandoned') state = 'Needs your action: ' + (row.last_error || 'upload failed');
    else if (row.status === 'failed') state = 'Will retry: ' + (row.last_error || 'upload failed');
    else state = 'Waiting to upload';
    body.appendChild(el('div', 'offline-queue-state', state));

    var actions = el('div', 'offline-queue-actions');
    if (row.status === 'abandoned' && isGpsError(row)) {
      var note = el('textarea', 'offline-queue-note');
      note.rows = 2;
      note.placeholder = 'How you checked the location on site (at least 10 characters)';
      var attest = el('button', 'field-btn field-btn-primary', 'I attest it was taken on site — upload');
      attest.type = 'button';
      attest.addEventListener('click', function () {
        var text = String(note.value || '').trim();
        if (text.length < 10) {
          alert('Write at least 10 characters about how you checked the location.');
          note.focus();
          return;
        }
        attest.disabled = true;
        attestAndRetry(row, text).catch(function () { attest.disabled = false; });
      });
      body.appendChild(note);
      actions.appendChild(attest);
    } else if (row.status === 'abandoned') {
      var retry = el('button', 'field-btn field-btn-secondary', 'Retry');
      retry.type = 'button';
      retry.addEventListener('click', function () {
        CollateralOfflineDB.resetForManualRetry(row.id).then(function () {
          return runSync({ force: true, silent: false });
        });
      });
      actions.appendChild(retry);
    }
    var remove = el('button', 'field-btn field-btn-secondary', 'Remove');
    remove.type = 'button';
    remove.addEventListener('click', function () {
      if (!confirm('Remove this ' + (KIND_LABEL[row.kind] || 'capture').toLowerCase() +
          ' from the phone? It has not been uploaded and cannot be recovered.')) return;
      CollateralOfflineDB.removeItem(row.id).then(updatePendingBadge);
    });
    actions.appendChild(remove);
    body.appendChild(actions);
    li.appendChild(body);
    return li;
  }

  /** What this phone still holds for the open loan, with thumbnails and errors. */
  function renderQueue() {
    var box = $('offline-queue');
    if (!box || !window.CollateralOfflineDB || !cfg.loanRequestId) return;
    CollateralOfflineDB.listForLoan(cfg.loanRequestId).then(function (rows) {
      box.textContent = '';
      box.hidden = !rows.length;
      if (!rows.length) return;
      var photos = rows.filter(function (r) { return r.kind === 'photo'; }).length;
      box.appendChild(el('p', 'offline-queue-title',
        'On this phone, not uploaded yet: ' + rows.length + ' item(s)' +
        (photos ? ', ' + photos + ' photo(s)' : '') + '.'));
      var list = el('ul', 'offline-queue-list');
      rows.forEach(function (row) { list.appendChild(queueRowNode(row)); });
      box.appendChild(list);
    }).catch(function () { /* IndexedDB unavailable */ });
  }

  function updatePendingBadge() {
    if (!window.CollateralOfflineDB) return;
    renderQueue();
    CollateralOfflineDB.queueStats().then(function (stats) {
      var active = (stats.pending || 0) + (stats.failed || 0);
      var badge = $('offline-pending-count');
      if (badge) {
        badge.textContent = String(active);
        badge.hidden = active === 0;
      }
      var abandonedBadge = $('offline-abandoned-count');
      if (abandonedBadge) {
        abandonedBadge.textContent = String(stats.abandoned || 0);
        abandonedBadge.hidden = !stats.abandoned;
      }
      var syncBtn = $('offline-sync-btn');
      if (syncBtn) syncBtn.disabled = (active === 0 && !(stats.abandoned)) || !navigator.onLine;
      var retryAbandonedBtn = $('offline-retry-abandoned-btn');
      if (retryAbandonedBtn) {
        retryAbandonedBtn.hidden = !stats.abandoned;
        retryAbandonedBtn.disabled = !navigator.onLine || !stats.abandoned;
      }
    });
  }

  function refreshOnlineUi() {
    var apply = function (reachable) {
      if (!window.CollateralOfflineDB) {
        if (reachable) {
          setStatus('Online — field data syncs to the server.', 'offline-online');
        } else {
          setStatus('Offline — captures are saved on this device until you sync.', 'offline-offline');
        }
        return;
      }
      CollateralOfflineDB.queueStats().then(function (stats) {
        var active = (stats.pending || 0) + (stats.failed || 0);
        showSignIn(reachable && !lastAuthOk);
        var othersNote = stats.others
          ? ' ' + stats.others + ' capture(s) from another officer wait for them to sign in on this phone.'
          : '';
        function say(text, kind) { setStatus(text + othersNote, kind); }
        if (reachable && !lastAuthOk) {
          setStatus(
            'Signed out — sign in again to upload ' + active + ' capture(s). They are safe on this phone.' + othersNote,
            'offline-warn'
          );
          updatePendingBadge();
          return;
        }
        if (!reachable) {
          say(
            active
              ? ('Offline — ' + active + ' capture(s) saved on this device.')
              : 'Offline — captures are saved on this device until you sync.',
            'offline-offline'
          );
        } else if (stats.abandoned) {
          say(
            'Online — ' + stats.abandoned + ' item(s) were not accepted and need your action (see the list below).',
            'offline-warn'
          );
        } else if (active) {
          say(
            'Online — ' + active + ' item(s) waiting to sync (auto-retry on).',
            'offline-online'
          );
        } else {
          say('Online — field data syncs to the server.', 'offline-online');
        }
        updatePendingBadge();
      });
    };
    if (!navigator.onLine) {
      apply(false);
      return;
    }
    serverReachable().then(apply);
  }

  function getCsrf() {
    // Prefer the cookie: Django rotates the token at sign-in, and pages served from
    // the offline cache still carry the token from when they were downloaded.
    var m = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/);
    if (m) return decodeURIComponent(m[1]);
    return csrfToken || '';
  }

  function formToObject(form) {
    var fd = new FormData(form);
    var obj = {};
    fd.forEach(function (value, key) {
      if (value instanceof File) return;
      obj[key] = value;
    });
    return obj;
  }

  function fileToBase64(file) {
    return new Promise(function (resolve, reject) {
      var reader = new FileReader();
      reader.onload = function () {
        var result = reader.result || '';
        var base64 = String(result).split(',')[1] || '';
        resolve({
          name: file.name || 'photo.jpg',
          type: file.type || 'image/jpeg',
          size: file.size,
          data_base64: base64,
        });
      };
      reader.onerror = reject;
      reader.readAsDataURL(file);
    });
  }

  function detectVisitContext() {
    var wrap = document.querySelector('.field-visit-wrap');
    if (!wrap) return null;
    return {
      loan_request_id: Number(cfg.loanRequestId || 0) || null,
      visit_kind: cfg.visitKind || '',
      subject_id: Number(cfg.subjectId || 0) || null,
      subject_type: cfg.subjectType || '',
    };
  }

  function probeTimeoutSignal(ms) {
    if (typeof AbortSignal !== 'undefined' && typeof AbortSignal.timeout === 'function') {
      try { return AbortSignal.timeout(ms); } catch (e) { /* fall through */ }
    }
    if (typeof AbortController === 'undefined') return undefined;
    var controller = new AbortController();
    setTimeout(function () {
      try { controller.abort(); } catch (e) { /* ignore */ }
    }, ms);
    return controller.signal;
  }

  /**
   * navigator.onLine is true on cellular even when the PC LAN IP is dead.
   * Probe the dedicated ping endpoint (SW does not cache it).
   */
  function serverReachable(force) {
    if (!force && lastReachableAt && (Date.now() - lastReachableAt) < REACHABLE_TTL_MS) {
      return Promise.resolve(lastReachable);
    }
    return fetch(pingUrl, {
      method: 'GET',
      credentials: 'same-origin',
      cache: 'no-store',
      signal: probeTimeoutSignal(2000),
    }).then(function (res) {
      lastReachable = !!(res && res.ok);
      lastReachableAt = Date.now();
      if (!lastReachable) return false;
      if (isLoginResponse(res)) {
        lastAuthOk = false;
        return true;
      }
      return res.json().then(function (data) {
        lastAuthOk = !!(data && data.ok);
        if (data && data.username && window.CollateralOfflineDB) {
          CollateralOfflineDB.setOwner(data.username);
          rememberUser(data.username);
        }
        return true;
      }, function () {
        lastAuthOk = false;
        return true;
      });
    }).catch(function () {
      lastReachable = false;
      lastReachableAt = Date.now();
      return false;
    });
  }

  function newClientUid() {
    return 'off-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
  }

  function shouldQueueLocally() {
    if (!navigator.onLine) return Promise.resolve(true);
    return serverReachable().then(function (ok) { return !ok; });
  }

  /** After offline save_next, open the next cached field-visit step. */
  function nextFieldVisitStepUrl() {
    var path = (window.location.pathname || '').replace(/\/+$/, '') || '/';
    var match = path.match(/^(.*\/field-visit)(?:\/(\d+))?$/);
    if (!match) return null;
    var base = match[1];
    var cur = match[2] ? parseInt(match[2], 10) : 1;
    if (!cur || cur < 1) cur = 1;
    return base + '/' + (cur + 1) + '/';
  }

  function afterOfflineQueue(form, fields) {
    var action = (fields && fields.action) || '';
    var next = action === 'save_next' ? nextFieldVisitStepUrl() : null;
    updatePendingBadge();
    setStatus('Saved offline. Will auto-sync when connection returns.', 'offline-offline');
    if (next) {
      alert('Saved on this device. Opening next step…\nIt will upload when you reconnect or tap Sync now.');
      window.location.href = next;
      return;
    }
    alert('Saved on this device (offline). It will upload when you reconnect or tap Sync now.');
  }

  /**
   * After a photo is kept on the phone: clear the form so the same photo is not
   * saved twice, and so the next photo gets its own location reading.
   */
  function resetPhotoForm(form) {
    try { form.reset(); } catch (e) { /* ignore */ }
    ['gps_lat', 'gps_lon', 'gps_accuracy_m', 'client_exif_gps_lat', 'client_exif_gps_lon',
      'client_exif_taken_at', 'client_file_modified', 'client_captured_at', 'gps_attestation_note'].forEach(function (n) {
      var input = form.querySelector('[name="' + n + '"]');
      if (input && input.type !== 'checkbox') input.value = '';
    });
    var file = form.querySelector('input[type="file"]');
    if (file && file.dataset) delete file.dataset.capturedAt;
    var panel = $('photo-gps-attestation');
    if (panel) panel.hidden = true;
    var status = $('photo-gps-status');
    if (status) {
      status.classList.remove('field-gps-ok', 'field-gps-warn', 'field-gps-none');
      status.textContent = 'Photo kept on this phone. Take the next one — each photo gets a fresh location.';
    }
  }

  function queueForm(form, kind) {
    var ctx = detectVisitContext();
    if (!ctx || !ctx.loan_request_id) {
      alert('Cannot queue offline: missing loan context. Open field visit while online first.');
      return Promise.reject(new Error('no context'));
    }
    var payload = formToObject(form);
    payload.offline_capture = '1';
    if (!payload.client_captured_at) payload.client_captured_at = new Date().toISOString();
    var item = {
      kind: kind,
      loan_request_id: ctx.loan_request_id,
      visit_kind: ctx.visit_kind,
      subject_id: ctx.subject_id,
      subject_type: ctx.subject_type,
      fields: payload,
      client_uid: newClientUid(),
      client_url: window.location.pathname,
      owner: CollateralOfflineDB.getOwner() || rememberedUser() || cfg.username || null,
    };

    var fileInput = form.querySelector('input[type="file"][name="image"]');
    var file = fileInput && fileInput.files && fileInput.files[0];
    if (fileInput && fileInput.dataset && fileInput.dataset.capturedAt) {
      item.fields.client_captured_at = fileInput.dataset.capturedAt;
    }
    var chain = Promise.resolve();
    if (file) {
      chain = fileToBase64(file).then(function (blobMeta) {
        item.image = blobMeta;
      });
    }
    return chain.then(function () {
      return CollateralOfflineDB.enqueue(item);
    }).then(function () {
      if (kind === 'photo') resetPhotoForm(form);
      afterOfflineQueue(form, payload);
    });
  }

  // Location prefix of the forms whose GPS the server checks.
  var GATE_PREFIX = { photo: '', building_site: 'site', asset_site: 'site' };

  function fieldVal(form, name) {
    var el = form.querySelector('[name="' + name + '"]');
    if (!el) return '';
    if (el.type === 'checkbox') return el.checked ? '1' : '';
    return String(el.value || '').trim();
  }

  /**
   * The server's GPS rule (collateral/governance.py), applied on the phone so
   * the officer can fix it while still on site. Offline, nothing else checks
   * until sync, and a rejected photo cannot be retaken from the office.
   * Returns '' when the capture may be saved, else what to fix.
   */
  function gpsRuleMessage(form, kind, c) {
    var threshold = window.COLLATERAL_GPS_WEAK_M || 100;
    var missing = c.lat == null || c.lon == null || isNaN(c.lat) || isNaN(c.lon);
    var weak = missing || c.accuracy == null || isNaN(c.accuracy) || c.accuracy > threshold;
    var site = kind !== 'photo';
    if (site) {
      if (missing) return '';  // no site location given: the rest of the form still saves
      var source = fieldVal(form, 'site_gps_source');
      if (source && source !== 'device') return '';  // typed or pinned on the map
    } else if (missing && window.COLLATERAL_GPS_OPTIONAL === true) {
      return '';
    }
    if (!weak) return '';
    var p = site ? 'site_' : '';
    if (fieldVal(form, p + 'gps_weak_ack') && fieldVal(form, p + 'gps_attestation_note').length >= 10) return '';
    var panel = $(site ? 'site-gps-attestation' : 'photo-gps-attestation');
    if (panel) {
      panel.hidden = false;
      try { panel.scrollIntoView({ block: 'center' }); } catch (e) { /* old browser */ }
    }
    var what = missing ? 'No GPS location yet' : ('GPS is weak (±' + Math.round(c.accuracy) + ' m)');
    return what + '. Wait for a better reading, or tick the attestation box and write how you ' +
      'checked the location (at least 10 characters). Without it the server rejects this capture.';
  }

  /** Wait for the location reading, then check it. Resolves with '' or a message. */
  function gpsGate(form, kind) {
    if (!(kind in GATE_PREFIX) || !window.CollateralFieldGps || !CollateralFieldGps.waitForFix) {
      return Promise.resolve('');
    }
    var prefix = GATE_PREFIX[kind];
    var btn = form.querySelector('button[type="submit"]');
    var label = btn ? btn.textContent : '';
    if (btn && (CollateralFieldGps.isCapturing(prefix) || (!prefix && CollateralFieldGps.read('').lat == null))) {
      btn.disabled = true;
      btn.textContent = 'Getting location…';
    }
    return CollateralFieldGps.waitForFix(prefix).then(function (coords) {
      if (btn) {
        btn.disabled = false;
        btn.textContent = label;
      }
      return gpsRuleMessage(form, kind, coords);
    });
  }

  function bindOfflineForms() {
    if (!window.CollateralOfflineDB) return;
    var forms = [
      { id: 'field-step1-form', kind: 'building_site' },
      { id: 'asset-step1-form', kind: 'asset_site' },
      { id: 'field-photo-form', kind: 'photo' },
      { id: 'boq-form', kind: 'boq' },
    ];
    forms.forEach(function (spec) {
      var form = $(spec.id);
      if (!form || form._offlineBound) return;
      form._offlineBound = true;
      form.addEventListener('submit', function (ev) {
        if (form._offlineNativePass) return;
        ev.preventDefault();
        ev.stopImmediatePropagation();
        if (form._offlineBusy) return;
        form._offlineBusy = true;
        shouldQueueLocally().then(function (useOffline) {
          return gpsGate(form, spec.kind).then(function (problem) {
            if (problem) {
              setStatus(problem, 'offline-warn');
              alert(problem);
              return;
            }
            if (!useOffline) {
              form._offlineNativePass = true;
              // Native submit bypasses this listener and hits Django.
              HTMLFormElement.prototype.submit.call(form);
              return;
            }
            return queueForm(form, spec.kind);
          });
        }).catch(function (err) {
          // Only fall back to queue on reachability/network failures — never re-queue after enqueue.
          if (err && err.message === 'no context') return;
          setStatus('Could not save offline: ' + ((err && err.message) || 'unknown'), 'offline-warn');
        }).then(function () {
          form._offlineBusy = false;
        });
      }, true);
    });
  }

  function SyncError(message, permanent, status) {
    var err = new Error(message);
    err.permanent = !!permanent;
    err.status = status || 0;
    return err;
  }

  function syncOne(item) {
    var body = {
      id: item.id,
      client_uid: item.client_uid || ('id-' + item.id),
      kind: item.kind,
      loan_request_id: item.loan_request_id,
      visit_kind: item.visit_kind,
      subject_id: item.subject_id,
      subject_type: item.subject_type,
      fields: item.fields || {},
      image: item.image || null,
    };
    var controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
    var timer = null;
    if (controller) {
      timer = setTimeout(function () {
        try { controller.abort(); } catch (e) { /* ignore */ }
      }, SYNC_TIMEOUT_MS);
    }
    return fetch(syncUrl, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {
        'Content-Type': 'application/json',
        'X-CSRFToken': getCsrf(),
      },
      body: JSON.stringify(body),
      signal: controller ? controller.signal : undefined,
    }).then(function (res) {
      lastReachable = true;
      lastReachableAt = Date.now();
      if (isLoginResponse(res)) {
        lastAuthOk = false;
        var authErr = SyncError('Sign in again to upload', false, res.status);
        authErr.auth = true;
        throw authErr;
      }
      return res.json().then(function (data) {
        if (!res.ok || !data.ok) {
          var permanent = !!(data && data.permanent) || res.status === 400 || res.status === 403;
          throw SyncError(
            (data && data.error) || ('Sync failed (' + res.status + ')'),
            permanent,
            res.status
          );
        }
        return data;
      }, function () {
        throw SyncError('Sync failed (' + res.status + ') — invalid response', res.status === 400 || res.status === 403, res.status);
      });
    }).catch(function (err) {
      if (err && err.name === 'AbortError') {
        throw SyncError('Sync timed out after ' + Math.round(SYNC_TIMEOUT_MS / 1000) + 's', false, 0);
      }
      if (err && (err.auth || err.permanent != null)) throw err;
      if (err && err.message) throw SyncError(err.message, false, 0);
      throw SyncError('Network error during sync', false, 0);
    }).finally(function () {
      if (timer) clearTimeout(timer);
    });
  }

  function mapPool(items, limit, worker) {
    var idx = 0;
    var active = 0;
    var results = [];
    return new Promise(function (resolve) {
      function next() {
        if (idx >= items.length && active === 0) {
          resolve(results);
          return;
        }
        while (active < limit && idx < items.length) {
          (function (i) {
            active += 1;
            Promise.resolve(worker(items[i], i)).then(function (r) {
              results[i] = r;
            }).catch(function (err) {
              results[i] = { error: err };
            }).then(function () {
              active -= 1;
              next();
            });
          })(idx);
          idx += 1;
        }
      }
      next();
    });
  }

  function runSync(opts) {
    opts = opts || {};
    if (!navigator.onLine) {
      if (!opts.silent) alert('You are offline. Connect to the network, then sync.');
      return Promise.resolve();
    }
    if (!window.CollateralOfflineDB) return Promise.resolve();
    if (syncInFlight) {
      // Don't drop manual Sync now while auto-retry is running.
      if (opts.force || !syncAgainOpts) syncAgainOpts = opts;
      return Promise.resolve();
    }

    // Claimed before the reachability check: the "online" event, the app coming
    // back to the front and the retry timer can all fire at once, and two runs
    // would upload the same captures twice.
    syncInFlight = true;
    return serverReachable(!!opts.force).then(function (reachable) {
      if (!reachable || !lastAuthOk) syncInFlight = false;
      if (!reachable) {
        if (!opts.silent) {
          alert('Server unreachable (PC Wi‑Fi/hotspot). Reconnect, then sync.');
          refreshOnlineUi();
        }
        return;
      }
      if (!lastAuthOk) {
        refreshOnlineUi();
        if (!opts.silent) alert('You are signed out. Tap Sign in, then Sync now. Your captures are safe on this phone.');
        return;
      }
      return runSyncBody(opts);
    }, function () {
      syncInFlight = false;
    });
  }

  var authBlocked = false;

  function processRow(row, doneCount, total) {
    if (authBlocked) return Promise.resolve({ ok: 0, fail: 0, abandoned: 0, auth: 1 });
    setStatus('Syncing ' + doneCount + '/' + total + '…', 'offline-syncing');
    return syncOne(row).then(function () {
      return CollateralOfflineDB.markDone(row.id).then(function () {
        return { ok: 1, fail: 0, abandoned: 0 };
      });
    }).catch(function (err) {
      if (err && err.auth) {
        // Session ended: leave the capture queued untouched until the officer signs in.
        authBlocked = true;
        return { ok: 0, fail: 0, abandoned: 0, auth: 1 };
      }
      return CollateralOfflineDB.markFailed(row.id, err.message || err, {
        permanent: !!(err && err.permanent),
      }).then(function (outcome) {
        if (outcome && outcome.abandoned) return { ok: 0, fail: 0, abandoned: 1 };
        return { ok: 0, fail: 1, abandoned: 0 };
      });
    });
  }

  /**
   * @param {Object} opts
   * @param {boolean} [opts.force] - Sync now: ignore backoff, reset abandoned if requested
   * @param {boolean} [opts.silent] - background auto-retry: no alerts/reload spam
   * @param {boolean} [opts.includeAbandoned] - requeue abandoned first
   */
  function runSyncBody(opts) {
    opts = opts || {};
    syncInFlight = true;
    authBlocked = false;

    setStatus('Syncing pending field captures…', 'offline-syncing');
    var syncBtn = $('offline-sync-btn');
    if (syncBtn) syncBtn.disabled = true;

    var prepare = Promise.resolve();
    if (opts.force) {
      prepare = CollateralOfflineDB.listPending().then(function (rows) {
        var chain = Promise.resolve();
        rows.forEach(function (row) {
          chain = chain.then(function () {
            return CollateralOfflineDB.resetForManualRetry(row.id);
          });
        });
        return chain;
      });
      if (opts.includeAbandoned) {
        prepare = prepare.then(function () {
          return CollateralOfflineDB.resetAbandonedAll();
        });
      }
    }

    return prepare.then(function () {
      return opts.force
        ? CollateralOfflineDB.listPending()
        : CollateralOfflineDB.listReadyToSync();
    }).then(function (rows) {
      if (!rows.length) {
        if (!opts.silent) {
          CollateralOfflineDB.queueStats().then(function (stats) {
            if (stats.abandoned) {
              setStatus(
                'No items ready — ' + stats.abandoned + ' abandoned. Use Retry abandoned.',
                'offline-warn'
              );
            } else if ((stats.pending + stats.failed) > 0) {
              setStatus('Waiting for retry backoff…', 'offline-online');
            }
          });
        }
        return { ok: 0, fail: 0, abandoned: 0, empty: true };
      }

      // Site/BOQ first (sequential), then photos in parallel for speed.
      var ordered = rows.filter(function (r) {
        return r.kind === 'building_site' || r.kind === 'asset_site' || r.kind === 'boq';
      });
      var photos = rows.filter(function (r) { return r.kind === 'photo'; });
      var other = rows.filter(function (r) {
        return r.kind !== 'building_site' && r.kind !== 'asset_site' && r.kind !== 'boq' && r.kind !== 'photo';
      });
      var total = rows.length;
      var doneCount = 0;
      var summary = { ok: 0, fail: 0, abandoned: 0, auth: 0, empty: false };

      function accumulate(part) {
        summary.auth += part.auth || 0;
        summary.ok += part.ok || 0;
        summary.fail += part.fail || 0;
        summary.abandoned += part.abandoned || 0;
        doneCount += 1;
      }

      var chain = Promise.resolve();
      ordered.concat(other).forEach(function (row) {
        chain = chain.then(function () {
          return processRow(row, doneCount + 1, total).then(accumulate);
        });
      });

      return chain.then(function () {
        return mapPool(photos, SYNC_CONCURRENCY, function (row) {
          return processRow(row, doneCount + 1, total).then(function (part) {
            accumulate(part);
            return part;
          });
        });
      }).then(function () {
        return summary;
      });
    }).then(function (summary) {
      updatePendingBadge();
      if (!summary || summary.empty) return;
      if (summary.auth) {
        // refreshOnlineUi (finally) shows the Sign in link and the waiting count.
        if (!opts.silent) alert('You are signed out. Tap Sign in, then Sync now. Your captures are safe on this phone.');
        return;
      }

      if (summary.fail === 0 && summary.abandoned === 0) {
        setStatus('Synced ' + summary.ok + ' item(s). Online.', 'offline-online');
        if (!opts.silent && summary.ok > 0) {
          alert('Synced ' + summary.ok + ' offline item(s). Reloading…');
          window.location.reload();
        }
      } else {
        var msg = 'Synced ' + summary.ok +
          ', retrying later ' + summary.fail +
          ', need review ' + summary.abandoned + '.';
        setStatus(msg, summary.abandoned ? 'offline-warn' : 'offline-offline');
        if (!opts.silent) {
          alert(
            msg +
            ' Transient failures auto-retry quickly. Items that need review usually need a fix or Retry abandoned.'
          );
        }
      }
    }).catch(function (err) {
      setStatus('Sync error: ' + ((err && err.message) || 'unknown'), 'offline-warn');
    }).finally(function () {
      syncInFlight = false;
      var again = syncAgainOpts;
      syncAgainOpts = null;
      if (again) {
        runSync(again);
        return;
      }
      refreshOnlineUi();
    });
  }

  function startAutoRetry() {
    if (autoRetryTimer) return;
    autoRetryTimer = setInterval(function () {
      if (!navigator.onLine || syncInFlight) return;
      if (!window.CollateralOfflineDB) return;
      CollateralOfflineDB.listReadyToSync().then(function (rows) {
        if (rows && rows.length) {
          runSync({ silent: true, force: false });
        } else {
          updatePendingBadge();
        }
      });
    }, AUTO_RETRY_INTERVAL_MS);
  }

  function stopAutoRetry() {
    if (autoRetryTimer) {
      clearInterval(autoRetryTimer);
      autoRetryTimer = null;
    }
  }

  function showSwHealth(ok, detail) {
    var el = $('offline-sw-health');
    if (!el) return;
    el.hidden = false;
    if (ok) {
      el.innerHTML = '<span style="color:#155724;font-weight:600;">Service worker active</span> — offline pack can work off-network.';
    } else {
      el.innerHTML =
        '<span style="color:#b71c1c;font-weight:600;">Service worker not active on this device.</span> ' +
        (detail || '') +
        ' On phones this usually means the local CA is not installed. ' +
        '<a href="/collateral/offline/setup/">Phone offline setup</a>';
    }
  }

  function ensureServiceWorkerHealth() {
    if (!('serviceWorker' in navigator)) {
      showSwHealth(false, 'This browser does not support service workers.');
      return Promise.resolve(false);
    }
    return navigator.serviceWorker.getRegistration('/collateral/').then(function (reg) {
      if (reg && (reg.active || navigator.serviceWorker.controller)) {
        showSwHealth(true);
        return true;
      }
      return navigator.serviceWorker.register(swUrl, { scope: '/collateral/' })
        .then(function (r) {
          return navigator.serviceWorker.ready.then(function () {
            var ok = !!(navigator.serviceWorker.controller || (r && r.active));
            showSwHealth(ok, ok ? '' : 'Registered — reload this page once, then recheck.');
            return ok;
          });
        })
        .catch(function (err) {
          var msg = (err && err.message) || 'registration failed';
          showSwHealth(false, msg + '.');
          return false;
        });
    }).catch(function () {
      showSwHealth(false, 'Could not read service worker registration.');
      return false;
    });
  }

  function precacheUrls(urls) {
    if (!urls || !urls.length) return Promise.resolve({ ok: 0, failed: [], total: 0 });
    return caches.keys().then(function (keys) {
      // The version lives in collateral_sw.js only; use the cache it created.
      var name = keys.filter(function (k) { return k.indexOf('collateral-field-') === 0; }).sort().pop();
      return caches.open(name || 'collateral-field-pending');
    }).then(function (cache) {
      var ok = 0;
      var failed = [];
      var chain = Promise.resolve();
      urls.forEach(function (u) {
        chain = chain.then(function () {
          return fetch(u, { credentials: 'same-origin', cache: 'reload' }).then(function (res) {
            if (res && res.ok) {
              ok += 1;
              return cache.put(u, res.clone());
            }
            failed.push(u);
          }).catch(function () {
            failed.push(u);
          });
        });
      });
      return chain.then(function () {
        if (navigator.serviceWorker && navigator.serviceWorker.controller) {
          navigator.serviceWorker.controller.postMessage({ type: 'PRECACHE_URLS', urls: urls });
        }
        return { ok: ok, failed: failed, total: urls.length };
      });
    });
  }

  function prefetchBundle() {
    var loanId = cfg.loanRequestId;
    if (!loanId || !navigator.onLine || !window.CollateralOfflineDB) {
      return Promise.resolve({ ok: false, reason: 'offline-or-missing' });
    }
    var url = bundleUrlTpl.replace('{id}', String(loanId));
    return fetch(url, { credentials: 'same-origin' })
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!(data && data.ok && data.bundle)) {
          return { ok: false, reason: 'bundle' };
        }
        var urls = data.bundle.precache_urls || [];
        return precacheUrls(urls).then(function (cacheResult) {
          var fieldFailed = (cacheResult.failed || []).filter(function (u) {
            return String(u).indexOf('/field-visit') !== -1;
          });
          var ready = cacheResult.ok > 0 && fieldFailed.length === 0 &&
            cacheResult.ok >= Math.ceil(cacheResult.total * 0.85);
          data.bundle.offline_ready = ready;
          data.bundle.cached_pages = cacheResult.ok;
          data.bundle.cached_total = cacheResult.total;
          data.bundle.cache_failed = (cacheResult.failed || []).slice(0, 12);
          return CollateralOfflineDB.saveBundle(data.bundle).then(function () {
            setStatus('Saving the map around the site(s)…', 'offline-syncing');
            return saveSiteMaps(data.bundle);
          }).then(function (map) {
            return {
              map: map,
              ok: ready,
              partial: !ready && cacheResult.ok > 0,
              cached_pages: cacheResult.ok,
              total: cacheResult.total,
              failed: cacheResult.failed || [],
              bundle: data.bundle,
            };
          });
        });
      })
      .catch(function () { return { ok: false, reason: 'network' }; });
  }

  /** Ask the service worker to keep the map around each site of the loan. */
  function saveSiteMaps(bundle) {
    var points = [];
    (bundle.buildings || []).concat(bundle.land ? [bundle.land] : [], bundle.other_items || []).forEach(function (s) {
      var lat = parseFloat(s.site_gps_lat);
      var lon = parseFloat(s.site_gps_lon);
      if (!isNaN(lat) && !isNaN(lon)) points.push({ lat: lat, lon: lon });
    });
    var sw = navigator.serviceWorker && navigator.serviceWorker.controller;
    if (!points.length || !sw || typeof MessageChannel === 'undefined') {
      return Promise.resolve({ sites: points.length, saved: 0, failed: 0, skipped: true });
    }
    return new Promise(function (resolve) {
      var channel = new MessageChannel();
      var timer = setTimeout(function () {
        resolve({ sites: points.length, saved: 0, failed: 0, timedOut: true });
      }, 180000);
      channel.port1.onmessage = function (ev) {
        clearTimeout(timer);
        var r = ev.data || {};
        resolve({ sites: points.length, saved: r.saved || 0, failed: r.failed || 0 });
      };
      sw.postMessage({ type: 'CACHE_AREA', points: points }, [channel.port2]);
    });
  }

  function mapLine(m) {
    if (!m) return '';
    if (!m.sites) return 'Map: no site location yet — mark it on step 1, then download again to keep the map.';
    if (m.skipped) return 'Map: not saved (service worker not active).';
    if (m.timedOut) return 'Map: still saving in the background — keep the app open on Wi‑Fi for a minute.';
    if (!m.saved) return 'Map: could not be saved (no internet for map tiles?). The rest of the pack works.';
    return 'Map saved around ' + m.sites + ' site(s) (' + m.saved + ' tiles' + (m.failed ? ', ' + m.failed + ' missing' : '') + ').';
  }

  function formatMb(bytes) {
    return (bytes / (1024 * 1024)).toFixed(bytes < 10 * 1024 * 1024 ? 1 : 0) + ' MB';
  }

  /** Ask the browser not to clear offline captures when the phone is low on space. */
  function protectStorage() {
    var el = $('offline-storage');
    if (!navigator.storage || !navigator.storage.estimate) return Promise.resolve();
    var persisted = navigator.storage.persisted ? navigator.storage.persisted() : Promise.resolve(false);
    return persisted.then(function (already) {
      if (already || !navigator.storage.persist) return already;
      return navigator.storage.persist().catch(function () { return false; });
    }).then(function (kept) {
      return navigator.storage.estimate().then(function (est) {
        if (!el) return;
        var used = est.usage || 0;
        var quota = est.quota || 0;
        var low = quota && (quota - used) < 200 * 1024 * 1024;
        el.hidden = false;
        el.innerHTML = 'Phone storage for offline work: ' + formatMb(used) +
          (quota ? ' used of ' + formatMb(quota) : ' used') + '. ' +
          (kept
            ? '<span style="color:#155724;font-weight:600;">Protected</span> — the browser will not clear unsent captures.'
            : '<span style="color:#b71c1c;font-weight:600;">Not protected</span> — if the phone runs low on space the browser may clear unsent captures. Install the app to the Home Screen and sync often.') +
          (low ? ' <strong>Space is low: sync and free up space.</strong>' : '');
      });
    }).catch(function () { /* storage API unavailable */ });
  }

  function registerServiceWorker() {
    return ensureServiceWorkerHealth().then(function (ok) {
      if (!ok) return false;
      return navigator.serviceWorker.getRegistration('/collateral/').then(function (reg) {
        if (reg && reg.waiting) {
          reg.waiting.postMessage({ type: 'SKIP_WAITING' });
        }
        return true;
      });
    });
  }

  function bindUi() {
    var syncBtn = $('offline-sync-btn');
    if (syncBtn) {
      syncBtn.addEventListener('click', function () {
        runSync({ force: true, silent: false });
      });
    }
    var retryAbandonedBtn = $('offline-retry-abandoned-btn');
    if (retryAbandonedBtn) {
      retryAbandonedBtn.addEventListener('click', function () {
        runSync({ force: true, silent: false, includeAbandoned: true });
      });
    }
    var prepBtn = $('offline-prep-btn');
    if (prepBtn) {
      prepBtn.addEventListener('click', function () {
        if (!navigator.onLine) {
          alert('Connect to the branch PC Wi‑Fi first to download this loan pack.');
          return;
        }
        prepBtn.disabled = true;
        prepBtn.textContent = 'Downloading…';
        ensureServiceWorkerHealth().then(function (swOk) {
          return prefetchBundle().then(function (result) {
            prepBtn.disabled = false;
            prepBtn.textContent = 'Download for offline';
            refreshOnlineUi();
            if (result && result.ok && !swOk) {
              alert(
                'Pages were cached, but the service worker is NOT active on this phone.\n\n' +
                'Without it, Airplane Mode / leaving Wi‑Fi will show “site can’t be reached.”\n\n' +
                'Fix: open Phone offline setup, install the DECSI Field CA, reopen HTTPS with a lock icon, reload, then Download again.\n\n' +
                'Cached ' + (result.cached_pages || 0) + '/' + (result.total || 0) + ' files.'
              );
              return;
            }
            if (result && result.ok) {
              alert(
                'Loan pack ready on this phone.\n\n' +
                'Cached ' + (result.cached_pages || 0) + ' of ' + (result.total || 0) + ' pages.\n' +
                mapLine(result.map) + '\n\n' +
                'Next:\n' +
                '1. Install app (Add to Home Screen) if not already.\n' +
                '2. Test: Airplane Mode → open Home Screen app → open this loan.\n' +
                '3. On site: open only that installed app (do not type an IP).\n' +
                '4. Sync now when back on PC Wi‑Fi.'
              );
            } else if (result && result.partial) {
              alert(
                'Partial download: ' + (result.cached_pages || 0) + '/' + (result.total || 0) +
                '.\nStay on PC Wi‑Fi and tap Download for offline again until all field steps succeed.'
              );
            } else {
              alert('Could not download loan pack. Stay on PC Wi‑Fi, open the field visit, then try again.');
            }
          });
        });
      });
    }
  }

  // session_idle.js asks this before sending an idle user to the sign-in page.
  // Offline, that page cannot load and the visit form would be lost, so stay.
  window.HubIdleGuard = function () {
    return shouldQueueLocally().then(function (offline) {
      if (offline) {
        setStatus('Your sign-in timed out while offline. Keep working — sign in again when you reconnect to upload.', 'offline-warn');
      }
      return offline;
    });
  };

  document.addEventListener('DOMContentLoaded', function () {
    if (!document.getElementById('offline-status-banner')) return;
    if (window.CollateralOfflineDB) {
      // Until the server ping answers, assume the last officer who signed in here.
      CollateralOfflineDB.setOwner(rememberedUser() || cfg.username || null);
      CollateralOfflineDB.pruneSynced().catch(function () { /* ignore */ });
    }
    protectStorage();
    registerServiceWorker();
    bindUi();
    bindOfflineForms();
    refreshOnlineUi();
    // Do not auto-download the whole pack on every page load — that fights Sync now.
    // Pack download is explicit via "Download for offline".
    startAutoRetry();
    window.addEventListener('online', function () {
      refreshOnlineUi();
      startAutoRetry();
      runSync({ force: true, silent: true });
    });
    window.addEventListener('offline', function () {
      refreshOnlineUi();
    });
    document.addEventListener('visibilitychange', function () {
      if (!document.hidden && navigator.onLine) {
        runSync({ silent: true, force: false });
      }
    });
  });
})();
