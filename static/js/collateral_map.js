/**
 * Collateral location map.
 * - Gebeta tiles (Phase 2): MapLibre GL + Gebeta style JSON (Bearer API key)
 *   Docs: https://docs.gebeta.app/docs · https://github.com/AfriGebeta/gebeta-tiles-js
 * - Fallback: Leaflet + Esri street / satellite (never tile.openstreetmap.org — OSM blocks apps;
 *   CARTO's free basemaps now need an API key)
 */
(function (global) {
  'use strict';

  var DEFAULT_CENTER_LATLON = [9.03, 38.74];
  var DEFAULT_CENTER_LNGLAT = [38.74, 9.03];
  var DEFAULT_ZOOM = 13;
  var maps = {};

  function provider() {
    return global.COLLATERAL_MAP_PROVIDER || {};
  }

  function useGebeta() {
    var p = provider();
    return p.tiles === 'gebeta' && p.gebetaConfigured && p.apiKey && global.maplibregl;
  }

  function useGoogle() {
    var p = provider();
    return p.tiles === 'google' && p.googleConfigured && p.googleApiKey;
  }

  function whenGoogleReady(fn) {
    if (global.google && global.google.maps) {
      fn();
      return;
    }
    global.__collateralGoogleMapsCallbacks = global.__collateralGoogleMapsCallbacks || [];
    global.__collateralGoogleMapsCallbacks.push(fn);
    ensureGoogleMapsScript();
  }

  function ensureGoogleMapsScript() {
    if (global.__collateralGoogleMapsLoading) return;
    if (global.google && global.google.maps) {
      flushGoogleCallbacks();
      return;
    }
    var key = provider().googleApiKey;
    if (!key) return;
    global.__collateralGoogleMapsLoading = true;
    global.__collateralGoogleMapsBoot = function () {
      global.__collateralGoogleMapsReady = true;
      global.__collateralGoogleMapsLoading = false;
      flushGoogleCallbacks();
    };
    var s = document.createElement('script');
    s.async = true;
    s.defer = true;
    s.src =
      'https://maps.googleapis.com/maps/api/js?key=' +
      encodeURIComponent(key) +
      '&callback=__collateralGoogleMapsBoot';
    s.onerror = function () {
      global.__collateralGoogleMapsLoading = false;
      // Fall back to free Leaflet if Google script fails
      document.querySelectorAll('.collateral-map-canvas').forEach(function (canvas) {
        if (!maps[canvas.id] && global.L) {
          initLeaflet(canvas, readConfig(canvas), canvas.id);
        }
      });
    };
    document.head.appendChild(s);
  }

  function flushGoogleCallbacks() {
    var cbs = global.__collateralGoogleMapsCallbacks || [];
    global.__collateralGoogleMapsCallbacks = [];
    cbs.forEach(function (fn) {
      try { fn(); } catch (e) { /* ignore */ }
    });
  }

  /** Write clicked/typed map coords into registration / field-visit lat-lon inputs. */
  function distanceM(lat1, lon1, lat2, lon2) {
    var r = 6371000;
    var p1 = lat1 * Math.PI / 180;
    var p2 = lat2 * Math.PI / 180;
    var dp = p2 - p1;
    var dl = (lon2 - lon1) * Math.PI / 180;
    var x = Math.sin(dp / 2) * Math.sin(dp / 2) +
      Math.cos(p1) * Math.cos(p2) * Math.sin(dl / 2) * Math.sin(dl / 2);
    return 2 * r * Math.asin(Math.sqrt(x));
  }

  /**
   * When the pin started from a device GPS fix (collateral_field.js keeps it in
   * site_gps_device_lat / _lon), moving it is recorded as "adjusted" and the
   * server stores how far it moved. Otherwise it is a plain map pin.
   */
  function pushCoordsToForm(lat, lon, source) {
    var latEl = document.getElementById('site_gps_lat');
    var lonEl = document.getElementById('site_gps_lon');
    var srcEl = document.getElementById('site_gps_source');
    var accEl = document.getElementById('site_gps_accuracy_m');
    var devLatEl = document.getElementById('site_gps_device_lat');
    var devLonEl = document.getElementById('site_gps_device_lon');
    var status = document.getElementById('site-gps-status');
    var devLat = devLatEl && devLatEl.value ? parseFloat(devLatEl.value) : NaN;
    var devLon = devLonEl && devLonEl.value ? parseFloat(devLonEl.value) : NaN;
    var fromDevice = !isNaN(devLat) && !isNaN(devLon);
    if (latEl) latEl.value = Number(lat).toFixed(8);
    if (lonEl) lonEl.value = Number(lon).toFixed(8);
    if (srcEl) srcEl.value = fromDevice ? 'adjusted' : (source || 'map');
    if (accEl) accEl.value = '';
    if (status) {
      status.classList.remove('field-gps-none', 'field-gps-warn');
      status.classList.add('field-gps-ok');
      var where = Number(lat).toFixed(6) + ', ' + Number(lon).toFixed(6);
      status.textContent = fromDevice
        ? 'Pin moved ' + Math.round(distanceM(devLat, devLon, lat, lon)) + ' m from the device GPS fix: ' + where
        : 'Map pin: ' + where;
    }
    try {
      document.dispatchEvent(new CustomEvent('collateral:site-gps-updated', {
        detail: {
          mapId: global.COLLATERAL_SITE_MAP_ID || null,
          lat: lat,
          lon: lon,
          accuracy: null,
          label: 'Map pin',
          keepView: true,
        },
      }));
    } catch (e) { /* ignore */ }
  }

  function allowClickToSet(container) {
    if (provider().clickToSet === false) return false;
    if (container && container.getAttribute('data-auto-live-gps') === '0') {
      // Still allow click for optional yard pins
    }
    var latEl = document.getElementById('site_gps_lat');
    var lonEl = document.getElementById('site_gps_lon');
    // Locked (submitted) collateral renders the inputs disabled: no moving the pin.
    return !!(latEl && lonEl && !latEl.disabled && !lonEl.disabled);
  }

  function siteIconHtml() {
    return '<span class="collateral-map-pin collateral-map-pin-site" title="Registered site">📍</span>';
  }
  function declaredIconHtml(far) {
    return '<span class="collateral-map-pin collateral-map-pin-declared' + (far ? ' far' : '') + '" title="Declared address">🏠</span>';
  }
  function photoIconHtml(far) {
    return '<span class="collateral-map-pin collateral-map-pin-photo' + (far ? ' far' : '') + '" title="Field photo">📷</span>';
  }

  function popupHtml(marker) {
    var html = '<div class="collateral-map-popup"><strong>' + marker.label + '</strong>';
    html += '<br><small>' + marker.lat.toFixed(6) + ', ' + marker.lon.toFixed(6) + '</small>';
    if (marker.accuracy_m != null) {
      html += '<br><small>±' + Math.round(marker.accuracy_m) + ' m accuracy</small>';
    }
    if (marker.kind === 'photo' && marker.distance_m != null) {
      html += '<br><small>' + marker.distance_m + ' m from registered site</small>';
      if (marker.far_from_site) {
        html += '<br><em style="color:#c62828;">Outside verification radius</em>';
      }
    }
    if (marker.kind === 'declared_address') {
      if (marker.address_text) {
        html += '<br><small>' + marker.address_text + '</small>';
      }
      if (marker.distance_from_site_m != null) {
        html += '<br><small>' + marker.distance_from_site_m + ' m from field site</small>';
        if (marker.far_from_site) {
          html += '<br><em style="color:#c62828;">Far from declared address area</em>';
        }
      }
    }
    if (marker.image_url) {
      html += '<br><a href="' + marker.image_url + '" target="_blank" rel="noopener"><img src="' + marker.image_url + '" alt="" style="max-width:120px;margin-top:4px;border-radius:4px;"></a>';
    }
    html += '</div>';
    return html;
  }

  function circlePolygon(lon, lat, radiusM, steps) {
    steps = steps || 64;
    var coords = [];
    var latRad = (lat * Math.PI) / 180;
    var metersPerDegLat = 111320;
    var metersPerDegLon = 111320 * Math.cos(latRad);
    for (var i = 0; i <= steps; i++) {
      var a = (i / steps) * 2 * Math.PI;
      var dLat = (radiusM * Math.sin(a)) / metersPerDegLat;
      var dLon = (radiusM * Math.cos(a)) / metersPerDegLon;
      coords.push([lon + dLon, lat + dLat]);
    }
    return {
      type: 'Feature',
      geometry: { type: 'Polygon', coordinates: [coords] },
      properties: {},
    };
  }

  /* ---------- Leaflet backend ---------- */

  function leafletSiteIcon() {
    return L.divIcon({
      className: 'collateral-map-pin-wrap',
      html: siteIconHtml(),
      iconSize: [28, 28],
      iconAnchor: [14, 28],
    });
  }
  function leafletDeclaredIcon(far) {
    return L.divIcon({
      className: 'collateral-map-pin-wrap',
      html: declaredIconHtml(far),
      iconSize: [26, 26],
      iconAnchor: [13, 26],
    });
  }
  function leafletPhotoIcon(far) {
    return L.divIcon({
      className: 'collateral-map-pin-wrap',
      html: photoIconHtml(far),
      iconSize: [26, 26],
      iconAnchor: [13, 26],
    });
  }

  /** Called with (lat, lon) when the officer drops the site pin somewhere new. */
  function siteDragHandler(mapKey) {
    return function (lat, lon) {
      pushCoordsToForm(lat, lon, 'map');
      updateLiveSite(mapKey, lat, lon, null, 'Map pin', { keepView: true });
    };
  }

  function drawLeafletMarkers(map, layerGroup, data, onSiteDrag) {
    layerGroup.clearLayers();
    var bounds = [];
    (data.markers || []).forEach(function (m) {
      var latlng = [m.lat, m.lon];
      bounds.push(latlng);
      var icon;
      if (m.kind === 'site') icon = leafletSiteIcon();
      else if (m.kind === 'declared_address') icon = leafletDeclaredIcon(m.far_from_site);
      else icon = leafletPhotoIcon(m.far_from_site);
      var draggable = m.kind === 'site' && !!onSiteDrag;
      var lm = L.marker(latlng, { icon: icon, draggable: draggable, autoPan: draggable });
      if (draggable) {
        lm.on('dragend', function () {
          var ll = lm.getLatLng();
          onSiteDrag(ll.lat, ll.lng);
        });
      }
      layerGroup.addLayer(lm.bindPopup(popupHtml(m)));
      if (m.accuracy_m && m.accuracy_m > 0) {
        layerGroup.addLayer(L.circle(latlng, {
          radius: m.accuracy_m,
          color: m.kind === 'site' ? '#1565c0' : (m.kind === 'declared_address' ? '#6a1b9a' : '#2e7d32'),
          fillOpacity: 0.08,
          weight: 1,
        }));
      }
      if (m.kind === 'site') {
        (data.markers || []).forEach(function (p) {
          if (p.kind === 'photo') {
            layerGroup.addLayer(L.polyline([[m.lat, m.lon], [p.lat, p.lon]], {
              color: p.far_from_site ? '#c62828' : '#66bb6a',
              dashArray: p.far_from_site ? '6 4' : '4 6',
              weight: 2,
              opacity: 0.7,
            }));
          }
          if (p.kind === 'declared_address' && p.lat != null) {
            layerGroup.addLayer(L.polyline([[m.lat, m.lon], [p.lat, p.lon]], {
              color: p.far_from_site ? '#e65100' : '#9575cd',
              dashArray: '8 4',
              weight: 2,
              opacity: 0.75,
            }));
          }
        });
      }
    });
    if (data.keepView) return;
    if (bounds.length === 1) map.setView(bounds[0], 17);
    else if (bounds.length > 1) map.fitBounds(bounds, { padding: [40, 40], maxZoom: 18 });
  }

  function initLeaflet(container, data, mapKey) {
    if (!global.L) return null;
    var map = L.map(container, { scrollWheelZoom: true });
    // Do NOT use tile.openstreetmap.org — OSM blocks bulk/app use with 403
    // (osm.wiki/Blocked). Use policy-friendly hosted layers instead.
    // CARTO's free basemaps now answer every tile with an "API key required"
    // image, so Esri's street map is the default.
    var street = L.tileLayer(
      'https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}',
      { attribution: 'Tiles &copy; Esri', maxZoom: 19 }
    );
    var satellite = L.tileLayer(
      'https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}',
      { attribution: 'Tiles &copy; Esri', maxZoom: 19 }
    );
    street.addTo(map);
    L.control.layers(
      { 'Street map': street, 'Satellite': satellite },
      null,
      { collapsed: true, position: 'topright' }
    ).addTo(map);
    var layer = L.layerGroup().addTo(map);
    var onSiteDrag = allowClickToSet(container) ? siteDragHandler(mapKey) : null;
    if (!data.markers || !data.markers.length) map.setView(DEFAULT_CENTER_LATLON, DEFAULT_ZOOM);
    else drawLeafletMarkers(map, layer, data, onSiteDrag);
    maps[mapKey] = { engine: 'leaflet', map: map, layer: layer, data: data, markers: [], onSiteDrag: onSiteDrag };
    if (onSiteDrag) {
      map.on('click', function (ev) {
        if (!ev || !ev.latlng) return;
        onSiteDrag(ev.latlng.lat, ev.latlng.lng);
      });
      container.title = (container.title || '') + ' Tap the map or drag the pin to the exact spot.';
    }
    addOfflineTilesControl(map, data);
    setTimeout(function () { map.invalidateSize(); }, 200);
    return maps[mapKey];
  }

  /* ---------- Map for offline use ----------
   * Tiles the officer has looked at are kept by the offline app's service worker.
   * This button also fetches the area around the site (about 400 m, zoom 14–18,
   * street and satellite) while there is signal, so the map still shows in the field.
   */
  var OFFLINE_RADIUS_M = 400;

  function tileRange(lat, lon, z, radiusM) {
    var n = Math.pow(2, z);
    var rad = lat * Math.PI / 180;
    var x = Math.floor((lon + 180) / 360 * n);
    var y = Math.floor((1 - Math.log(Math.tan(rad) + 1 / Math.cos(rad)) / Math.PI) / 2 * n);
    var tileM = 40075016 * Math.cos(rad) / n;
    var r = Math.max(1, Math.ceil(radiusM / tileM));
    return { x0: Math.max(0, x - r), x1: Math.min(n - 1, x + r), y0: Math.max(0, y - r), y1: Math.min(n - 1, y + r) };
  }

  function offlineTileUrls(lat, lon) {
    var urls = [];
    for (var z = 14; z <= 18; z++) {
      var t = tileRange(lat, lon, z, OFFLINE_RADIUS_M);
      for (var x = t.x0; x <= t.x1; x++) {
        for (var y = t.y0; y <= t.y1; y++) {
          urls.push('https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/' + z + '/' + y + '/' + x);
          urls.push('https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/' + z + '/' + y + '/' + x);
        }
      }
    }
    return urls;
  }

  function addOfflineTilesControl(map, data) {
    var site = null;
    (data.markers || []).forEach(function (m) { if (m.kind === 'site' && m.lat != null && m.lon != null) site = m; });
    var sw = global.navigator && global.navigator.serviceWorker;
    if (!site || !sw || !sw.controller || !global.L || !global.L.Control) return;
    var Ctl = global.L.Control.extend({
      options: { position: 'bottomleft' },
      onAdd: function () {
        var box = global.L.DomUtil.create('div', 'leaflet-bar collateral-map-offline');
        var btn = global.L.DomUtil.create('button', 'collateral-map-offline-btn', box);
        btn.type = 'button';
        btn.textContent = 'Save map for offline';
        btn.title = 'Keep the map around this site on the phone, for use without signal';
        global.L.DomEvent.disableClickPropagation(box);
        global.L.DomEvent.on(btn, 'click', function () {
          if (!sw.controller) return;
          var urls = offlineTileUrls(Number(site.lat), Number(site.lon));
          btn.disabled = true;
          btn.textContent = 'Saving map…';
          var channel = new MessageChannel();
          channel.port1.onmessage = function (ev) {
            var r = ev.data || {};
            btn.disabled = false;
            btn.textContent = r.saved ? ('Map saved (' + r.saved + ' tiles)') : 'Could not save — try with signal';
          };
          sw.controller.postMessage({ type: 'CACHE_TILES', urls: urls }, [channel.port2]);
        });
        return box;
      },
    });
    new Ctl().addTo(map);
  }

  /* ---------- Google Maps backend ---------- */

  function googleMarkerColor(kind, far) {
    if (kind === 'site') return '#1565c0';
    if (kind === 'declared_address') return far ? '#e65100' : '#6a1b9a';
    return far ? '#c62828' : '#2e7d32';
  }

  function clearGoogleMarkers(entry) {
    (entry.gMarkers || []).forEach(function (mk) {
      try { mk.setMap(null); } catch (e) { /* ignore */ }
    });
    entry.gMarkers = [];
  }

  function drawGoogleMarkers(entry, data) {
    clearGoogleMarkers(entry);
    var bounds = new google.maps.LatLngBounds();
    var hasBound = false;
    (data.markers || []).forEach(function (m) {
      if (m.lat == null || m.lon == null) return;
      var pos = { lat: m.lat, lng: m.lon };
      var draggable = m.kind === 'site' && !!entry.onSiteDrag;
      var marker = new google.maps.Marker({
        position: pos,
        map: entry.map,
        draggable: draggable,
        title: m.label || m.kind,
        icon: {
          path: google.maps.SymbolPath.CIRCLE,
          scale: m.kind === 'site' ? 10 : 8,
          fillColor: googleMarkerColor(m.kind, m.far_from_site),
          fillOpacity: 0.95,
          strokeColor: '#ffffff',
          strokeWeight: 2,
        },
      });
      var info = new google.maps.InfoWindow({ content: popupHtml(m) });
      marker.addListener('click', function () { info.open(entry.map, marker); });
      if (draggable) {
        marker.addListener('dragend', function (ev) {
          if (ev && ev.latLng) entry.onSiteDrag(ev.latLng.lat(), ev.latLng.lng());
        });
      }
      entry.gMarkers.push(marker);
      bounds.extend(pos);
      hasBound = true;
    });
    if (data.keepView) return;
    if (hasBound) {
      if ((data.markers || []).length === 1) {
        entry.map.setCenter(bounds.getCenter());
        entry.map.setZoom(17);
      } else {
        entry.map.fitBounds(bounds, 40);
      }
    } else {
      entry.map.setCenter({ lat: DEFAULT_CENTER_LATLON[0], lng: DEFAULT_CENTER_LATLON[1] });
      entry.map.setZoom(DEFAULT_ZOOM);
    }
  }

  function initGoogle(container, data, mapKey) {
    whenGoogleReady(function () {
      if (!global.google || !google.maps) {
        if (global.L) initLeaflet(container, data, mapKey);
        return;
      }
      if (maps[mapKey] && maps[mapKey].engine === 'google') {
        maps[mapKey].data = data;
        drawGoogleMarkers(maps[mapKey], data);
        return;
      }
      var map = new google.maps.Map(container, {
        center: { lat: DEFAULT_CENTER_LATLON[0], lng: DEFAULT_CENTER_LATLON[1] },
        zoom: DEFAULT_ZOOM,
        mapTypeControl: true,
        streetViewControl: false,
        fullscreenControl: true,
      });
      var entry = {
        engine: 'google', map: map, data: data, gMarkers: [],
        onSiteDrag: allowClickToSet(container) ? siteDragHandler(mapKey) : null,
      };
      maps[mapKey] = entry;
      drawGoogleMarkers(entry, data || { markers: [] });
      if (entry.onSiteDrag) {
        map.addListener('click', function (ev) {
          if (!ev || !ev.latLng) return;
          entry.onSiteDrag(ev.latLng.lat(), ev.latLng.lng());
        });
        container.title = (container.title || '') + ' Tap the map or drag the pin to the exact spot.';
      }
      var badge = document.createElement('div');
      badge.className = 'collateral-map-provider-badge';
      badge.innerHTML = 'Map: Google Maps';
      container.appendChild(badge);
    });
    return maps[mapKey] || { engine: 'google-pending', data: data };
  }

  /* ---------- Gebeta / MapLibre backend ---------- */

  function gebetaTransformRequest(url, resourceType) {
    var key = provider().apiKey;
    if (!key) return { url: url };
    if (url.indexOf('tiles.gebeta.app') !== -1 || url.indexOf('gebeta.app') !== -1) {
      return {
        url: url,
        headers: { Authorization: 'Bearer ' + key },
      };
    }
    return { url: url };
  }

  function clearGebetaOverlays(entry) {
    (entry.domMarkers || []).forEach(function (mk) {
      try { mk.remove(); } catch (e) { /* ignore */ }
    });
    entry.domMarkers = [];
    var map = entry.map;
    ['collateral-lines', 'collateral-circles'].forEach(function (id) {
      if (map.getLayer(id)) map.removeLayer(id);
      if (map.getSource(id)) map.removeSource(id);
    });
  }

  function drawGebetaMarkers(entry, data) {
    var map = entry.map;
    clearGebetaOverlays(entry);
    var bounds = new maplibregl.LngLatBounds();
    var hasBound = false;
    var lineFeatures = [];
    var circleFeatures = [];
    var site = null;

    (data.markers || []).forEach(function (m) {
      if (m.kind === 'site') site = m;
    });

    (data.markers || []).forEach(function (m) {
      var el = document.createElement('div');
      el.className = 'collateral-map-marker-el';
      if (m.kind === 'site') el.innerHTML = siteIconHtml();
      else if (m.kind === 'declared_address') el.innerHTML = declaredIconHtml(m.far_from_site);
      else el.innerHTML = photoIconHtml(m.far_from_site);

      var draggable = m.kind === 'site' && !!entry.onSiteDrag;
      var marker = new maplibregl.Marker({ element: el, anchor: 'bottom', draggable: draggable })
        .setLngLat([m.lon, m.lat])
        .setPopup(new maplibregl.Popup({ offset: 18 }).setHTML(popupHtml(m)))
        .addTo(map);
      if (draggable) {
        (function (mk) {
          mk.on('dragend', function () {
            var ll = mk.getLngLat();
            entry.onSiteDrag(ll.lat, ll.lng);
          });
        })(marker);
      }
      entry.domMarkers.push(marker);
      bounds.extend([m.lon, m.lat]);
      hasBound = true;

      if (m.accuracy_m && m.accuracy_m > 0) {
        var color = m.kind === 'site' ? '#1565c0' : (m.kind === 'declared_address' ? '#6a1b9a' : '#2e7d32');
        var feat = circlePolygon(m.lon, m.lat, m.accuracy_m);
        feat.properties = { color: color };
        circleFeatures.push(feat);
      }

      if (site && m !== site) {
        if (m.kind === 'photo') {
          lineFeatures.push({
            type: 'Feature',
            properties: { color: m.far_from_site ? '#c62828' : '#66bb6a', dash: m.far_from_site ? [6, 4] : [4, 6] },
            geometry: { type: 'LineString', coordinates: [[site.lon, site.lat], [m.lon, m.lat]] },
          });
        }
        if (m.kind === 'declared_address') {
          lineFeatures.push({
            type: 'Feature',
            properties: { color: m.far_from_site ? '#e65100' : '#9575cd', dash: [8, 4] },
            geometry: { type: 'LineString', coordinates: [[site.lon, site.lat], [m.lon, m.lat]] },
          });
        }
      }
    });

    map.addSource('collateral-circles', {
      type: 'geojson',
      data: { type: 'FeatureCollection', features: circleFeatures },
    });
    map.addLayer({
      id: 'collateral-circles',
      type: 'fill',
      source: 'collateral-circles',
      paint: {
        'fill-color': ['get', 'color'],
        'fill-opacity': 0.12,
      },
    });

    map.addSource('collateral-lines', {
      type: 'geojson',
      data: { type: 'FeatureCollection', features: lineFeatures },
    });
    map.addLayer({
      id: 'collateral-lines',
      type: 'line',
      source: 'collateral-lines',
      paint: {
        'line-color': ['get', 'color'],
        'line-width': 2,
        'line-opacity': 0.75,
        'line-dasharray': [2, 2],
      },
    });

    if (data.keepView) return;
    if (!hasBound) {
      map.setCenter(DEFAULT_CENTER_LNGLAT);
      map.setZoom(DEFAULT_ZOOM);
    } else if ((data.markers || []).length === 1) {
      map.flyTo({ center: [data.markers[0].lon, data.markers[0].lat], zoom: 17 });
    } else {
      map.fitBounds(bounds, { padding: 48, maxZoom: 18 });
    }
  }

  function addGebetaStyleControl(map, entry) {
    var styles = provider().styles || {};
    var wrap = document.createElement('div');
    wrap.className = 'maplibregl-ctrl maplibregl-ctrl-group collateral-gebeta-style-ctrl';
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.title = 'Map style';
    btn.setAttribute('aria-label', 'Map style');
    btn.textContent = '◎';
    var menu = document.createElement('div');
    menu.className = 'collateral-gebeta-style-menu';
    menu.hidden = true;
    [
      { key: 'standard', label: 'Standard', url: styles.standard },
      { key: 'satellite', label: 'Satellite', url: styles.satellite },
      { key: 'terrain', label: 'Terrain', url: styles.terrain },
    ].forEach(function (opt) {
      if (!opt.url) return;
      var item = document.createElement('button');
      item.type = 'button';
      item.textContent = opt.label;
      item.addEventListener('click', function () {
        entry.styleKey = opt.key;
        menu.hidden = true;
        var data = entry.data;
        map.setStyle(opt.url);
        map.once('style.load', function () {
          drawGebetaMarkers(entry, data || { markers: [] });
        });
      });
      menu.appendChild(item);
    });
    btn.addEventListener('click', function () {
      menu.hidden = !menu.hidden;
    });
    wrap.appendChild(btn);
    wrap.appendChild(menu);
    map.getContainer().appendChild(wrap);
  }

  function addGebetaBadge(container) {
    var badge = document.createElement('div');
    badge.className = 'collateral-map-provider-badge';
    var docs = provider().docsUrl || 'https://docs.gebeta.app/docs';
    badge.innerHTML = 'Map: <a href="' + docs + '" target="_blank" rel="noopener">Gebeta Maps</a>';
    container.appendChild(badge);
  }

  function initGebeta(container, data, mapKey) {
    var styles = provider().styles || {};
    var styleUrl = styles.standard || 'https://tiles.gebeta.app/styles/standard/style.json';
    var map = new maplibregl.Map({
      container: container,
      style: styleUrl,
      center: DEFAULT_CENTER_LNGLAT,
      zoom: DEFAULT_ZOOM,
      attributionControl: true,
      transformRequest: gebetaTransformRequest,
    });
    map.addControl(new maplibregl.NavigationControl({ showCompass: false }), 'top-right');
    var entry = {
      engine: 'gebeta',
      map: map,
      data: data,
      domMarkers: [],
      styleKey: 'standard',
      onSiteDrag: allowClickToSet(container) ? siteDragHandler(mapKey) : null,
    };
    maps[mapKey] = entry;
    if (entry.onSiteDrag) {
      map.on('click', function (ev) {
        if (ev && ev.lngLat) entry.onSiteDrag(ev.lngLat.lat, ev.lngLat.lng);
      });
      container.title = (container.title || '') + ' Tap the map or drag the pin to the exact spot.';
    }
    addGebetaStyleControl(map, entry);
    addGebetaBadge(container);
    map.on('load', function () {
      drawGebetaMarkers(entry, data || { markers: [] });
      setTimeout(function () { map.resize(); }, 200);
    });
    return entry;
  }

  /* ---------- Manual / no-tiles panel ---------- */

  function initManual(container, data, mapKey) {
    var markers = (data && data.markers) || [];
    var site = null;
    markers.forEach(function (m) {
      if (m.kind === 'site') site = m;
    });
    var html =
      '<div class="collateral-map-manual">' +
      '<p><strong>Manual map mode</strong> — no online tiles. Type or paste latitude / longitude above, ' +
      'or use device GPS. Coordinates below are the registration record.</p>';
    if (site) {
      html +=
        '<p class="field-gps-ok" style="padding:0.5rem 0.75rem;border-radius:8px;">Site: ' +
        Number(site.lat).toFixed(6) + ', ' + Number(site.lon).toFixed(6) + '</p>';
    } else {
      html +=
        '<p class="field-gps-none" style="padding:0.5rem 0.75rem;border-radius:8px;">No site coordinates yet.</p>';
    }
    if (markers.length) {
      html += '<ul class="collateral-map-manual-list">';
      markers.forEach(function (m) {
        if (m.lat == null || m.lon == null) return;
        html +=
          '<li><strong>' + (m.label || m.kind) + '</strong>: ' +
          Number(m.lat).toFixed(6) + ', ' + Number(m.lon).toFixed(6) + '</li>';
      });
      html += '</ul>';
    }
    html += '</div>';
    container.innerHTML = html;
    maps[mapKey] = { engine: 'manual', data: data || { markers: [] } };
    return maps[mapKey];
  }

  /* ---------- Public API ---------- */

  function init(container, data, mapKey) {
    if (!container) return null;
    mapKey = mapKey || container.id || 'default';
    if (maps[mapKey]) {
      maps[mapKey].data = data;
      if (maps[mapKey].engine === 'gebeta') {
        if (maps[mapKey].map.isStyleLoaded()) drawGebetaMarkers(maps[mapKey], data);
        else maps[mapKey].map.once('load', function () { drawGebetaMarkers(maps[mapKey], data); });
      } else if (maps[mapKey].engine === 'google') {
        drawGoogleMarkers(maps[mapKey], data);
      } else if (maps[mapKey].engine === 'leaflet') {
        drawLeafletMarkers(maps[mapKey].map, maps[mapKey].layer, data, maps[mapKey].onSiteDrag);
      } else if (maps[mapKey].engine === 'manual') {
        initManual(container, data, mapKey);
      }
      return maps[mapKey];
    }
    var tiles = (provider().tiles || '').toLowerCase();
    if (tiles === 'manual') return initManual(container, data, mapKey);
    if (useGoogle()) return initGoogle(container, data, mapKey);
    if (useGebeta()) return initGebeta(container, data, mapKey);
    if (global.L) return initLeaflet(container, data, mapKey);
    return initManual(container, data, mapKey);
  }

  function readConfig(container) {
    var scriptId = container.getAttribute('data-config-id');
    if (!scriptId) return { markers: [] };
    var el = document.getElementById(scriptId);
    if (!el || !el.textContent) return { markers: [] };
    try { return JSON.parse(el.textContent); }
    catch (e) { return { markers: [] }; }
  }

  function updateLiveSite(mapKey, lat, lon, accuracy, label, opts) {
    var entry = maps[mapKey];
    if (!entry) return;
    var data = JSON.parse(JSON.stringify(entry.data || { markers: [] }));
    delete data.keepView;
    data.markers = (data.markers || []).filter(function (m) { return m.kind !== 'site'; });
    if (lat != null && lon != null && !isNaN(lat) && !isNaN(lon)) {
      data.markers.unshift({
        kind: 'site',
        lat: parseFloat(lat),
        lon: parseFloat(lon),
        label: label || 'Registered site (live)',
        accuracy_m: accuracy != null ? parseFloat(accuracy) : null,
      });
      data.has_site = true;
    }
    entry.data = data;
    // keepView: the officer just placed the pin, so do not re-zoom under their finger.
    var drawData = opts && opts.keepView ? Object.assign({}, data, { keepView: true }) : data;
    if (entry.engine === 'gebeta') drawGebetaMarkers(entry, drawData);
    else if (entry.engine === 'google') drawGoogleMarkers(entry, drawData);
    else if (entry.engine === 'leaflet') drawLeafletMarkers(entry.map, entry.layer, drawData, entry.onSiteDrag);
    else if (entry.engine === 'manual') {
      var canvas = document.getElementById(mapKey);
      if (canvas) initManual(canvas, data, mapKey);
    }
  }

  function boot() {
    document.querySelectorAll('.collateral-map-canvas').forEach(function (canvas) {
      var data = readConfig(canvas);
      init(canvas, data, canvas.id);
    });
  }

  global.CollateralMap = {
    init: init,
    updateLiveSite: updateLiveSite,
    boot: boot,
    usingGebeta: useGebeta,
    usingGoogle: useGoogle,
    pushCoordsToForm: pushCoordsToForm,
  };

  document.addEventListener('DOMContentLoaded', boot);
  document.addEventListener('collateral:site-gps-updated', function (ev) {
    var d = ev.detail || {};
    if (d.mapId) updateLiveSite(d.mapId, d.lat, d.lon, d.accuracy, d.label, { keepView: !!d.keepView });
  });
})(window);
