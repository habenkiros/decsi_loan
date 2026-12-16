/* Portfolio reporting dashboard charts (Chart.js). */
(function () {
  function ready(fn) {
    if (document.readyState !== 'loading') fn();
    else document.addEventListener('DOMContentLoaded', fn);
  }

  var PALETTE = ['#064420', '#0f8a55', '#1f6f8b', '#c98a12', '#c0392b', '#2d6a4f', '#5c6f63', '#0a5c2e'];
  var instances = [];

  function isDark() {
    return document.documentElement.getAttribute('data-theme') === 'dark';
  }

  function defaults() {
    var dark = isDark();
    return {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: {
          position: 'bottom',
          labels: {
            boxWidth: 12,
            usePointStyle: true,
            padding: 14,
            color: dark ? '#c8c8c8' : '#5c6f63'
          }
        }
      },
      scales: {
        x: {
          grid: { display: false, color: dark ? 'rgba(255,255,255,0.06)' : 'rgba(6,68,32,0.08)' },
          ticks: { color: dark ? '#9a9a9a' : '#5c6f63', maxRotation: 0 }
        },
        y: {
          beginAtZero: true,
          ticks: { precision: 0, color: dark ? '#9a9a9a' : '#5c6f63' },
          grid: { color: dark ? 'rgba(255,255,255,0.06)' : 'rgba(6,68,32,0.08)' }
        }
      }
    };
  }

  function destroyAll() {
    instances.forEach(function (chart) {
      try { chart.destroy(); } catch (e) {}
    });
    instances = [];
  }

  // Each chart gets its own copy of the options: Chart.js writes into the
  // options it is given (scale types, resolved defaults), so sharing one
  // object let a vertical chart turn a later horizontal chart's axes around.
  function clone(value) {
    if (Array.isArray(value)) return value.map(clone);
    if (value && typeof value === 'object' && Object.getPrototypeOf(value) === Object.prototype) {
      var copy = {};
      Object.keys(value).forEach(function (key) { copy[key] = clone(value[key]); });
      return copy;
    }
    return value;
  }

  function make(el, config) {
    if (!el || typeof Chart === 'undefined') return;
    config.options = clone(config.options || {});
    if (config.options.indexAxis === 'y' && config.options.scales) {
      // Horizontal bars: categories on y, values on x.
      var sx = config.options.scales.x || {};
      var sy = config.options.scales.y || {};
      config.options.scales.x = Object.assign({}, sy, { type: 'linear', beginAtZero: true, grid: sy.grid || sx.grid });
      config.options.scales.y = Object.assign({}, sx, { type: 'category', grid: { display: false } });
    }
    instances.push(new Chart(el, config));
  }

  function nums(rows, key) {
    return (rows || []).map(function (row) { return Number(row[key] || 0); });
  }

  function labels(rows, key) {
    return (rows || []).map(function (row) { return row[key] || '—'; });
  }

  function hasValues(arr) {
    return (arr || []).some(function (n) { return Number(n) > 0; });
  }

  function draw() {
    if (typeof Chart === 'undefined') return;
    destroyAll();
    var data = window.REPORT_CHARTS || {};
    var base = defaults();
    var noLegend = Object.assign({}, base, {
      plugins: Object.assign({}, base.plugins, { legend: { display: false } })
    });

    var funnel = data.funnel || [];
    make(document.getElementById('reportFunnelChart'), {
      type: 'bar',
      data: {
        labels: labels(funnel, 'label'),
        datasets: [{
          label: 'Loans',
          data: nums(funnel, 'n'),
          backgroundColor: PALETTE,
          borderRadius: 6,
          maxBarThickness: 28
        }]
      },
      options: Object.assign({}, noLegend, { indexAxis: 'y' })
    });

    var queue = data.queue || {};
    make(document.getElementById('reportQueueChart'), {
      type: 'doughnut',
      data: {
        labels: ['Approved', 'Pending', 'Rejected'],
        datasets: [{
          data: [queue.approved || 0, queue.pending || 0, queue.rejected || 0],
          backgroundColor: ['#0f8a55', '#c98a12', '#c0392b'],
          borderWidth: 0,
          hoverOffset: 4
        }]
      },
      options: Object.assign({}, base, {
        cutout: '62%',
        scales: { x: { display: false }, y: { display: false } }
      })
    });

    var amounts = data.amounts || {};
    make(document.getElementById('reportAmountsChart'), {
      type: 'bar',
      data: {
        labels: ['Requested', 'Committee final', 'Disbursed'],
        datasets: [{
          label: 'ETB',
          data: [amounts.requested || 0, amounts.approved || 0, amounts.disbursed || 0],
          backgroundColor: ['#1f6f8b', '#0f8a55', '#064420'],
          borderRadius: 6,
          maxBarThickness: 42
        }]
      },
      options: Object.assign({}, noLegend, {
        scales: Object.assign({}, noLegend.scales, {
          y: Object.assign({}, noLegend.scales.y, { ticks: { precision: 0 } })
        })
      })
    });

    var monthly = data.monthly || [];
    make(document.getElementById('reportMonthlyChart'), {
      type: 'line',
      data: {
        labels: labels(monthly, 'label'),
        datasets: [
          {
            label: 'Registered',
            data: nums(monthly, 'loans'),
            borderColor: '#064420',
            backgroundColor: 'rgba(6, 68, 32, 0.12)',
            tension: 0.3,
            fill: true,
            pointRadius: 3
          },
          {
            label: 'Committee approved',
            data: nums(monthly, 'committee_ok'),
            borderColor: '#0f8a55',
            tension: 0.3,
            fill: false,
            pointRadius: 3
          },
          {
            label: 'Disbursed',
            data: nums(monthly, 'disbursed'),
            borderColor: '#1f6f8b',
            tension: 0.3,
            fill: false,
            pointRadius: 3
          }
        ]
      },
      options: base
    });

    var aging = data.aging || [];
    make(document.getElementById('reportAgingChart'), {
      type: 'bar',
      data: {
        labels: labels(aging, 'label'),
        datasets: [{
          label: 'Open files',
          data: nums(aging, 'count'),
          backgroundColor: ['#0f8a55', '#2d6a4f', '#c98a12', '#c0392b'],
          borderRadius: 6,
          maxBarThickness: 40
        }]
      },
      options: noLegend
    });

    var products = data.by_category || [];
    make(document.getElementById('reportProductChart'), {
      type: 'bar',
      data: {
        labels: labels(products, 'name'),
        datasets: [{
          label: 'Requested ETB',
          data: nums(products, 'amount'),
          backgroundColor: 'rgba(6, 68, 32, 0.82)',
          borderRadius: 6,
          maxBarThickness: 28
        }]
      },
      options: Object.assign({}, noLegend, { indexAxis: 'y' })
    });

    var bands = data.by_score_band || [];
    make(document.getElementById('reportScoreChart'), {
      type: 'bar',
      data: {
        labels: labels(bands, 'label'),
        datasets: [{
          label: 'Loans',
          data: nums(bands, 'count'),
          backgroundColor: ['#0f8a55', '#2d6a4f', '#c98a12', '#c0392b', '#5c6f63'],
          borderRadius: 6,
          maxBarThickness: 40
        }]
      },
      options: noLegend
    });

    var source = data.source || [];
    make(document.getElementById('reportSourceChart'), {
      type: 'doughnut',
      data: {
        labels: labels(source, 'label'),
        datasets: [{
          data: nums(source, 'total'),
          backgroundColor: PALETTE,
          borderWidth: 0,
          hoverOffset: 4
        }]
      },
      options: Object.assign({}, base, {
        cutout: '58%',
        scales: { x: { display: false }, y: { display: false } }
      })
    });

    var origin = data.origin || [];
    var originEl = document.getElementById('reportOriginChart');
    if (originEl && hasValues(nums(origin, 'total'))) {
      make(originEl, {
        type: 'doughnut',
        data: {
          labels: labels(origin, 'label'),
          datasets: [{
            data: nums(origin, 'total'),
            backgroundColor: ['#064420', '#1f6f8b', '#c98a12'],
            borderWidth: 0,
            hoverOffset: 4
          }]
        },
        options: Object.assign({}, base, {
          cutout: '58%',
          scales: { x: { display: false }, y: { display: false } }
        })
      });
    }

    var branches = data.by_branch || [];
    make(document.getElementById('reportBranchChart'), {
      type: 'bar',
      data: {
        labels: labels(branches, 'name'),
        datasets: [{
          label: 'Loans',
          data: nums(branches, 'total'),
          backgroundColor: 'rgba(6, 68, 32, 0.82)',
          borderRadius: 6,
          maxBarThickness: 36
        }]
      },
      options: noLegend
    });
  }

  ready(function () {
    draw();
    if (typeof MutationObserver === 'undefined') return;
    var observer = new MutationObserver(function () { draw(); });
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  });
})();
