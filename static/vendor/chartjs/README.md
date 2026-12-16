# Chart.js 4.4.6

`chart.umd.min.js` is Chart.js v4.4.6 (https://www.chartjs.org/), served from
this app instead of a CDN so dashboards work on branch networks without
internet access and do not change when a new Chart.js version is released.

Licence: MIT (see the header comment in the file).
To upgrade, replace the file with a newer `dist/chart.umd.min.js` from the
`chart.js` npm package and bump the `?v=` query in the templates that load it.
