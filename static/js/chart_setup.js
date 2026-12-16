/* Shared Chart.js defaults for the staff hub: app font, theme colours,
   tooltips, and short axis labels for large amounts (1.2M, 350K). */
(function () {
  if (typeof Chart === 'undefined') return;

  var root = document.documentElement;
  var css = getComputedStyle(root);
  function token(name, fallback) {
    var v = css.getPropertyValue(name);
    return v && v.trim() ? v.trim() : fallback;
  }
  var dark = root.getAttribute('data-theme') === 'dark';

  Chart.defaults.font.family = token('--font-sans', '"Source Sans 3", "Noto Sans Ethiopic", system-ui, sans-serif');
  Chart.defaults.font.size = 12;
  Chart.defaults.color = dark ? '#a9b4ae' : token('--c-muted', '#5d6b63');
  Chart.defaults.borderColor = dark ? 'rgba(255,255,255,0.07)' : 'rgba(16,32,24,0.08)';
  Chart.defaults.maintainAspectRatio = false;

  var tip = Chart.defaults.plugins.tooltip;
  tip.backgroundColor = dark ? '#f2f5f3' : '#10241a';
  tip.titleColor = dark ? '#10241a' : '#ffffff';
  tip.bodyColor = dark ? '#10241a' : '#ffffff';
  tip.padding = 10;
  tip.cornerRadius = 8;
  tip.boxPadding = 4;
  tip.titleFont = { weight: '600' };

  Chart.defaults.plugins.legend.labels.usePointStyle = true;
  Chart.defaults.plugins.legend.labels.boxWidth = 8;

  function shortNumber(value) {
    var n = Number(value);
    if (!isFinite(n)) return value;
    var abs = Math.abs(n);
    if (abs >= 1e9) return (n / 1e9).toLocaleString('en-US', { maximumFractionDigits: 1 }) + 'B';
    if (abs >= 1e6) return (n / 1e6).toLocaleString('en-US', { maximumFractionDigits: 1 }) + 'M';
    if (abs >= 1e4) return (n / 1e3).toLocaleString('en-US', { maximumFractionDigits: 0 }) + 'K';
    return n.toLocaleString('en-US', { maximumFractionDigits: 2 });
  }
  Chart.defaults.scales.linear.ticks.callback = shortNumber;
  window.hubShortNumber = shortNumber;
})();
