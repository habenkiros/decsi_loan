/**
 * Live collateral estimate on the field visit pages: BOQ catalog per woreda, line and
 * building totals, land and other-asset totals, and loan coverage as the officer types.
 * Data: the estimation pack (json_script #collateral-estimation-data); page details in
 * window.COLLATERAL_ESTIMATE {visitKind, subjectId, loanRequestId}.
 */
(function (global) {
  'use strict';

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

  function cfg() { return global.COLLATERAL_ESTIMATE || {}; }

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

    function apply(cityId) {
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
      finish(startCity);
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
      loadCity(null);
    }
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
    var el = $('live-coverage-line');
    if (el && pack) el.innerHTML = coverageHtml(grand, pack);
    var amount = num(pack && pack.amount_requested);
    var pct = amount ? (grand / amount) * 100 : null;
    ['live-summary-grand', 'live-coverage-grand', 'live-footer-grand'].forEach(function (id) {
      var grandEl = $(id);
      if (grandEl) grandEl.textContent = money(grand);
    });
    ['live-summary-coverage', 'live-coverage-pct'].forEach(function (id) {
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
    var totalEl = $('live-building-total');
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
    });
    var search = $('boq-search');
    if (search) search.addEventListener('input', filterBoqRows);
    var entered = $('boq-entered-only');
    if (entered) entered.addEventListener('change', filterBoqRows);
    recalcBoq(pack);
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
    var totalEl = $('live-land-total');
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
    }

    if (sizeEl) sizeEl.addEventListener('input', function () { paint(fieldsFromForm()); });
    if (priceEl) priceEl.addEventListener('input', function () { paint(fieldsFromForm()); });

    paint(fieldsFromForm());
  }

  function bindOther(pack) {
    var valEl = $('id_estimated_value');
    var totalEl = $('live-other-total');
    if (!valEl && !totalEl) return;

    function paint() {
      var value = valEl ? num(valEl.value) : num(totalEl && totalEl.textContent);
      if (totalEl && valEl) totalEl.textContent = value ? money(value) : (totalEl.textContent || '—');
      var itemId = Number(cfg().subjectId);
      setCoverage(liveGrand(pack, { other: { id: itemId, total: value } }), pack);
    }

    if (valEl) valEl.addEventListener('input', paint);
    paint();
  }

  function paintReview(pack) {
    var visit = cfg().visitKind;
    if (visit === 'building' && !$('boq-form')) {
      paintBoqTruth(currentBuilding(pack), null, pack);
    }
  }

  function boot() {
    var pack = parsePack();
    if (!pack) return;
    bindBoq(pack);
    bindCityCatalog(pack);
    bindLand(pack);
    bindOther(pack);
    paintReview(pack);
  }

  global.CollateralEstimate = {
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
