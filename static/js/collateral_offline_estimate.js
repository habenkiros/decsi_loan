/**
 * Offline collateral estimation: live BOQ/land totals, coverage, drafts, geo fallback.
 */
(function (global) {
  'use strict';

  var draftTimer = null;

  function $(id) { return document.getElementById(id); }

  function parsePack() {
    var el = $('collateral-estimation-data');
    if (!el) return null;
    try { return JSON.parse(el.textContent || 'null'); } catch (e) { return null; }
  }

  function num(v) {
    if (v == null || v === '') return 0;
    var n = parseFloat(String(v).replace(/,/g, ''));
    return isNaN(n) ? 0 : n;
  }

  function money(n) {
    if (n == null || isNaN(n)) return '—';
    try {
      return Number(n).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    } catch (e) {
      return (Math.round(n * 100) / 100).toFixed(2);
    }
  }

  function cfg() { return global.COLLATERAL_OFFLINE || {}; }

  function draftKey(kind, subjectId) {
    var c = cfg();
    var sid = subjectId != null ? subjectId : c.subjectId;
    return 'est:' + kind + ':' + (c.loanRequestId || '0') + ':' + (sid || '0');
  }

  function packGeo(pack) {
    return (pack && pack.geo) || null;
  }

  function fillSelect(select, items, idKey, selectedId) {
    if (!select) return;
    var placeholder = null;
    if (select.options.length && !select.options[0].value) {
      placeholder = select.options[0].cloneNode(true);
    }
    select.innerHTML = '';
    if (placeholder) select.appendChild(placeholder);
    (items || []).forEach(function (item) {
      var o = document.createElement('option');
      o.value = item[idKey];
      o.textContent = item.name;
      if (selectedId != null && String(selectedId) !== '' && Number(item[idKey]) === Number(selectedId)) {
        o.selected = true;
      }
      select.appendChild(o);
    });
  }

  function esc(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
      return ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c];
    });
  }

  function fillZones(regionId, zoneSelect, citySelect, currentZoneId) {
    var pack = parsePack();
    var geo = packGeo(pack);
    if (!geo || !zoneSelect) return false;
    var rid = Number(regionId);
    var zones = (geo.zones || []).filter(function (z) { return Number(z.region_id) === rid; });
    fillSelect(zoneSelect, zones, 'id', currentZoneId);
    return true;
  }

  function fillCities(zoneId, citySelect, currentCityId) {
    var pack = parsePack();
    var geo = packGeo(pack);
    if (!geo || !citySelect) return false;
    var zid = Number(zoneId);
    var cities = (geo.cities || []).filter(function (c) { return Number(c.zone_id) === zid; });
    fillSelect(citySelect, cities, 'id', currentCityId);
    return true;
  }

  function bindGeoCascade(regionSel, zoneSel, citySel, selectedCityId, onCity) {
    var pack = parsePack();
    var geo = packGeo(pack);
    if (!geo || !citySel) return;
    if (regionSel) fillSelect(regionSel, geo.regions || [], 'id', null);

    function locateCity(cityId) {
      var city = (geo.cities || []).filter(function (c) { return Number(c.id) === Number(cityId); })[0];
      if (!city) return;
      var zone = (geo.zones || []).filter(function (z) { return Number(z.id) === Number(city.zone_id); })[0];
      if (zone && regionSel) {
        regionSel.value = String(zone.region_id);
        fillZones(zone.region_id, zoneSel, citySel, zone.id);
        if (zoneSel) zoneSel.value = String(zone.id);
      }
      fillCities(city.zone_id, citySel, cityId);
    }

    if (selectedCityId) locateCity(selectedCityId);

    if (regionSel) {
      regionSel.addEventListener('change', function () {
        if (!this.value) {
          if (zoneSel) {
            var zph = zoneSel.options[0] ? zoneSel.options[0].textContent : '——';
            zoneSel.innerHTML = '<option value="">' + esc(zph) + '</option>';
          }
          if (citySel) {
            var cph = citySel.options[0] ? citySel.options[0].textContent : '——';
            citySel.innerHTML = '<option value="">' + esc(cph) + '</option>';
          }
          if (onCity) onCity('');
          return;
        }
        fillZones(this.value, zoneSel, citySel, null);
        if (citySel) {
          var ph = citySel.options[0] ? citySel.options[0].textContent : '——';
          citySel.innerHTML = '<option value="">' + esc(ph) + '</option>';
        }
      });
    }
    if (zoneSel) {
      zoneSel.addEventListener('change', function () {
        fillCities(this.value, citySel, null);
      });
    }
    if (citySel && onCity) {
      citySel.addEventListener('change', function () { onCity(this.value); });
    }
  }

  function catalogForCity(pack, cityId) {
    if (!pack || cityId == null || cityId === '') return [];
    var table = pack.unit_prices_by_city || {};
    return table[String(cityId)] || [];
  }

  function qtyByKey(form) {
    var map = {};
    if (!form) return map;
    form.querySelectorAll('.field-boq-row').forEach(function (row) {
      var key = row.getAttribute('data-key');
      var inp = row.querySelector('input[name^="quantity_"]');
      if (key && inp) map[key] = inp.value;
    });
    return map;
  }

  function rebuildBoqForm(pack, cityId, qtyMap) {
    var form = $('boq-form');
    if (!form) return 0;
    var rows = catalogForCity(pack, cityId);
    var hidden = $('boq-city-hidden');
    if (hidden) hidden.value = cityId || '';
    var existing = qtyMap || qtyByKey(form);
    form.querySelectorAll('.field-boq-row, #boq-empty-msg').forEach(function (el) { el.remove(); });
    var b = currentBuilding(pack);
    if (!rows.length) {
      var p = document.createElement('p');
      p.id = 'boq-empty-msg';
      p.textContent = cityId
        ? 'No catalog items for this woreda. Ask engineering to add unit prices.'
        : 'Pick a woreda to load the catalog.';
      form.appendChild(p);
      if (b) {
        b.city_id = cityId ? Number(cityId) : null;
        b.boq_rows = [];
        b.catalog_count = 0;
      }
      paintBoqTruth(b, {}, pack);
      return 0;
    }
    var fields = {};
    var boqRows = [];
    rows.forEach(function (row, i) {
      var qty = existing[row.key] != null ? existing[row.key] : '';
      fields['quantity_' + i] = qty;
      var wrap = document.createElement('div');
      wrap.className = 'field-boq-row';
      wrap.setAttribute('data-label', row.label || '');
      wrap.setAttribute('data-key', row.key || '');
      var unitTxt = row.unit_price
        ? ('<br><small>Unit: ' + money(num(row.unit_price)) + (row.unit_measure ? ' / ' + esc(row.unit_measure) : '') + '</small>')
        : '';
      wrap.innerHTML =
        '<label for="qty_' + i + '">' + esc(row.label || '') + unitTxt + '</label>' +
        '<input type="text" name="quantity_' + i + '" id="qty_' + i + '" value="' + esc(qty) +
        '" placeholder="0" inputmode="decimal" data-unit-price="' + esc(row.unit_price || '') +
        '" data-index="' + i + '">' +
        '<span class="field-boq-line" id="boq-line-' + i + '">—</span>';
      form.appendChild(wrap);
      boqRows.push({
        index: i,
        key: row.key,
        label: row.label,
        quantity: qty,
        unit_price: row.unit_price,
        unit_measure: row.unit_measure || '',
      });
    });
    if (b) {
      b.city_id = Number(cityId);
      b.boq_rows = boqRows;
      b.catalog_count = boqRows.length;
    }
    recalcBoq(pack);
    return rows.length;
  }

  function bindCityCatalog(pack) {
    var step1City = $('id_city');
    var boqCity = $('boq-city');
    if (!step1City && !boqCity && !$('boq-form')) return;

    function persistCity(cityId) {
      if (global.CollateralOfflineDB && cfg().visitKind === 'building') {
        CollateralOfflineDB.saveDraft(draftKey('city'), { city: cityId || '' });
      }
    }

    function apply(cityId) {
      persistCity(cityId);
      if ($('boq-form')) rebuildBoqForm(pack, cityId);
    }

    if (step1City) {
      step1City.addEventListener('change', function () { apply(this.value); });
    }
    if (boqCity) {
      var startCity = null;
      var b0 = currentBuilding(pack);
      if (b0 && b0.city_id) startCity = b0.city_id;
      bindGeoCascade($('boq-region'), $('boq-zone'), boqCity, startCity, apply);
      var finish = function (cid) {
        if (!cid) return;
        var geo = packGeo(pack) || {};
        var city = (geo.cities || []).filter(function (c) { return Number(c.id) === Number(cid); })[0];
        if (city) {
          var zone = (geo.zones || []).filter(function (z) { return Number(z.id) === Number(city.zone_id); })[0];
          if (zone && $('boq-region')) {
            $('boq-region').value = String(zone.region_id);
            fillZones(zone.region_id, $('boq-zone'), boqCity, zone.id);
            if ($('boq-zone')) $('boq-zone').value = String(zone.id);
          }
          fillCities(city.zone_id, boqCity, cid);
        }
        apply(cid);
      };
      if (global.CollateralOfflineDB) {
        CollateralOfflineDB.getDraft(draftKey('city')).then(function (fields) {
          finish((fields && fields.city) || startCity);
        }).catch(function () { finish(startCity); });
      } else {
        finish(startCity);
      }
    } else if ($('boq-form')) {
      var loadCity = function (cid) {
        if (cid && catalogForCity(pack, cid).length) {
          apply(cid);
          return;
        }
        if (document.querySelector('#boq-form .field-boq-row')) return;
        var b = currentBuilding(pack);
        if (b && b.city_id && catalogForCity(pack, b.city_id).length) apply(b.city_id);
      };
      if (global.CollateralOfflineDB) {
        CollateralOfflineDB.getDraft(draftKey('city')).then(function (fields) {
          loadCity(fields && fields.city);
        }).catch(function () { loadCity(null); });
      } else {
        loadCity(null);
      }
    }
  }

  function marketQuery() {
    var parts = [];
    ['id_make_model', 'id_name'].forEach(function (id) {
      var el = $(id);
      if (el && el.value) parts.push(el.value);
    });
    return parts.join(' ').replace(/\s+/g, ' ').trim().toLowerCase();
  }

  function scoreBand(band, query) {
    var q = (query || '').toLowerCase().replace(/\s+/g, ' ').trim();
    var k = ((band && (band.item_key || band.label)) || '').toLowerCase().replace(/\s+/g, ' ').trim();
    if (!k) return 0;
    if (!q) return 1;
    if (q === k) return 100;
    if (k.indexOf(q) >= 0 || q.indexOf(k) >= 0) return 80;
    var qtoks = q.split(' ');
    var ktoks = k.split(' ');
    var overlap = 0;
    qtoks.forEach(function (t) { if (t && ktoks.indexOf(t) >= 0) overlap += 1; });
    if (overlap) return 40 + (10 * overlap);
    return 0;
  }

  function paintMarketBands(pack) {
    var list = $('market-band-list');
    if (!list) return;
    var cityId = $('market-city') && $('market-city').value;
    var classes = pack.market_asset_classes || ['vehicle', 'machinery', 'other'];
    var query = marketQuery();
    var ranked = (pack.market_bands || []).filter(function (b) {
      if (classes.indexOf(b.asset_class) < 0) return false;
      if (cityId && Number(b.city_id) !== Number(cityId)) return false;
      return true;
    }).map(function (b) {
      return { band: b, score: scoreBand(b, query) };
    }).filter(function (row) {
      return query ? row.score > 0 : true;
    }).sort(function (a, b) {
      if (query) return (b.score - a.score) || (b.band.sample_count - a.band.sample_count);
      return b.band.sample_count - a.band.sample_count;
    }).slice(0, 8);

    list.innerHTML = '';
    if (!ranked.length) {
      var empty = document.createElement('li');
      empty.textContent = query
        ? ('No Seqela Market quotes match this description' + (cityId ? ' in this woreda.' : '.'))
        : 'No Seqela Market vehicle quotes in this area yet.';
      list.appendChild(empty);
      return;
    }
    ranked.forEach(function (row) {
      var b = row.band;
      var li = document.createElement('li');
      var hint = b.is_suggestible ? '' : ' · hint only (n=' + b.sample_count + ')';
      var meta = document.createElement('span');
      meta.innerHTML = '<strong>' + esc(b.label || b.item_key) + '</strong><br><small>' +
        esc(b.city_name || 'Woreda') + ' · median ' + money(num(b.median)) +
        (b.p25 && b.p75 ? (' (IQR ' + money(num(b.p25)) + ' – ' + money(num(b.p75)) + ')') : '') +
        ', n=' + b.sample_count + hint + '</small>';
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'field-market-use';
      btn.textContent = 'Use median';
      btn.addEventListener('click', function () {
        var valEl = $('id_estimated_value');
        if (!valEl || valEl.disabled) return;
        valEl.value = String(Math.round(num(b.median) * 100) / 100);
        valEl.dispatchEvent(new Event('input', { bubbles: true }));
      });
      li.appendChild(meta);
      li.appendChild(btn);
      list.appendChild(li);
    });
  }

  function bindMarketBands(pack) {
    if (!$('market-band-panel')) return;
    bindGeoCascade(
      $('market-region'),
      $('market-zone'),
      $('market-city'),
      pack.default_market_city_id,
      function () { paintMarketBands(pack); }
    );
    ['id_name', 'id_make_model'].forEach(function (id) {
      var el = $(id);
      if (el) el.addEventListener('input', function () { paintMarketBands(pack); });
    });
    paintMarketBands(pack);
  }

  function coverageHtml(grand, pack) {
    var amount = num(pack && pack.amount_requested);
    if (!amount) return 'Loan amount missing — coverage not shown.';
    var pct = (grand / amount) * 100;
    var minRatio = num(pack.min_coverage_ratio) || 1;
    var minPct = minRatio * 100;
    var cls = pct >= minPct ? 'ok' : 'warn';
    return 'Coverage <strong class="field-est-' + cls + '">' + pct.toFixed(1) + '%</strong> of ETB ' +
      money(amount) + ' asked (min ' + minPct.toFixed(0) + '%).';
  }

  function setCoverage(grand, pack) {
    var el = $('offline-coverage-line');
    if (el && pack) el.innerHTML = coverageHtml(grand, pack);
    var amount = num(pack && pack.amount_requested);
    var pct = amount ? (grand / amount) * 100 : null;
    ['offline-summary-grand', 'offline-coverage-grand', 'offline-footer-grand'].forEach(function (id) {
      var grandEl = $(id);
      if (grandEl) grandEl.textContent = money(grand);
    });
    ['offline-summary-coverage', 'offline-coverage-pct'].forEach(function (id) {
      var covEl = $(id);
      if (covEl && pct != null) covEl.textContent = pct.toFixed(1) + '%';
    });
  }

  function liveGrand(pack, override) {
    override = override || {};
    var total = 0;
    (pack.buildings || []).forEach(function (b) {
      if (override.building && Number(override.building.id) === Number(b.id)) {
        total += override.building.total;
      } else if (override.buildings && override.buildings[b.id] != null) {
        total += override.buildings[b.id];
      } else {
        total += num(b.building_total);
      }
    });
    if (pack.land) {
      if (override.land != null) total += override.land;
      else total += num(pack.land.total_value);
    }
    (pack.other_items || []).forEach(function (it) {
      if (override.other && Number(override.other.id) === Number(it.id)) {
        total += override.other.total;
      } else if (override.others && override.others[it.id] != null) {
        total += override.others[it.id];
      } else {
        total += num(it.estimated_value);
      }
    });
    return total;
  }

  function currentBuilding(pack) {
    var id = Number(cfg().subjectId);
    if (!pack || cfg().visitKind !== 'building') return null;
    return (pack.buildings || []).filter(function (b) { return Number(b.id) === id; })[0] || null;
  }

  function boqFromFields(building, fields) {
    var total = 0;
    var entered = 0;
    ((building && building.boq_rows) || []).forEach(function (row) {
      var raw = fields && fields['quantity_' + row.index] != null && fields['quantity_' + row.index] !== ''
        ? fields['quantity_' + row.index]
        : row.quantity;
      var qty = num(raw);
      if (qty > 0) {
        entered += 1;
        total += qty * num(row.unit_price);
      }
    });
    return { total: total, entered: entered };
  }

  function updateCheck(key, ok, detail) {
    var li = document.querySelector('.field-checklist [data-check-key="' + key + '"]');
    if (!li) return;
    var small = li.querySelector('small');
    var mark = li.querySelector('[data-check-mark]');
    if (small && detail != null) small.textContent = detail;
    if (mark && mark.classList.contains('field-check-optional')) return;
    if (mark) {
      mark.textContent = ok ? '✓' : '✗';
      mark.className = ok ? 'field-check-ok' : 'field-check-fail';
      mark.setAttribute('data-check-mark', '');
    }
  }

  function paintBoqTruth(building, fields, pack) {
    var result = boqFromFields(building, fields);
    var totalEl = $('offline-building-total');
    if (totalEl) totalEl.textContent = money(result.total);
    var span = building ? document.querySelector('[data-live-building-total="' + building.id + '"]') : null;
    if (span) span.textContent = money(result.total);
    updateCheck(
      'boq',
      result.entered > 0 && result.total > 0,
      result.entered
        ? (result.entered + ' line(s), total ' + money(result.total))
        : 'Enter quantities on step 2'
    );
    setCoverage(liveGrand(pack, building ? { building: { id: building.id, total: result.total } } : {}), pack);
    return result;
  }

  function saveBoqDraft() {
    if (!global.CollateralOfflineDB) return;
    var form = $('boq-form');
    if (!form) return;
    var fields = {};
    form.querySelectorAll('input[name^="quantity_"]').forEach(function (inp) {
      fields[inp.name] = inp.value;
    });
    CollateralOfflineDB.saveDraft(draftKey('boq'), fields);
  }

  function applyQuantityFields(fields) {
    if (!fields) return;
    Object.keys(fields).forEach(function (name) {
      if (name.indexOf('quantity_') !== 0) return;
      var inp = document.querySelector('#boq-form [name="' + name + '"]');
      if (inp && fields[name] != null && String(fields[name]) !== '') {
        inp.value = fields[name];
      }
    });
  }

  function latestQueueFields(rows, kind, subjectId) {
    var latest = null;
    var sid = Number(subjectId);
    (rows || []).forEach(function (row) {
      if (row.kind !== kind) return;
      if (subjectId != null && Number(row.subject_id) !== sid && kind !== 'asset_site') return;
      if (kind === 'asset_site' && subjectId != null && Number(row.subject_id) !== sid && cfg().visitKind !== 'land') return;
      latest = row;
    });
    return latest && latest.fields ? latest.fields : null;
  }

  function recalcBoq(pack) {
    var form = $('boq-form');
    if (!form) return 0;
    var fields = {};
    form.querySelectorAll('input[name^="quantity_"]').forEach(function (inp) {
      fields[inp.name] = inp.value;
    });
    var b = currentBuilding(pack);
    form.querySelectorAll('input[name^="quantity_"]').forEach(function (inp) {
      var qty = num(inp.value);
      var unit = num(inp.getAttribute('data-unit-price'));
      var idx = inp.getAttribute('data-index');
      var lineEl = idx != null ? $('boq-line-' + idx) : null;
      if (lineEl) lineEl.textContent = qty > 0 && unit ? money(qty * unit) : '—';
    });
    var result = paintBoqTruth(b, fields, pack);
    filterBoqRows();
    return result.total;
  }

  function filterBoqRows() {
    var q = (($('boq-search') && $('boq-search').value) || '').toLowerCase().trim();
    var enteredOnly = $('boq-entered-only') && $('boq-entered-only').checked;
    document.querySelectorAll('#boq-form .field-boq-row').forEach(function (row) {
      var label = (row.getAttribute('data-label') || row.textContent || '').toLowerCase();
      var inp = row.querySelector('input[name^="quantity_"]');
      var qty = inp ? num(inp.value) : 0;
      var matchSearch = !q || label.indexOf(q) !== -1;
      var matchEntered = !enteredOnly || qty > 0;
      row.hidden = !(matchSearch && matchEntered);
    });
  }

  function bindBoq(pack) {
    var form = $('boq-form');
    if (!form) return;
    form.addEventListener('input', function () {
      recalcBoq(pack);
      if (draftTimer) clearTimeout(draftTimer);
      draftTimer = setTimeout(saveBoqDraft, 250);
    });
    var search = $('boq-search');
    if (search) search.addEventListener('input', filterBoqRows);
    var entered = $('boq-entered-only');
    if (entered) entered.addEventListener('change', filterBoqRows);

    var restore = Promise.resolve();
    if (global.CollateralOfflineDB) {
      restore = CollateralOfflineDB.getDraft(draftKey('boq')).then(function (fields) {
        applyQuantityFields(fields);
        return CollateralOfflineDB.listPending();
      }).then(function (rows) {
        var queued = latestQueueFields(rows, 'boq', cfg().subjectId);
        if (queued) applyQuantityFields(queued);
      }).catch(function () { /* drafts optional */ });
    }
    restore.then(function () { recalcBoq(pack); });
  }

  function resolveLandTotal(pack, fields) {
    var land = (pack && pack.land) || {};
    var size = fields && fields.land_size_sqm != null && fields.land_size_sqm !== ''
      ? fields.land_size_sqm : land.land_size_sqm;
    var price = fields && fields.unit_price_per_sqm != null && fields.unit_price_per_sqm !== ''
      ? fields.unit_price_per_sqm : land.unit_price_per_sqm;
    return num(size) * num(price);
  }

  function bindLand(pack) {
    var sizeEl = $('id_land_size_sqm');
    var priceEl = $('id_unit_price_per_sqm');
    var totalEl = $('offline-land-total');
    if (!sizeEl && !totalEl) return;

    function fieldsFromForm() {
      if (!sizeEl && !priceEl) return null;
      return {
        land_size_sqm: sizeEl ? sizeEl.value : '',
        unit_price_per_sqm: priceEl ? priceEl.value : '',
      };
    }

    function paint(fields) {
      var used = fields || fieldsFromForm();
      var total = resolveLandTotal(pack, used);
      if (totalEl) totalEl.textContent = total ? money(total) : (pack.land && pack.land.total_value ? money(num(pack.land.total_value)) : '—');
      if (total) setCoverage(liveGrand(pack, { land: total }), pack);
      else setCoverage(liveGrand(pack, {}), pack);
      if (global.CollateralOfflineDB && sizeEl) {
        CollateralOfflineDB.saveDraft(draftKey('land'), used || fieldsFromForm());
      }
    }

    if (sizeEl) sizeEl.addEventListener('input', function () { paint(fieldsFromForm()); });
    if (priceEl) priceEl.addEventListener('input', function () { paint(fieldsFromForm()); });

    if (global.CollateralOfflineDB) {
      var landId = (pack.land && pack.land.id) || cfg().subjectId;
      CollateralOfflineDB.getDraft(draftKey('land', landId)).then(function (fields) {
        if (fields) {
          if (sizeEl && fields.land_size_sqm) sizeEl.value = fields.land_size_sqm;
          if (priceEl && fields.unit_price_per_sqm) priceEl.value = fields.unit_price_per_sqm;
        }
        return CollateralOfflineDB.listPending();
      }).then(function (rows) {
        var queued = latestQueueFields(rows, 'asset_site', landId);
        if (queued) {
          if (sizeEl && queued.land_size_sqm) sizeEl.value = queued.land_size_sqm;
          if (priceEl && queued.unit_price_per_sqm) priceEl.value = queued.unit_price_per_sqm;
          paint(queued);
        } else {
          paint(fieldsFromForm());
        }
      }).catch(function () { paint(fieldsFromForm()); });
    } else {
      paint(fieldsFromForm());
    }
  }

  function bindOther(pack) {
    var valEl = $('id_estimated_value');
    var totalEl = $('offline-other-total');
    if (!valEl && !totalEl) return;

    function paint() {
      var value = valEl ? num(valEl.value) : num(totalEl && totalEl.textContent);
      if (totalEl && valEl) totalEl.textContent = value ? money(value) : (totalEl.textContent || '—');
      var itemId = Number(cfg().subjectId);
      setCoverage(liveGrand(pack, { other: { id: itemId, total: value } }), pack);
      if (global.CollateralOfflineDB && valEl) {
        CollateralOfflineDB.saveDraft(draftKey('other'), { estimated_value: valEl.value });
      }
    }

    if (valEl) valEl.addEventListener('input', paint);
    if (global.CollateralOfflineDB) {
      CollateralOfflineDB.getDraft(draftKey('other')).then(function (fields) {
        if (fields && valEl && fields.estimated_value) valEl.value = fields.estimated_value;
        paint();
      }).catch(paint);
    } else {
      paint();
    }
  }

  function loadLocalState(pack) {
    var loanId = Number((pack && pack.loan_request_id) || cfg().loanRequestId || 0);
    var empty = { buildings: {}, land: null, others: {} };
    if (!pack || !global.CollateralOfflineDB) return Promise.resolve(empty);

    var buildingDrafts = (pack.buildings || []).map(function (b) {
      return CollateralOfflineDB.getDraft('est:boq:' + loanId + ':' + b.id).then(function (d) {
        return { id: b.id, draft: d, building: b };
      }).catch(function () { return { id: b.id, draft: null, building: b }; });
    });
    var landDraft = pack.land
      ? CollateralOfflineDB.getDraft('est:land:' + loanId + ':' + pack.land.id).catch(function () { return null; })
      : Promise.resolve(null);
    var otherDrafts = (pack.other_items || []).map(function (it) {
      return CollateralOfflineDB.getDraft('est:other:' + loanId + ':' + it.id).then(function (d) {
        return { id: it.id, draft: d };
      }).catch(function () { return { id: it.id, draft: null }; });
    });

    return Promise.all([
      Promise.all(buildingDrafts),
      landDraft,
      Promise.all(otherDrafts),
      CollateralOfflineDB.listPending().catch(function () { return []; }),
    ]).then(function (parts) {
      var buildings = {};
      parts[0].forEach(function (row) {
        var fields = row.draft;
        (parts[3] || []).forEach(function (q) {
          if (q.kind === 'boq' && Number(q.subject_id) === Number(row.id) && q.fields) fields = q.fields;
        });
        buildings[row.id] = boqFromFields(row.building, fields).total;
      });
      var landFields = parts[1];
      (parts[3] || []).forEach(function (q) {
        if (q.kind === 'asset_site' && pack.land && Number(q.subject_id) === Number(pack.land.id) && q.fields) {
          landFields = q.fields;
        }
      });
      var others = {};
      parts[2].forEach(function (row) {
        var val = row.draft && row.draft.estimated_value;
        (parts[3] || []).forEach(function (q) {
          if (q.kind === 'asset_site' && Number(q.subject_id) === Number(row.id) && q.fields && q.fields.estimated_value) {
            val = q.fields.estimated_value;
          }
        });
        if (val != null && val !== '') others[row.id] = num(val);
      });
      return {
        buildings: buildings,
        land: landFields ? resolveLandTotal(pack, landFields) : null,
        others: others,
      };
    });
  }

  function paintReview(pack) {
    var visit = cfg().visitKind;
    if (visit === 'building' && !$('boq-form')) {
      var b = currentBuilding(pack);
      var apply = function (fields) {
        paintBoqTruth(b, fields, pack);
      };
      if (!global.CollateralOfflineDB) { apply(null); return; }
      CollateralOfflineDB.getDraft(draftKey('boq')).then(function (fields) {
        return CollateralOfflineDB.listPending().then(function (rows) {
          var queued = latestQueueFields(rows, 'boq', cfg().subjectId);
          apply(queued || fields);
        });
      }).catch(function () { apply(null); });
    }
  }

  function paintSummary(pack) {
    if (!$('offline-summary-grand') && !$('offline-coverage-grand')) return;
    loadLocalState(pack).then(function (state) {
      Object.keys(state.buildings || {}).forEach(function (id) {
        var span = document.querySelector('[data-live-building-total="' + id + '"]');
        if (span) span.textContent = money(state.buildings[id]);
      });
      var grand = liveGrand(pack, {
        buildings: state.buildings,
        land: state.land,
        others: state.others,
      });
      setCoverage(grand, pack);
    }).catch(function () { /* keep server totals */ });
  }

  function boot() {
    var pack = parsePack();
    if (!pack) return;
    bindBoq(pack);
    bindCityCatalog(pack);
    bindLand(pack);
    bindOther(pack);
    bindMarketBands(pack);
    paintReview(pack);
    paintSummary(pack);
  }

  global.CollateralOfflineEstimate = {
    fillZones: fillZones,
    fillCities: fillCities,
    parsePack: parsePack,
    rebuildBoqForm: rebuildBoqForm,
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})(window);
