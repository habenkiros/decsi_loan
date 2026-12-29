/**
 * Collateral field visit: GPS capture, webcam (laptop), and mobile camera uploads.
 */
(function () {
  'use strict';

  function byId(id) {
    return document.getElementById(id);
  }

  function isMobile() {
    return preferNativeCamera();
  }

  function preferNativeCamera() {
    var ua = navigator.userAgent || '';
    if (/Android|iPhone|iPad|iPod|Mobile|Tablet|Silk|Kindle/i.test(ua)) return true;
    // iPadOS 13+ can report as desktop Safari
    if (navigator.platform === 'MacIntel' && (navigator.maxTouchPoints || 0) > 1) return true;
    if ((navigator.maxTouchPoints || 0) > 1) return true;
    try {
      if (window.matchMedia && window.matchMedia('(pointer: coarse)').matches) return true;
    } catch (e) { /* ignore */ }
    return false;
  }

  function openFilePicker(input, mode) {
    if (!input) return;
    input.setAttribute('accept', 'image/*');
    if (mode === 'camera') {
      input.setAttribute('capture', 'environment');
    } else {
      input.removeAttribute('capture');
    }
    // Reset value so selecting the same file again still fires change
    try { input.value = ''; } catch (e) { /* ignore */ }
    input.click();
  }

  function geoBlockedReason() {
    if (!window.isSecureContext) {
      return (
        'Location and camera need a secure page — use “Open the secure page” at the top, ' +
        'or http://localhost:8000 on the office laptop.'
      );
    }
    if (!navigator.geolocation) {
      return 'GPS is not supported in this browser.';
    }
    return null;
  }

  function geoErrorText(err) {
    if (!err) return 'Location unavailable';
    if (err.code === 1) {
      return 'Location permission denied — allow location for this site/app, then Try again';
    }
    if (err.code === 2) {
      return isMobile()
        ? 'Location unavailable — turn on GPS / high-accuracy location'
        : 'PC has no GPS — enable browser location (Wi‑Fi estimate) or capture GPS on the phone at the site';
    }
    if (err.code === 3) {
      return 'Location timed out — try again near a window, outdoors, or with Wi‑Fi on';
    }
    return 'GPS error: ' + (err.message || 'unknown');
  }

  function setHidden(prefix, lat, lon, accuracy) {
    var latEl = byId(prefix ? prefix + '_gps_lat' : 'gps_lat');
    var lonEl = byId(prefix ? prefix + '_gps_lon' : 'gps_lon');
    var accEl = byId(prefix ? prefix + '_gps_accuracy_m' : 'gps_accuracy_m');
    if (latEl) latEl.value = lat != null ? String(lat) : '';
    if (lonEl) lonEl.value = lon != null ? String(lon) : '';
    if (accEl) accEl.value = accuracy != null ? String(accuracy) : '';
  }

  function setGpsSource(prefix, source) {
    var el = byId(prefix ? prefix + '_gps_source' : 'gps_source');
    if (el) el.value = source || 'manual';
  }

  /** Parse "lat, lon" / "lat lon" / Google Maps-style pairs. */
  function parseLatLonPair(raw) {
    var s = (raw || '').trim().replace(/;/g, ',');
    if (!s) return null;
    var m = s.match(/(-?\d+(?:\.\d+)?)\s*[, ]\s*(-?\d+(?:\.\d+)?)/);
    if (!m) return null;
    var lat = parseFloat(m[1]);
    var lon = parseFloat(m[2]);
    if (isNaN(lat) || isNaN(lon)) return null;
    if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
    return { lat: lat, lon: lon };
  }

  function readHidden(prefix) {
    var latEl = byId(prefix ? prefix + '_gps_lat' : 'gps_lat');
    var lonEl = byId(prefix ? prefix + '_gps_lon' : 'gps_lon');
    var accEl = byId(prefix ? prefix + '_gps_accuracy_m' : 'gps_accuracy_m');
    return {
      lat: latEl && latEl.value ? parseFloat(latEl.value) : null,
      lon: lonEl && lonEl.value ? parseFloat(lonEl.value) : null,
      accuracy: accEl && accEl.value ? parseFloat(accEl.value) : null,
    };
  }

  function updateGpsStatus(el, lat, lon, accuracy, label) {
    if (!el) return;
    el.classList.remove('field-gps-ok', 'field-gps-warn', 'field-gps-none');
    if (lat == null || lon == null || isNaN(lat) || isNaN(lon)) {
      el.classList.add('field-gps-none');
      if (label) {
        el.textContent = label;
      } else if (window.COLLATERAL_GPS_OPTIONAL) {
        el.textContent = el.id === 'photo-gps-status'
          ? 'Inspection location is stored if GPS is available (optional).'
          : 'No yard pin — skip unless useful.';
      } else {
        el.textContent = 'GPS not captured yet.';
      }
      if (el.id === 'site-gps-status') toggleAttestation('site', null, accuracy);
      if (el.id === 'photo-gps-status') toggleAttestation('photo', null, accuracy);
      return;
    }
    var text = (label || 'Location') + ': ' + Number(lat).toFixed(6) + ', ' + Number(lon).toFixed(6);
    if (accuracy != null && !isNaN(accuracy)) {
      text += ' (±' + Math.round(accuracy) + ' m)';
    }
    el.textContent = text;
    var threshold = window.COLLATERAL_GPS_WEAK_M || 100;
    if (accuracy == null || isNaN(accuracy) || accuracy > threshold) {
      el.classList.add('field-gps-warn');
    } else {
      el.classList.add('field-gps-ok');
    }
    if (el.id === 'site-gps-status') toggleAttestation('site', lat, accuracy);
    if (el.id === 'photo-gps-status') toggleAttestation('photo', lat, accuracy);
  }

  function toggleAttestation(kind, lat, accuracy) {
    var threshold = window.COLLATERAL_GPS_WEAK_M || 100;
    var optional = window.COLLATERAL_GPS_OPTIONAL === true;
    var panel = byId(kind === 'site' ? 'site-gps-attestation' : 'photo-gps-attestation');
    if (!panel) return;
    // Vehicles: do not demand attestation just because GPS was skipped.
    if (optional && (lat == null || isNaN(lat))) {
      panel.hidden = true;
      return;
    }
    var weak = lat == null || accuracy == null || isNaN(accuracy) || accuracy > threshold;
    panel.hidden = !weak;
  }

  function applyGpsReading(prefix, statusEl, lat, lon, accuracy, label) {
    setHidden(prefix, lat, lon, accuracy);
    updateGpsStatus(statusEl, lat, lon, accuracy, label);
    if (prefix === 'site' && window.COLLATERAL_SITE_MAP_ID && window.CollateralMap) {
      window.CollateralMap.updateLiveSite(
        window.COLLATERAL_SITE_MAP_ID,
        lat,
        lon,
        accuracy,
        label || 'Registered site'
      );
    }
  }

  /*
   * Location capture.
   *
   * Phones report a rough fix first and improve over 10-30 seconds. We keep
   * watching, show the live accuracy, and combine the best readings (weighted
   * by 1/accuracy²). It finishes by itself once three readings are within the
   * target, or when the officer taps "Use this location", or at the time limit
   * (then it keeps the best it has). Readings stamped more than 10 s before the
   * tap are used only when no fresh one arrives (cached fix, or a phone clock ahead of GPS time).
   */
  var GPS_TARGET_M = { mobile: 20, desktop: 150 };
  var GPS_GOOD_READINGS = 3;
  var GPS_MAX_WAIT_MS = { mobile: 60000, desktop: 15000 };
  var activeCaptures = {};

  function combineFixes(fixes) {
    if (!fixes.length) return null;
    var best = fixes.reduce(function (a, f) { return f.acc < a.acc ? f : a; }, fixes[0]);
    var limit = Math.max(best.acc * 1.5, best.acc + 5);
    var pool = fixes.filter(function (f) { return f.acc <= limit; });
    var sw = 0, slat = 0, slon = 0;
    pool.forEach(function (f) {
      var w = 1 / Math.max(f.acc * f.acc, 1);
      sw += w;
      slat += f.lat * w;
      slon += f.lon * w;
    });
    // Report the best single reading's accuracy: averaging nearby readings
    // steadies the point, but they are not independent, so we do not claim better.
    return { lat: slat / sw, lon: slon / sw, acc: best.acc, readings: pool.length };
  }

  function showGpsMeter(statusEl, acc, target) {
    if (!statusEl || !statusEl.parentNode) return;
    var meter = statusEl._gpsMeter;
    if (!meter) {
      meter = document.createElement('div');
      meter.className = 'field-gps-meter';
      meter.setAttribute('aria-hidden', 'true');
      meter.appendChild(document.createElement('span'));
      statusEl.parentNode.insertBefore(meter, statusEl.nextSibling);
      statusEl._gpsMeter = meter;
    }
    meter.hidden = acc == null;
    if (acc == null) return;
    // Full bar at the target, empty at 10x the target (log scale).
    var ratio = Math.log(Math.max(acc, target) / target) / Math.log(10);
    var pct = Math.round(100 * (1 - Math.min(Math.max(ratio, 0), 1)));
    meter.firstChild.style.width = Math.max(pct, 5) + '%';
    meter.classList.toggle('is-good', acc <= target);
  }

  function hideGpsMeter(statusEl) {
    if (statusEl && statusEl._gpsMeter) statusEl._gpsMeter.hidden = true;
  }

  function captureGpsPromise(prefix, statusEl, btn) {
    var key = prefix || 'photo';
    if (activeCaptures[key]) return activeCaptures[key].promise;

    var blocked = geoBlockedReason();
    if (blocked) {
      updateGpsStatus(statusEl, null, null, null, blocked);
      return Promise.reject(new Error(blocked));
    }
    var mobile = isMobile();
    var target = mobile ? GPS_TARGET_M.mobile : GPS_TARGET_M.desktop;
    var startedAt = Date.now();
    var fixes = [];
    // Readings stamped well before the tap. Usually a cached fix, but a phone
    // whose clock runs ahead of GPS time stamps every reading that way, so they
    // are used when nothing fresher comes in.
    var staleFixes = [];
    var settled = false;
    var watchId = null;
    var timer = null;
    var handle = {};

    if (btn) {
      btn.disabled = true;
      btn.textContent = 'Getting location…';
    }
    if (statusEl) {
      statusEl.classList.remove('field-gps-ok', 'field-gps-none');
      statusEl.classList.add('field-gps-warn');
      statusEl.textContent = 'Getting location… stand still, in the open if you can.';
    }

    handle.promise = new Promise(function (resolve, reject) {
      function finish(err) {
        if (settled) return;
        settled = true;
        delete activeCaptures[key];
        if (watchId != null) navigator.geolocation.clearWatch(watchId);
        if (timer) clearTimeout(timer);
        if (btn) {
          btn.disabled = false;
          btn.textContent = (fixes.length || staleFixes.length) ? 'Refresh location' : 'Try again';
          btn.classList.remove('field-btn-primary');
        }
        var fix = combineFixes(fixes.length ? fixes : staleFixes);
        if (fix) {
          setGpsSource(prefix, 'device');
          rememberDeviceFix(prefix, fix.lat, fix.lon);
          applyGpsReading(prefix, statusEl, fix.lat, fix.lon, fix.acc,
            'Device GPS (' + fix.readings + ' reading' + (fix.readings === 1 ? '' : 's') + ')');
          hideGpsMeter(statusEl);
          resolve({ coords: { latitude: fix.lat, longitude: fix.lon, accuracy: fix.acc } });
          return;
        }
        hideGpsMeter(statusEl);
        var existing = readHidden(prefix);
        var msg = geoErrorText(err) + ' — type or paste latitude / longitude below instead.';
        if (existing.lat != null && existing.lon != null) {
          updateGpsStatus(statusEl, existing.lat, existing.lon, existing.accuracy, 'Kept typed coords (device GPS failed)');
        } else {
          updateGpsStatus(statusEl, null, null, null, msg);
        }
        reject(err || new Error(msg));
      }
      handle.useNow = function () { finish(null); };

      function onPosition(pos) {
        if (settled) return;
        var c = pos.coords;
        if (c.accuracy == null || isNaN(c.accuracy)) return;
        var reading = { lat: c.latitude, lon: c.longitude, acc: c.accuracy };
        if (pos.timestamp && pos.timestamp < startedAt - 10000) staleFixes.push(reading);
        else fixes.push(reading);
        var pool = fixes.length ? fixes : staleFixes;
        var fix = combineFixes(pool);
        // Only fresh readings finish the capture by themselves.
        var good = fixes.filter(function (f) { return f.acc <= target; }).length;
        if (statusEl) {
          statusEl.classList.remove('field-gps-ok', 'field-gps-warn', 'field-gps-none');
          statusEl.classList.add(fix.acc <= target ? 'field-gps-ok' : 'field-gps-warn');
          statusEl.textContent = 'Improving… ±' + Math.round(fix.acc) + ' m from ' +
            pool.length + ' reading' + (pool.length === 1 ? '' : 's') +
            (fix.acc <= target ? ' — good' : ' (aiming for ±' + target + ' m)');
        }
        showGpsMeter(statusEl, fix.acc, target);
        if (prefix === 'site' && window.COLLATERAL_SITE_MAP_ID && window.CollateralMap) {
          window.CollateralMap.updateLiveSite(window.COLLATERAL_SITE_MAP_ID, fix.lat, fix.lon, fix.acc, 'Capturing…');
        }
        if (btn) {
          btn.disabled = false;
          btn.classList.add('field-btn-primary');
          btn.textContent = 'Use this location (±' + Math.round(fix.acc) + ' m)';
        }
        if (good >= GPS_GOOD_READINGS) finish(null);
      }

      if (navigator.geolocation.watchPosition) {
        watchId = navigator.geolocation.watchPosition(
          onPosition,
          function (err) {
            // Permission denied ends it; a slow or lost signal keeps trying until the time limit.
            if (err && err.code === 1) finish(err);
            else if (!fixes.length && !staleFixes.length) handle.lastError = err;
          },
          { enableHighAccuracy: true, timeout: mobile ? 30000 : 12000, maximumAge: 0 }
        );
      } else {
        navigator.geolocation.getCurrentPosition(
          function (pos) { onPosition(pos); finish(null); },
          function (err) { finish(err); },
          { enableHighAccuracy: true, timeout: mobile ? 30000 : 12000, maximumAge: 0 }
        );
      }
      timer = setTimeout(function () {
        finish((fixes.length || staleFixes.length) ? null : (handle.lastError || { code: 3, message: 'Location timed out' }));
      }, mobile ? GPS_MAX_WAIT_MS.mobile : GPS_MAX_WAIT_MS.desktop);
    });
    activeCaptures[key] = handle;
    return handle.promise;
  }

  /** First tap starts the capture; a tap while it runs means "use this location". */
  function captureGps(prefix, statusEl, btn) {
    var running = activeCaptures[prefix || 'photo'];
    if (running && btn) {
      running.useNow();
      return;
    }
    captureGpsPromise(prefix, statusEl, btn).catch(function () {});
  }

  /*
   * Device fix memory for the site pin. When the officer then drags or taps the
   * map, collateral_map.js sends source "adjusted" with this original fix, and
   * the server records how far the pin moved.
   */
  function deviceFixInputs(prefix) {
    if (prefix !== 'site') return null;
    var latEl = byId('site_gps_lat');
    if (!latEl || !latEl.form) return null;
    var form = latEl.form;
    function ensure(name) {
      var el = form.querySelector('input[name="' + name + '"]');
      if (!el) {
        el = document.createElement('input');
        el.type = 'hidden';
        el.name = name;
        el.id = name;
        form.appendChild(el);
      }
      return el;
    }
    return { lat: ensure('site_gps_device_lat'), lon: ensure('site_gps_device_lon') };
  }

  function rememberDeviceFix(prefix, lat, lon) {
    var els = deviceFixInputs(prefix);
    if (!els) return;
    els.lat.value = lat != null ? Number(lat).toFixed(8) : '';
    els.lon.value = lon != null ? Number(lon).toFixed(8) : '';
  }

  function compressImage(file, maxWidth, quality, callback) {
    if (!file) {
      callback(file);
      return;
    }
    // Some phone cameras omit type or use HEIC — still try decode; fall back to original.
    var type = (file.type || '').toLowerCase();
    if (type && type.indexOf('image/') !== 0 && type !== 'application/octet-stream') {
      callback(file);
      return;
    }
    var reader = new FileReader();
    reader.onload = function (e) {
      var img = new Image();
      img.onload = function () {
        try {
          var w = img.width || 0;
          var h = img.height || 0;
          if (!w || !h) {
            callback(file);
            return;
          }
          if (w > maxWidth) {
            h = Math.round(h * (maxWidth / w));
            w = maxWidth;
          }
          var canvas = document.createElement('canvas');
          canvas.width = w;
          canvas.height = h;
          canvas.getContext('2d').drawImage(img, 0, 0, w, h);
          canvas.toBlob(
            function (blob) {
              if (!blob) {
                callback(file);
                return;
              }
              var name = (file.name || 'photo.jpg').replace(/\.(heic|heif|png|webp)$/i, '.jpg');
              if (!/\.jpe?g$/i.test(name)) name += '.jpg';
              callback(new File([blob], name, { type: 'image/jpeg' }));
            },
            'image/jpeg',
            quality || 0.82
          );
        } catch (err) {
          callback(file);
        }
      };
      img.onerror = function () { callback(file); };
      img.src = e.target.result;
    };
    reader.onerror = function () { callback(file); };
    reader.readAsDataURL(file);
  }

  /**
   * Remember when the photo was taken (the file's time from the camera), before
   * resizing drops it. Sent as client_captured_at, so offline photos keep their
   * real time instead of the upload time.
   */
  function stampCaptureTime(input, file) {
    var when = (file && file.lastModified) ? new Date(file.lastModified) : new Date();
    if (isNaN(when.getTime()) || when.getTime() > Date.now() + 60000) when = new Date();
    var iso = when.toISOString();
    if (input.dataset) input.dataset.capturedAt = iso;
    var form = input.form;
    if (!form) return;
    var hidden = form.querySelector('input[name="client_captured_at"]');
    if (!hidden) {
      hidden = document.createElement('input');
      hidden.type = 'hidden';
      hidden.name = 'client_captured_at';
      form.appendChild(hidden);
    }
    hidden.value = iso;
  }

  /*
   * Photo EXIF GPS. Resizing below re-encodes the JPEG and drops EXIF, so the
   * server could never compare the camera's location with the browser fix.
   * Read the GPS tags from the original file first and send them alongside.
   * Only plain JPEG/EXIF is parsed; anything else just reports no location.
   */
  function parseExif(buf) {
    var v = new DataView(buf);
    if (v.byteLength < 4 || v.getUint16(0) !== 0xFFD8) return null;
    var off = 2;
    while (off + 4 <= v.byteLength) {
      if (v.getUint8(off) !== 0xFF) return null;
      var marker = v.getUint8(off + 1);
      var size = v.getUint16(off + 2);
      if (marker === 0xE1 && off + 10 <= v.byteLength && v.getUint32(off + 4) === 0x45786966) {
        return exifFromTiff(v, off + 10, Math.min(off + 2 + size, v.byteLength));
      }
      if (marker === 0xDA) return null; // image data starts; no EXIF before it
      off += 2 + size;
    }
    return null;
  }

  /** {gps: {lat, lon}|null, taken: 'YYYY-MM-DDTHH:MM:SS'|null} from a TIFF/EXIF block. */
  function exifFromTiff(v, tiff, end) {
    if (tiff + 8 > end) return null;
    var le = v.getUint16(tiff) === 0x4949;
    function u16(o) { return v.getUint16(o, le); }
    function u32(o) { return v.getUint32(o, le); }
    function entries(ifd) {
      var out = {};
      if (ifd < tiff || ifd + 2 > end) return out;
      var n = u16(ifd);
      for (var i = 0; i < n; i++) {
        var e = ifd + 2 + i * 12;
        if (e + 12 > end) break;
        out[u16(e)] = { type: u16(e + 2), count: u32(e + 4), at: e + 8 };
      }
      return out;
    }
    function ascii(e) {
      if (!e || e.type !== 2 || e.count < 19) return null;
      var o = e.count > 4 ? tiff + u32(e.at) : e.at;
      if (o + 19 > end) return null;
      var str = '';
      for (var i = 0; i < 19; i++) str += String.fromCharCode(v.getUint8(o + i));
      var m = /^(\d{4}):(\d{2}):(\d{2}) (\d{2}):(\d{2}):(\d{2})$/.exec(str);
      if (!m || m[1] === '0000') return null;
      return m[1] + '-' + m[2] + '-' + m[3] + 'T' + m[4] + ':' + m[5] + ':' + m[6];
    }
    var ifd0 = entries(tiff + u32(tiff + 4));
    var taken = null;
    if (ifd0[0x8769]) taken = ascii(entries(tiff + u32(ifd0[0x8769].at))[0x9003]);
    if (!taken) taken = ascii(ifd0[0x0132]);
    var gps = null;
    try { gps = gpsFromTiff(v, tiff, end); } catch (e) { gps = null; }
    return { gps: gps, taken: taken };
  }

  function gpsFromTiff(v, tiff, end) {
    if (tiff + 8 > end) return null;
    var le = v.getUint16(tiff) === 0x4949;
    function u16(o) { return v.getUint16(o, le); }
    function u32(o) { return v.getUint32(o, le); }
    function entries(ifd) {
      var out = {};
      if (ifd < tiff || ifd + 2 > end) return out;
      var n = u16(ifd);
      for (var i = 0; i < n; i++) {
        var e = ifd + 2 + i * 12;
        if (e + 12 > end) break;
        out[u16(e)] = { type: u16(e + 2), count: u32(e + 4), at: e + 8 };
      }
      return out;
    }
    var ifd0 = entries(tiff + u32(tiff + 4));
    if (!ifd0[0x8825]) return null;
    var gps = entries(tiff + u32(ifd0[0x8825].at));
    function ref(tag) {
      var e = gps[tag];
      return e ? String.fromCharCode(v.getUint8(e.at)) : '';
    }
    function degrees(tag) {
      var e = gps[tag];
      if (!e || e.type !== 5 || e.count < 3) return null;
      var o = tiff + u32(e.at);
      if (o + 24 > end) return null;
      var parts = [];
      for (var i = 0; i < 3; i++) {
        var den = u32(o + i * 8 + 4);
        parts.push(den ? u32(o + i * 8) / den : 0);
      }
      return parts[0] + parts[1] / 60 + parts[2] / 3600;
    }
    var lat = degrees(2);
    var lon = degrees(4);
    if (lat == null || lon == null || (lat === 0 && lon === 0)) return null;
    if (ref(1) === 'S') lat = -lat;
    if (ref(3) === 'W') lon = -lon;
    if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
    return { lat: lat, lon: lon };
  }

  function readPhotoExif(file) {
    return new Promise(function (resolve) {
      if (!file || !file.slice || typeof FileReader === 'undefined') return resolve(null);
      var reader = new FileReader();
      reader.onload = function () {
        try { resolve(parseExif(reader.result)); } catch (e) { resolve(null); }
      };
      reader.onerror = function () { resolve(null); };
      // EXIF sits at the start of the file; 256 KB covers phone camera headers.
      reader.readAsArrayBuffer(file.slice(0, 262144));
    });
  }

  function setFormHidden(form, name, value) {
    if (!form) return;
    var el = form.querySelector('input[name="' + name + '"]');
    if (!el) {
      el = document.createElement('input');
      el.type = 'hidden';
      el.name = name;
      form.appendChild(el);
    }
    el.value = value;
  }

  /*
   * Camera date and file time. client_captured_at is clamped to "now" when the
   * file is old (offline uploads), so it cannot show a photo picked from the
   * gallery. The camera's own EXIF date and the raw file time are sent as well;
   * the server flags photos taken well before the visit.
   */
  function stampExifGps(input, file) {
    var form = input.form;
    setFormHidden(form, 'client_exif_gps_lat', '');
    setFormHidden(form, 'client_exif_gps_lon', '');
    setFormHidden(form, 'client_exif_taken_at', '');
    var mod = (file && file.lastModified) ? new Date(file.lastModified) : null;
    setFormHidden(form, 'client_file_modified', mod && !isNaN(mod.getTime()) ? mod.toISOString() : '');
    return readPhotoExif(file).then(function (exif) {
      if (!exif) return null;
      if (exif.taken) setFormHidden(form, 'client_exif_taken_at', exif.taken);
      var gps = exif.gps;
      if (!gps) return null;
      setFormHidden(form, 'client_exif_gps_lat', gps.lat.toFixed(8));
      setFormHidden(form, 'client_exif_gps_lon', gps.lon.toFixed(8));
      return gps;
    });
  }

  function setFileOnInput(input, file, callback) {
    stampCaptureTime(input, file);
    stampExifGps(input, file);
    compressImage(file, 1600, 0.82, function (compressed) {
      try {
        var dt = new DataTransfer();
        dt.items.add(compressed);
        input.files = dt.files;
      } catch (e) {
        /* keep original selection */
      }
      if (callback) callback(compressed);
    });
  }

  function bindSubmitWithGps(form, prefix, statusEl, opts) {
    if (!form) return;
    opts = opts || {};
    form.addEventListener('submit', function (ev) {
      if (form._collateralAllowSubmit) {
        form._collateralAllowSubmit = false;
        return;
      }
      var coords = readHidden(prefix);
      if (coords.lat != null && coords.lon != null) return;

      if (opts.optional) return;

      var blocked = geoBlockedReason();
      if (blocked) {
        if (opts.optional) return;
        ev.preventDefault();
        updateGpsStatus(statusEl, null, null, null, blocked);
        return;
      }

      ev.preventDefault();
      var submitBtn = form.querySelector('button[type="submit"]');
      if (submitBtn) {
        submitBtn.disabled = true;
        submitBtn.textContent = opts.waitLabel || 'Getting location…';
      }

      captureGpsPromise(prefix, statusEl, null)
        .catch(function () { /* still submit — attestation can cover weak GPS */ })
        .finally(function () {
          if (submitBtn) {
            submitBtn.disabled = false;
            submitBtn.textContent = opts.submitLabel || 'Save';
          }
          form._collateralAllowSubmit = true;
          if (typeof form.requestSubmit === 'function') {
            form.requestSubmit();
          } else {
            form.submit();
          }
        });
    });
  }

  /** Same page on the HTTPS port (8443 overlay / 443 production). */
  function secureUrlForThisPage(port) {
    var p = String(port || '8443');
    var host = location.hostname.indexOf(':') !== -1 ? '[' + location.hostname + ']' : location.hostname;
    return 'https://' + host + (p === '443' ? '' : ':' + p) +
      location.pathname + location.search + location.hash;
  }

  function initSecureContextBanner() {
    var banner = byId('field-secure-context-banner');
    if (!banner) return;
    if (window.isSecureContext) return;
    banner.hidden = false;
    var link = byId('field-secure-open');
    if (link) {
      if (location.protocol === 'http:') {
        link.href = secureUrlForThisPage(banner.getAttribute('data-https-port'));
      } else {
        link.hidden = true;
      }
    }
  }

  function initLiveSitePreview() {
    var liveMap = document.querySelector('.collateral-map-canvas[data-live-site="1"]');
    if (!liveMap || !window.CollateralMap) return;
    if (liveMap.getAttribute('data-auto-live-gps') === '0') return;
    var status = byId('site-gps-status');
    var saved = readHidden('site');
    if (saved.lat != null && saved.lon != null) {
      applyGpsReading('site', status, saved.lat, saved.lon, saved.accuracy, 'Saved site');
    }
  }

  function applyManualCoords(prefix, statusEl, lat, lon, label) {
    setGpsSource(prefix, 'manual');
    rememberDeviceFix(prefix, null, null);
    applyGpsReading(prefix, statusEl, lat, lon, null, label || 'Typed coordinates');
  }

  function initManualGpsFields() {
    var status = byId('site-gps-status');
    var latEl = byId('site_gps_lat');
    var lonEl = byId('site_gps_lon');
    var pasteEl = byId('gps-paste');
    if (!latEl || !lonEl) return;

    function syncFromInputs() {
      var lat = latEl.value ? parseFloat(latEl.value) : null;
      var lon = lonEl.value ? parseFloat(lonEl.value) : null;
      if (lat != null && lon != null && !isNaN(lat) && !isNaN(lon)) {
        applyManualCoords('site', status, lat, lon, 'Typed coordinates');
      } else if (status && (!latEl.value || !lonEl.value)) {
        updateGpsStatus(status, null, null, null, 'Type latitude and longitude, or paste a pair.');
      }
    }

    latEl.addEventListener('change', syncFromInputs);
    lonEl.addEventListener('change', syncFromInputs);
    latEl.addEventListener('blur', syncFromInputs);
    lonEl.addEventListener('blur', syncFromInputs);

    if (pasteEl) {
      function applyPaste() {
        var pair = parseLatLonPair(pasteEl.value);
        if (!pair) {
          if (pasteEl.value.trim()) {
            updateGpsStatus(status, null, null, null, 'Could not parse paste — use e.g. 13.4969, 39.4769');
          }
          return;
        }
        latEl.value = String(pair.lat);
        lonEl.value = String(pair.lon);
        applyManualCoords('site', status, pair.lat, pair.lon, 'Pasted coordinates');
      }
      pasteEl.addEventListener('change', applyPaste);
      pasteEl.addEventListener('blur', applyPaste);
      pasteEl.addEventListener('keydown', function (ev) {
        if (ev.key === 'Enter') {
          ev.preventDefault();
          applyPaste();
        }
      });
    }
  }

  function initSiteGps() {
    var btn = byId('btn-mark-site-gps');
    var status = byId('site-gps-status');
    var form = byId('field-step1-form') || byId('asset-step1-form') ||
      byId('register-building-form') || byId('register-land-form');
    initManualGpsFields();
    var saved = readHidden('site');
    var savedSource = byId('site_gps_source');
    if (saved.lat != null && saved.lon != null && savedSource && savedSource.value === 'device') {
      rememberDeviceFix('site', saved.lat, saved.lon);
    }
    if (status && saved.lat != null && saved.lon != null) {
      applyGpsReading('site', status, saved.lat, saved.lon, saved.accuracy, 'Saved site');
    } else {
      initLiveSitePreview();
    }
    if (btn) {
      btn.addEventListener('click', function () {
        var blocked = geoBlockedReason();
        if (blocked) {
          updateGpsStatus(
            status,
            null,
            null,
            null,
            blocked + ' Use typed latitude / longitude instead (no HTTPS needed).'
          );
          return;
        }
        captureGps('site', status, btn);
      });
    }
    if (form && (form.id === 'field-step1-form' || form.id === 'asset-step1-form')) {
      bindSubmitWithGps(form, 'site', status, {
        optional: true,
        waitLabel: 'Getting location…',
        submitLabel: 'Save',
      });
    }
  }

  function initPhotoCapture() {
    var form = byId('field-photo-form');
    var input = byId('field-photo-input');
    var status = byId('photo-gps-status');
    var btn = byId('btn-capture-photo-gps');
    var takeBtn = byId('btn-take-photo');
    var galleryBtn = byId('btn-pick-gallery');
    if (!form || !input) return;

    var native = preferNativeCamera();
    input.setAttribute('accept', 'image/*');
    if (native) {
      input.setAttribute('capture', 'environment');
    } else {
      input.removeAttribute('capture');
    }

    function refreshPhotoGps() {
      captureGps('', status, btn);
    }
    if (btn) {
      btn.addEventListener('click', refreshPhotoGps);
    }

    if (takeBtn) {
      takeBtn.addEventListener('click', function () {
        openFilePicker(input, 'camera');
      });
    }
    if (galleryBtn) {
      galleryBtn.addEventListener('click', function () {
        openFilePicker(input, 'gallery');
      });
    }

    input.addEventListener('change', function () {
      var file = input.files && input.files[0];
      if (!file) return;
      var coords = readHidden('');
      if (coords.lat == null) {
        // Not captureGps(): a tap-in-progress there means "use now", which
        // picking a photo must not trigger.
        captureGpsPromise('', status, btn).catch(function () {});
      }
      setFileOnInput(input, file);
    });

    bindSubmitWithGps(form, '', status, {
      optional: true,
      waitLabel: 'Getting location…',
      submitLabel: 'Save photo',
    });

    initWebcam(input, status, { desktopOnly: true });
  }

  function stopStream(stream) {
    if (!stream) return;
    stream.getTracks().forEach(function (t) { t.stop(); });
  }

  function initWebcam(input, gpsStatus, opts) {
    opts = opts || {};
    var openBtn = byId('btn-webcam-open');
    var snapBtn = byId('btn-webcam-snap');
    var closeBtn = byId('btn-webcam-close');
    var panel = byId('field-webcam-panel');
    var video = byId('field-webcam-video');
    if (!openBtn || !input) return;

    var stream = null;
    var native = preferNativeCamera();

    // Phones/tablets: never use in-browser webcam stream — use rear camera / gallery buttons.
    if (opts.desktopOnly && native) {
      openBtn.hidden = true;
      openBtn.style.display = 'none';
      return;
    }
    openBtn.hidden = false;
    openBtn.style.display = '';
    openBtn.textContent = native ? 'Open phone rear camera' : 'Use laptop webcam';

    function closePanel() {
      stopStream(stream);
      stream = null;
      if (panel) panel.hidden = true;
      if (video) video.srcObject = null;
    }

    openBtn.addEventListener('click', function () {
      if (preferNativeCamera()) {
        openFilePicker(input, 'camera');
        return;
      }
      if (!window.isSecureContext) {
        alert(geoBlockedReason());
        return;
      }
      if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
        alert('Webcam is not supported in this browser. Use “Choose from gallery” instead.');
        return;
      }
      openBtn.disabled = true;
      openBtn.textContent = 'Opening camera…';
      navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'user', width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      }).then(function (s) {
        stream = s;
        if (video) {
          video.srcObject = s;
          video.play();
        }
        if (panel) panel.hidden = false;
        openBtn.disabled = false;
        openBtn.textContent = 'Use laptop webcam';
      }).catch(function (err) {
        return navigator.mediaDevices.getUserMedia({ video: true, audio: false }).then(function (s) {
          stream = s;
          if (video) {
            video.srcObject = s;
            video.play();
          }
          if (panel) panel.hidden = false;
          openBtn.disabled = false;
          openBtn.textContent = 'Use laptop webcam';
        }).catch(function (err2) {
          openBtn.disabled = false;
          openBtn.textContent = 'Use laptop webcam';
          alert('Could not open camera: ' + ((err2 && err2.message) || err.message || err.name) + '. Allow camera access for this site.');
        });
      });
    });

    if (closeBtn) {
      closeBtn.addEventListener('click', closePanel);
    }

    if (snapBtn) {
      snapBtn.addEventListener('click', function () {
        if (!video || !video.videoWidth) return;
        var canvas = document.createElement('canvas');
        canvas.width = video.videoWidth;
        canvas.height = video.videoHeight;
        canvas.getContext('2d').drawImage(video, 0, 0);
        canvas.toBlob(function (blob) {
          if (!blob) return;
          var file = new File([blob], 'webcam-' + Date.now() + '.jpg', { type: 'image/jpeg' });
          setFileOnInput(input, file, function () {
            var coords = readHidden('');
            if (coords.lat == null) {
              captureGps('', gpsStatus, null);
            }
            closePanel();
          });
        }, 'image/jpeg', 0.88);
      });
    }
  }

  function initBuildingImagesPage() {
    var form = byId('upload-form');
    var input = byId('id_image');
    if (!form || !input) return;
    if (isMobile()) {
      input.setAttribute('capture', 'environment');
    }
    input.setAttribute('accept', 'image/*');

    var latHidden = byId('gps_lat');
    if (!latHidden) {
      latHidden = document.createElement('input');
      latHidden.type = 'hidden';
      latHidden.name = 'gps_lat';
      latHidden.id = 'gps_lat';
      form.appendChild(latHidden);
      var lonHidden = document.createElement('input');
      lonHidden.type = 'hidden';
      lonHidden.name = 'gps_lon';
      lonHidden.id = 'gps_lon';
      form.appendChild(lonHidden);
      var accHidden = document.createElement('input');
      accHidden.type = 'hidden';
      accHidden.name = 'gps_accuracy_m';
      accHidden.id = 'gps_accuracy_m';
      form.appendChild(accHidden);
    }

    input.addEventListener('change', function () {
      var file = input.files && input.files[0];
      if (!file) return;
      if (readHidden('').lat == null) {
        captureGps('', null, null);
      }
      setFileOnInput(input, file);
    });

    bindSubmitWithGps(form, '', null, { optional: true, submitLabel: 'Upload' });
    initWebcam(input, null, { desktopOnly: true });
  }

  /**
   * Resolve once this form has its best location: waits for a reading in
   * progress, or (photos) starts one when there is none yet. Never rejects; resolves
   * with readHidden(prefix). Used by the offline queue, which must not save a
   * capture before its location is in.
   */
  function waitForFix(prefix) {
    var key = prefix || 'photo';
    var running = activeCaptures[key];
    var coords = readHidden(prefix);
    var wait;
    if (running) wait = running.promise;
    else if (!prefix && coords.lat == null && !geoBlockedReason() && navigator.geolocation) {
      // Photos only: the site may be typed in, or already saved.
      wait = captureGpsPromise('', byId('photo-gps-status'), byId('btn-capture-photo-gps'));
    } else wait = Promise.resolve();
    return wait.catch(function () { /* weak or no fix: the caller checks */ })
      .then(function () { return readHidden(prefix); });
  }

  function isCapturing(prefix) {
    return !!activeCaptures[prefix || 'photo'];
  }

  window.CollateralFieldGps = {
    parseExif: parseExif,
    parseExifGps: function (buf) { var r = parseExif(buf); return r ? r.gps : null; },
    combineFixes: combineFixes,
    capture: captureGpsPromise,
    waitForFix: waitForFix,
    isCapturing: isCapturing,
    read: readHidden,
    showAttestation: toggleAttestation,
  };

  document.addEventListener('DOMContentLoaded', function () {
    initSecureContextBanner();
    initSiteGps();
    initPhotoCapture();
    initBuildingImagesPage();
  });
})();
