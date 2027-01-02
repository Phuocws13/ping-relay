(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  function storageGet(storageName, key) {
    try { return window[storageName].getItem(key); } catch { return null; }
  }
  function storageSet(storageName, key, value) {
    try { window[storageName].setItem(key, value); } catch { /* Browser storage may be disabled. */ }
  }
  function storageRemove(storageName, key) {
    try { window[storageName].removeItem(key); } catch { /* Browser storage may be disabled. */ }
  }

  // Remove obsolete bearer tokens saved by older browser releases.
  storageRemove("sessionStorage", "pingrelay_dashboard_token");
  storageRemove("sessionStorage", "finetrack_dashboard_token");
  const THEME_KEY = "pingrelay_theme";
  let authenticated = false;
  let themePreference = storageGet("localStorage", THEME_KEY) || "system";
  let inactivityTimer = null;
  let configuredRefreshSeconds = null;
  let defaultMapZoom = 15;
  let currentStatus = null;
  let map = null;
  let mapLibraryPromise = null;
  const trackerMarkers = new Map();
  const trackerMarkerTimes = new Map();
  const geofenceLayers = new Map();
  let loadedGeofences = [];
  let geofenceDraftVertices = [];
  let geofenceDrawing = null;
  let geofenceCirclePickMode = false;
  let loadedGeofenceVisits = [];
  let loadedGeofenceEvents = [];
  let geofenceReportsTrackerId = "";
  let selectedTrackerId = storageGet("localStorage", "pingrelay_active_tracker") || "";
  let lastSelectedTrackerId = "";
  let searchMarker = null;
  let pinpointMode = false;
  let streetLayer = null;
  let satelliteLayer = null;
  let satelliteFallbackLayer = null;
  let activeBaseLayer = "street";
  let satelliteTileErrors = 0;
  let satelliteTileHasLoaded = false;
  let satelliteFallbackActive = false;
  let satelliteFallbackTileErrors = 0;
  let satelliteFallbackHasLoaded = false;
  let satelliteFallbackNoticeShown = false;
  let refreshTimer = null;
  let refreshInProgress = false;
  let connectionProbeInProgress = false;
  let toastTimer = null;
  let historyEntries = [];
  let historyTotalCount = 0;
  let historyCursor = -1;
  let historyLayer = null;
  let historyHeatLayer = null;
  let historyHeatmapEnabled = false;
  let historyHeatmapData = { cells: [], usable_reports: 0, excluded_low_quality_reports: 0, cell_size_meters: 120 };
  let historyCursorMarker = null;
  let historyPlaybackTimer = null;
  let historyFilterInitialized = false;
  let historyFilterRetention = null;
  let historyAppliedFrom = "";
  let historyAppliedTo = "";
  let lastHistoryResponse = { enabled: false, retention_days: 7, refresh_seconds: 30, entries: [], total_count: 0 };

  function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, (char) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    })[char]);
  }

  function showToast(message, kind = "", duration = 3500) {
    const toast = $("toast");
    toast.textContent = message;
    toast.className = `toast visible ${kind}`.trim();
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { toast.className = "toast"; }, duration);
  }

  async function copyTextToClipboard(value, successMessage) {
    if (!value) return;
    if (navigator.clipboard?.writeText) {
      await navigator.clipboard.writeText(value);
    } else {
      const temporary = document.createElement("textarea");
      temporary.value = value;
      temporary.setAttribute("readonly", "");
      temporary.style.position = "fixed";
      temporary.style.opacity = "0";
      document.body.appendChild(temporary);
      temporary.select();
      const copied = document.execCommand("copy");
      temporary.remove();
      if (!copied) throw new Error("Clipboard unavailable");
    }
    showToast(successMessage, "success");
  }

  function setConnection(online) {
    const brandMark = $("serviceBrandMark");
    if (!brandMark) return;
    const state = online ? "online" : "offline";
    brandMark.dataset.serviceStatus = state;
    brandMark.title = online ? "Ping-relay service online" : "Ping-relay service unreachable";
    brandMark.setAttribute("aria-label", brandMark.title);
  }

  function lockDashboard(message = "Sign in to access your private dashboard.", notifyServer = true) {
    const hadSession = authenticated;
    authenticated = false;
    clearTimeout(inactivityTimer);
    if (refreshTimer) clearInterval(refreshTimer);
    refreshTimer = null;
    configuredRefreshSeconds = null;
    if (hadSession && notifyServer) {
      fetch("/api/logout", { method: "POST", credentials: "same-origin", cache: "no-store" }).catch(() => {});
    }

    // Remove protected content and stop the map/polling when the dashboard is locked.
    const shell = $("appShell");
    shell.hidden = true;
    shell.inert = true;
    shell.setAttribute("aria-hidden", "true");

    // Reveal the password screen before cleanup so an unexpected cleanup error
    // can never leave the user with a blank page after locking the dashboard.
    $("unlockError").textContent = message;
    $("passwordInput").value = "";
    $("unlockOverlay").classList.remove("hidden");
    window.setTimeout(() => $("passwordInput").focus(), 0);

    setDrawerOpen(false, false);
    $("confirmOverlay").classList.add("hidden");
    $("settingsOverlay").classList.add("hidden");
    $("deviceName").textContent = "Private tracker";
    $("deviceSubtitle").textContent = "Sign in to view tracker status";
    $("mobilePeekTitle").textContent = "Tracker details";
    $("mobilePeekSummary").textContent = "Sign in to view the latest report";
    $("locationHeadline").textContent = "Private dashboard is locked";
    $("locationMessage").textContent = "Sign in to view the latest location report.";
    $("coordinatesBox").hidden = true;
    $("googleMapsLink").hidden = true;
    $("mapBottomCard").hidden = true;
    $("sendButton").disabled = true;
    $("lastReported").textContent = "Not available";
    $("reportAge").textContent = "—";
    $("reportSource").textContent = "—";
    $("lastChecked").textContent = "—";
    $("activityList").innerHTML = '<div class="empty-activity">Sign in to view recent activity.</div>';
    $("geofenceStatus").textContent = "Sign in to view geofences.";
    $("geofenceList").innerHTML = "";
    $("geofenceOverlay").classList.add("hidden");
    stopGeofenceDrawing(false);
    stopGeofenceCirclePick(false);
    $("geofenceCirclePickPanel").hidden = true;
    loadedGeofences = [];
    loadedGeofenceVisits = [];
    geofenceDraftVertices = [];
    geofenceVisitsTrackerId = "";
    geofenceLayers.clear();
    currentStatus = null;
    stopHistoryPlayback();
    historyEntries = [];
    historyTotalCount = 0;
    historyCursor = -1;
    historyFilterInitialized = false;
    historyFilterRetention = null;
    historyAppliedFrom = "";
    historyAppliedTo = "";
    lastHistoryResponse = { enabled: false, retention_days: 7, refresh_seconds: 30, entries: [], total_count: 0 };
    if (historyLayer && map) map.removeLayer(historyLayer);
    if (historyHeatLayer && map) map.removeLayer(historyHeatLayer);
    if (historyCursorMarker && map) map.removeLayer(historyCursorMarker);
    historyLayer = null;
    historyHeatLayer = null;
    historyHeatmapEnabled = false;
    historyHeatmapData = { cells: [], usable_reports: 0, excluded_low_quality_reports: 0, cell_size_meters: 120 };
    const heatmapButton = $("historyHeatmapToggle");
    if (heatmapButton) {
      heatmapButton.disabled = true;
      heatmapButton.textContent = "Show heatmap";
      heatmapButton.setAttribute("aria-pressed", "false");
    }
    const heatmapStatus = $("historyHeatmapStatus");
    if (heatmapStatus) heatmapStatus.textContent = "Sign in to view saved-report density.";
    historyCursorMarker = null;
    $("locationHistorySection").hidden = true;
    $("locationHistoryList").innerHTML = '<div class="empty-activity">Sign in to view location history.</div>';
    if (map) {
      try { map.remove(); } catch { /* A partially initialized map may already be removed. */ }
      map = null;
    }
    trackerMarkers.clear();
    trackerMarkerTimes.clear();
    geofenceLayers.clear();
    lastSelectedTrackerId = "";
    searchMarker = null;
    pinpointMode = false;
    streetLayer = null;
    satelliteLayer = null;
    satelliteFallbackLayer = null;
    activeBaseLayer = "street";
    satelliteTileErrors = 0;
    satelliteTileHasLoaded = false;
    satelliteFallbackActive = false;
    satelliteFallbackTileErrors = 0;
    satelliteFallbackHasLoaded = false;
    satelliteFallbackNoticeShown = false;
    closeMapLayersMenu();

  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    let response;
    try {
      response = await fetch(path, { ...options, headers, cache: "no-store", credentials: "same-origin" });
    } catch (error) {
      setConnection(false);
      throw error;
    }
    // Any HTTP response means the Ping-relay service is reachable, even when
    // an endpoint reports an application or provider error.
    setConnection(true);
    let payload;
    try { payload = await response.json(); } catch { payload = { ok: false, error: `HTTP ${response.status}` }; }
    if (response.status === 401) {
      lockDashboard("Your session expired. Sign in again.", false);
      throw new Error("Unauthorized");
    }
    if (!response.ok || payload.ok === false) {
      const error = new Error(payload.error || `Request failed (${response.status})`);
      error.status = response.status;
      error.retryAfter = payload.retry_after_seconds;
      throw error;
    }
    return payload;
  }

  async function probeServiceConnection() {
    if (!authenticated || connectionProbeInProgress) return;
    connectionProbeInProgress = true;
    try {
      // Verify the Pi directly; navigator.onLine alone cannot distinguish LAN access.
      await api("/api/status");
    } catch {
      // The API wrapper updates the brand mark from the actual fetch result.
    } finally {
      connectionProbeInProgress = false;
    }
  }

  function loadMapLibrary() {
    if (window.L) return Promise.resolve(true);
    if (mapLibraryPromise) return mapLibraryPromise;
    mapLibraryPromise = new Promise((resolve) => {
      const stylesheet = document.createElement("link");
      stylesheet.rel = "stylesheet";
      stylesheet.href = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.css";
      stylesheet.integrity = "sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=";
      stylesheet.crossOrigin = "anonymous";
      document.head.appendChild(stylesheet);

      const script = document.createElement("script");
      script.src = "https://unpkg.com/leaflet@1.9.4/dist/leaflet.js";
      script.integrity = "sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=";
      script.crossOrigin = "anonymous";
      script.onload = () => resolve(Boolean(window.L));
      script.onerror = () => { mapLibraryPromise = null; resolve(false); };
      document.head.appendChild(script);
    });
    return mapLibraryPromise;
  }

  function resetSatelliteTileState() {
    satelliteTileErrors = 0;
    satelliteTileHasLoaded = false;
    satelliteFallbackActive = false;
    satelliteFallbackTileErrors = 0;
    satelliteFallbackHasLoaded = false;
    satelliteFallbackNoticeShown = false;
  }

  function activateSatelliteFallback() {
    if (activeBaseLayer !== "satellite" || satelliteFallbackActive || !map || !satelliteFallbackLayer) return;
    satelliteFallbackActive = true;
    satelliteFallbackTileErrors = 0;
    satelliteFallbackHasLoaded = false;
    satelliteFallbackNoticeShown = false;
    if (satelliteLayer && map.hasLayer(satelliteLayer)) map.removeLayer(satelliteLayer);
    satelliteFallbackLayer.addTo(map);
    updateMapLayerSelection();
    showToast("Esri imagery is unavailable. Showing lower-detail Sentinel-2 backup imagery.", "", 6500);
  }

  function restoreStreetAfterSatelliteFailure() {
    if (activeBaseLayer !== "satellite" || !map || !streetLayer) return;
    if (satelliteLayer && map.hasLayer(satelliteLayer)) map.removeLayer(satelliteLayer);
    if (satelliteFallbackLayer && map.hasLayer(satelliteFallbackLayer)) map.removeLayer(satelliteFallbackLayer);
    if (!map.hasLayer(streetLayer)) streetLayer.addTo(map);
    activeBaseLayer = "street";
    updateMapLayerSelection();
    showToast("Satellite imagery providers are unavailable. Street map restored; switch back to Satellite to retry.", "error", 7000);
  }

  function initMap() {
    if (map || !authenticated) return;
    if (!window.L) {
      $("mapEmptyState").querySelector("strong").textContent = "Map library unavailable";
      $("mapEmptyState").querySelector("span").textContent = "Check your internet connection. Location details and the Google Maps link remain available.";
      return;
    }
    map = L.map("map", { zoomControl: false, preferCanvas: true, scrollWheelZoom: true }).setView([20, 0], 2);
    map.on("zoomend", updateCorridorMapWidths);
    map.on("zoomend", renderHistoryHeatmap);
    map.on("click", (event) => {
      if (geofenceCirclePickMode) {
        const latitude = Number(event.latlng.lat.toFixed(6));
        const longitude = Number(event.latlng.lng.toFixed(6));
        $("geofenceLatitudeInput").value = String(latitude);
        $("geofenceLongitudeInput").value = String(longitude);
        stopGeofenceCirclePick(true);
        map.flyTo([latitude, longitude], Math.max(map.getZoom(), defaultMapZoom), {
          animate: true,
          duration: 0.6
        });
        showToast("Circle center selected. Review the radius and settings, then save.", "success");
        return;
      }
      if (!pinpointMode || geofenceDrawing) return;
      pinpointMapLocation(event.latlng.lat, event.latlng.lng, "Dropped map pin");
    });
    renderGeofenceMap();
    streetLayer = L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    });
    satelliteLayer = L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Imagery/MapServer/tile/{z}/{y}/{x}", {
      maxZoom: 19,
      attribution: 'Source: Esri, Vantor, Earthstar Geographics, and the GIS User Community'
    });
    satelliteFallbackLayer = L.tileLayer.wms("https://tiles.maps.eox.at/map", {
      layers: "s2cloudless-2024_3857",
      styles: "",
      format: "image/jpeg",
      transparent: false,
      version: "1.1.1",
      maxZoom: 19,
      maxNativeZoom: 14,
      attribution: '<a href="https://cloudless.eox.at/">EOxCloudless</a> by EOX IT Services GmbH (Contains modified Copernicus Sentinel data 2024)'
    });
    satelliteLayer.on("tileload", () => {
      satelliteTileHasLoaded = true;
    });
    satelliteLayer.on("tileerror", () => {
      if (activeBaseLayer !== "satellite" || satelliteTileHasLoaded || satelliteFallbackActive) return;
      satelliteTileErrors += 1;
      if (satelliteTileErrors >= 3) activateSatelliteFallback();
    });
    satelliteFallbackLayer.on("tileload", () => {
      satelliteFallbackHasLoaded = true;
    });
    satelliteFallbackLayer.on("tileerror", () => {
      if (activeBaseLayer !== "satellite" || !satelliteFallbackActive
          || satelliteFallbackHasLoaded || satelliteFallbackNoticeShown) return;
      satelliteFallbackTileErrors += 1;
      if (satelliteFallbackTileErrors >= 3) {
        satelliteFallbackNoticeShown = true;
        restoreStreetAfterSatelliteFailure();
      }
    });
    streetLayer.addTo(map);
    activeBaseLayer = "street";
    $("mapLayersButton").disabled = false;
    updateMapLayerSelection();
    setTimeout(() => map && map.invalidateSize(), 100);
  }

  function updateMapLayerSelection() {
    document.querySelectorAll("[data-map-layer]").forEach((button) => {
      const selected = button.dataset.mapLayer === activeBaseLayer;
      button.classList.toggle("is-active", selected);
      button.setAttribute("aria-pressed", String(selected));
    });
    const button = $("mapLayersButton");
    if (button) {
      const label = activeBaseLayer === "satellite"
        ? (satelliteFallbackActive ? "Map layer: Satellite backup" : "Map layer: Satellite")
        : "Map layer: Street";
      button.title = label;
      button.setAttribute("aria-label", label + ". Choose map layer");
    }
  }

  function closeMapLayersMenu() {
    const menu = $("mapLayersMenu");
    const button = $("mapLayersButton");
    if (menu) menu.hidden = true;
    if (button) button.setAttribute("aria-expanded", "false");
  }

  function setMapLayer(name) {
    if (!map || !streetLayer || !satelliteLayer || !satelliteFallbackLayer
        || !["street", "satellite"].includes(name)) return;
    if (name === "satellite" && activeBaseLayer !== "satellite") resetSatelliteTileState();
    const nextLayer = name === "satellite"
      ? (satelliteFallbackActive ? satelliteFallbackLayer : satelliteLayer)
      : streetLayer;
    [streetLayer, satelliteLayer, satelliteFallbackLayer].forEach((layer) => {
      if (layer && layer !== nextLayer && map.hasLayer(layer)) map.removeLayer(layer);
    });
    if (!map.hasLayer(nextLayer)) nextLayer.addTo(map);
    activeBaseLayer = name;
    updateMapLayerSelection();
    closeMapLayersMenu();
  }

  function freshnessStyle(state) {
    if (state === "available") return ["fresh", "RECENT REPORT"];
    if (state === "stale") return ["stale", "STALE REPORT"];
    if (state === "unavailable") return ["error", "SOURCE OFFLINE"];
    if (state === "waiting") return ["neutral", "WAITING"];
    if (state === "test") return ["stale", "TEST REPORT"];
    return ["neutral", "NO DATA"];
  }

  function renderStatus(data) {
    const entries = syncTrackerSelector(data);
    currentStatus = data;
    const location = data.location || {};
    const report = location.report;
    $("deviceName").textContent = data.device_name || "Ping-relay";
    $("deviceSubtitle").textContent = report
      ? (location.state === "test" ? "Simulated TEST location · not real" : (location.state === "stale" ? "Last known location · stale" : "Latest location report available"))
      : (location.state === "unavailable" ? "Location source unavailable" : (location.message || "Waiting for first report"));
    $("lastChecked").textContent = data.checked_at ? new Date(data.checked_at).toLocaleString() : "—";
    defaultMapZoom = Number(data.map_zoom) || defaultMapZoom;
    const deviceStateClass = location.state === "unavailable"
      ? "status-offline"
      : report
        ? (location.state === "stale" ? "status-warning" : "status-online")
        : "status-idle";
    $("deviceDot").className = "status-dot " + deviceStateClass;

    const [style, pillText] = freshnessStyle(location.state);
    $("freshnessPill").className = "freshness-pill " + style;
    $("freshnessPill").textContent = pillText;

    if (report) {
      $("locationHeadline").textContent = location.state === "test" ? "Simulated test position" : (location.state === "stale" ? "Last known position" : "Latest reported position");
      $("locationMessage").textContent = location.message || "Latest report returned by the location source.";
      $("coordinatesBox").hidden = false;
      $("coordinatesText").textContent = report.coordinates;
      $("lastReported").textContent = report.last_reported_display;
      $("reportAge").textContent = report.age_text;
      $("reportSource").textContent = report.source;
      $("googleMapsLink").href = report.map_url;
      $("googleMapsLink").hidden = false;
      $("mapBottomCard").hidden = false;
      $("mapBottomCoordinates").textContent = report.coordinates;
      $("mapBottomAge").textContent = "Reported " + report.age_text;
      $("mapBottomLink").href = report.map_url;
      $("mapEmptyState").hidden = true;
      $("locateButton").disabled = false;
      $("sendButton").disabled = !location.can_send;
      $("sendButtonSub").textContent = location.can_send
        ? (location.state === "stale" ? "Send with a stale-location warning" : "Send " + data.device_name + " to " + data.recipient_count + " recipient(s)")
        : (location.blocked_reason || "Sending is blocked by settings");
    } else {
      $("locationHeadline").textContent = location.state === "unavailable"
        ? "Location source unavailable"
        : "Waiting for the first report";
      $("mapEmptyState").classList.toggle("state-unavailable", location.state === "unavailable");
      $("mapEmptyState").querySelector("strong").textContent = location.state === "unavailable"
        ? "Location source unavailable"
        : "Waiting for a location report";
      $("locationMessage").textContent = location.message || (location.state === "unavailable"
        ? "Ping-relay cannot read the configured location source. Check the provider and Pi logs."
        : "Ping-relay is ready and will display a position when the configured source provides its first report.");
      $("mapEmptyState").querySelector("span").textContent = location.state === "unavailable"
        ? "The source could not be read. Use Retry after checking the location provider."
        : "No location report has been received yet. Use Refresh to check the source again.";
      $("coordinatesBox").hidden = true;
      $("lastReported").textContent = "Not available";
      $("reportAge").textContent = "—";
      $("reportSource").textContent = "—";
      $("googleMapsLink").hidden = true;
      $("mapBottomCard").hidden = true;
      $("mapEmptyState").hidden = false;
      $("locateButton").disabled = true;
      $("sendButton").disabled = true;
      $("sendButtonSub").textContent = location.state === "unavailable"
        ? "Unavailable until the source recovers"
        : "Waiting for a real location";
    }
    renderTrackerMarkers(entries);

    const peekTitle = $("mobilePeekTitle");
    const peekSummary = $("mobilePeekSummary");
    if (report) {
      peekTitle.textContent = location.state === "stale" ? "Last known position" : (location.state === "test" ? "Test report" : "Latest location report");
      peekSummary.textContent = data.device_name + " · Reported " + report.age_text;
    } else {
      peekTitle.textContent = location.state === "unavailable" ? "Location source unavailable" : "Waiting for a report";
      peekSummary.textContent = data.device_name + " · " + (location.message || "Tap for tracker details and activity");
    }
  }


  function renderTrackerMarkers(entries) {
    if (!map) return;
    const visibleIds = new Set();
    entries.forEach((entry, index) => {
      const report = entry.location?.report;
      if (!report) return;
      visibleIds.add(entry.id);
      updateMapMarker(report, entry.location.state, entry.id, index);
    });
    for (const [trackerId, layer] of trackerMarkers.entries()) {
      if (!visibleIds.has(trackerId)) {
        map.removeLayer(layer);
        trackerMarkers.delete(trackerId);
        trackerMarkerTimes.delete(trackerId);
      }
    }
  }

  function updateMapMarker(report, state = "available", trackerId = "default", colorIndex = 0) {
    if (!map) return;
    const latLng = [report.latitude, report.longitude];
    const safeColorIndex = Math.abs(Number(colorIndex) || 0) % 6;
    const colorClass = "tracker-color-" + safeColorIndex;
    const statusClass = state === "stale" ? "stale" : state === "test" ? "test" : "";
    const activeClass = trackerId === selectedTrackerId ? "is-active" : "is-secondary";
    const icon = L.divIcon({
      className: "custom-tracker-marker",
      html: '<div class="tracker-pin ' + colorClass + " " + statusClass + " " + activeClass + '"><span class="pin-pulse"></span></div>',
      iconSize: [40, 48],
      iconAnchor: [20, 42]
    });
    const title = report.device_name || trackerId;
    const popup = "<strong>" + escapeHtml(title) + "</strong><br>"
      + escapeHtml(report.coordinates) + "<br><small>"
      + escapeHtml(report.last_reported_display) + "</small>";
    let layer = trackerMarkers.get(trackerId);
    if (!layer) {
      layer = L.marker(latLng, { icon, keyboard: true, title: title + " last reported location" }).addTo(map);
      layer.bindPopup(popup);
      trackerMarkers.set(trackerId, layer);
    } else {
      layer.setLatLng(latLng);
      layer.setPopupContent(popup);
      layer.setIcon(icon);
    }

    const isSelected = trackerId === selectedTrackerId;
    const changedSelection = isSelected && lastSelectedTrackerId !== trackerId;
    const changedReport = isSelected && trackerMarkerTimes.get(trackerId) !== report.last_reported_at;
    if (isSelected && (changedSelection || changedReport)) {
      if (changedSelection || !lastSelectedTrackerId) {
        map.setView(latLng, defaultMapZoom, { animate: false });
      } else {
        map.flyTo(latLng, Math.max(map.getZoom(), defaultMapZoom), { animate: true, duration: 0.8 });
      }
      lastSelectedTrackerId = trackerId;
    }
    trackerMarkerTimes.set(trackerId, report.last_reported_at);
  }


  function googleMapsSearchUrl(query) {
    return "https://www.google.com/maps/search/?api=1&query=" + encodeURIComponent(query);
  }

  function googleMapsDirectionsUrl(origin, destination) {
    const originLatitude = Number(origin?.latitude);
    const originLongitude = Number(origin?.longitude);
    const destinationLatitude = Number(destination?.latitude);
    const destinationLongitude = Number(destination?.longitude);
    const valid = (latitude, longitude) => Number.isFinite(latitude) && Number.isFinite(longitude)
      && latitude >= -90 && latitude <= 90 && longitude >= -180 && longitude <= 180;
    if (!valid(originLatitude, originLongitude) || !valid(destinationLatitude, destinationLongitude)) return "";
    const parameters = new URLSearchParams({
      api: "1",
      origin: originLatitude.toFixed(6) + "," + originLongitude.toFixed(6),
      destination: destinationLatitude.toFixed(6) + "," + destinationLongitude.toFixed(6)
    });
    return "https://www.google.com/maps/dir/?" + parameters.toString();
  }

  function setPinpointMode(enabled) {
    if (enabled && (geofenceDrawing || geofenceCirclePickMode)) {
      showToast("Finish the active geofence map action before dropping a separate pin.", "error");
      return;
    }
    pinpointMode = Boolean(enabled);
    const button = $("mapPinButton");
    button.classList.toggle("is-active", pinpointMode);
    button.setAttribute("aria-pressed", String(pinpointMode));
    button.title = pinpointMode ? "Click the map to drop a pin" : "Drop a pin on the map";
    button.setAttribute("aria-label", button.title);
    if (map) map.getContainer().style.cursor = pinpointMode ? "crosshair" : "";
    if (pinpointMode) showToast("Pinpoint mode: click a place on the map to drop a separate pin.");
  }

  function pinpointMapLocation(latitude, longitude, label = "Map pinpoint") {
    if (!map || !window.L) {
      showToast("The map is not ready yet. Try again after it loads.", "error");
      return;
    }
    const lat = Number(latitude);
    const lng = Number(longitude);
    if (!Number.isFinite(lat) || !Number.isFinite(lng) || lat < -90 || lat > 90 || lng < -180 || lng > 180) {
      showToast("Those coordinates are outside the valid latitude/longitude range.", "error");
      return;
    }
    if (searchMarker) map.removeLayer(searchMarker);
    const coordinates = lat.toFixed(6) + ", " + lng.toFixed(6);
    const googleUrl = googleMapsSearchUrl(coordinates);
    searchMarker = L.circleMarker([lat, lng], {
      radius: 9, color: "#7c3aed", weight: 3, fillColor: "#ffffff", fillOpacity: 1
    }).addTo(map);
    searchMarker.bindPopup(
      "<strong>" + escapeHtml(label) + "</strong><br>"
      + "<span>" + coordinates + "</span><br>"
      + '<a href="' + escapeHtml(googleUrl) + '" target="_blank" rel="noopener noreferrer">Open this pin in Google Maps</a>'
    ).openPopup();
    map.flyTo([lat, lng], Math.max(map.getZoom(), 15), { animate: true, duration: 0.7 });
    $("mapSearchInput").value = coordinates;
    setPinpointMode(false);
    showToast("Temporary map pin placed. It does not change the tracker's location.");
  }

  function searchMapCoordinates(value) {
    const query = String(value || "").trim();
    if (!query || query.length > 240) {
      showToast("Enter a place name, address, or latitude/longitude coordinates.", "error");
      return;
    }
    const match = query.match(/^([+-]?(?:\d+(?:\.\d*)?|\.\d+))\s*,\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+))$/);
    if (match) {
      pinpointMapLocation(Number(match[1]), Number(match[2]), "Coordinate pinpoint");
      return;
    }
    // Google Maps search URLs accept place names and addresses without a Maps API key.
    window.open(googleMapsSearchUrl(query), "_blank", "noopener,noreferrer");
    showToast("Opened Google Maps search. Select a result there to view its place pin.");
  }

  function updateMapSearchPlaceholder() {
    const input = $("mapSearchInput");
    if (!input) return;
    const compact = window.matchMedia("(max-width: 480px)").matches;
    input.placeholder = compact ? "Search" : "Search places or coordinates";
  }

  function dateInputValue(date) {
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, "0");
    const day = String(date.getDate()).padStart(2, "0");
    return year + "-" + month + "-" + day;
  }

  function piCalendarToday() {
    const serverTime = currentStatus?.server_time;
    const match = typeof serverTime === "string" ? serverTime.match(/^([0-9]{4}-[0-9]{2}-[0-9]{2})/) : null;
    return match ? match[1] : dateInputValue(new Date());
  }

  function shiftIsoDate(value, offset) {
    const [year, month, day] = value.split("-").map(Number);
    const shifted = new Date(Date.UTC(year, month - 1, day + offset));
    return shifted.toISOString().slice(0, 10);
  }

  function initializeHistoryDates(retentionDays, defaultFrom = null, defaultTo = null) {
    const retention = Math.max(1, Math.min(14, Number(retentionDays) || 7));
    if (historyFilterInitialized && historyFilterRetention === retention) return;
    const today = piCalendarToday();
    $("historyFromInput").value = defaultFrom || shiftIsoDate(today, 1 - retention);
    $("historyToInput").value = defaultTo || today;
    historyAppliedFrom = $("historyFromInput").value;
    historyAppliedTo = $("historyToInput").value;
    historyFilterInitialized = true;
    historyFilterRetention = retention;
  }

  function historyRequestUrl() {
    const params = new URLSearchParams();
    if (selectedTrackerId) params.set("tracker_id", selectedTrackerId);
    if (historyAppliedFrom) params.set("from", historyAppliedFrom);
    if (historyAppliedTo) params.set("to", historyAppliedTo);
    const query = params.toString();
    return "/api/location-history" + (query ? "?" + query : "");
  }

  function settingsRequestUrl() {
    return "/api/settings" + (selectedTrackerId ? "?tracker_id=" + encodeURIComponent(selectedTrackerId) : "");
  }

  function syncTrackerSelector(data) {
    const entries = Array.isArray(data.trackers) ? data.trackers : [];
    const selector = $("trackerSelector");
    const switcher = $("trackerSwitcher");
    const enabled = entries.filter((entry) => entry && entry.enabled !== false && entry.id);
    switcher.hidden = enabled.length <= 1;
    selector.replaceChildren();
    for (const entry of enabled) {
      const option = document.createElement("option");
      option.value = String(entry.id);
      const typeLabels = { apple_airtag: "Apple AirTag", ugreen_finetrack: "UGREEN FineTrack", find_my_accessory: "Find My accessory", unknown: "Unknown tracker" };
      const typeLabel = typeLabels[entry.device_type] || typeLabels.unknown;
      option.textContent = String(entry.name || entry.id) + " · " + typeLabel;
      selector.appendChild(option);
    }
    const storedAvailable = enabled.some((entry) => entry.id === selectedTrackerId);
    if (!storedAvailable) selectedTrackerId = data.active_tracker_id || enabled[0]?.id || "";
    const active = enabled.find((entry) => entry.id === selectedTrackerId)
      || enabled.find((entry) => entry.id === data.active_tracker_id)
      || enabled[0];
    if (active) {
      selectedTrackerId = active.id;
      selector.value = selectedTrackerId;
      data.active_tracker_id = active.id;
      data.device_name = active.name;
      data.location = active.location || {};
    }
    if (selectedTrackerId) storageSet("localStorage", "pingrelay_active_tracker", selectedTrackerId);
    return enabled;
  }

  function changeSelectedTracker(nextId) {
    if (!nextId || nextId === selectedTrackerId) return;
    selectedTrackerId = nextId;
    storageSet("localStorage", "pingrelay_active_tracker", selectedTrackerId);
    stopHistoryPlayback();
    historyEntries = [];
    historyTotalCount = 0;
    historyCursor = -1;
    historyFilterInitialized = false;
    historyFilterRetention = null;
    historyAppliedFrom = "";
    historyAppliedTo = "";
    $("historyFromInput").value = "";
    $("historyToInput").value = "";
    lastHistoryResponse = { enabled: false, retention_days: 7, refresh_seconds: 30, entries: [], total_count: 0 };
    refreshDashboard(true, false);
  }

  function stopHistoryPlayback() {
    if (historyPlaybackTimer !== null) {
      window.clearInterval(historyPlaybackTimer);
      historyPlaybackTimer = null;
    }
    const button = $("historyPlayButton");
    if (button) {
      button.textContent = "Play";
      button.setAttribute("aria-pressed", "false");
      button.title = "Play recorded reports in time order";
    }
  }

  function setHistoryCursor(index, panToPoint = false) {
    if (!historyEntries.length) return;
    historyCursor = Math.max(0, Math.min(historyEntries.length - 1, Number(index) || 0));
    const entry = historyEntries[historyCursor];
    $("historyTimelineInput").max = String(Math.max(0, historyEntries.length - 1));
    $("historyTimelineInput").value = String(historyCursor);
    $("historyTimelineLabel").textContent = entry.reported_display || new Date(entry.last_reported_at).toLocaleString();

    if (map && window.L) {
      const position = [Number(entry.latitude), Number(entry.longitude)];
      if (!historyCursorMarker) {
        historyCursorMarker = L.circleMarker(position, {
          radius: 8, color: "#ffffff", weight: 3, fillColor: "#2563eb",
          fillOpacity: 1, className: "history-cursor-marker"
        }).addTo(map);
      } else {
        historyCursorMarker.setLatLng(position);
      }
      historyCursorMarker.bringToFront();
      if (panToPoint) {
        map.flyTo(position, Math.max(map.getZoom(), Math.min(defaultMapZoom, 16)), {
          animate: true, duration: 0.48
        });
      }
    }

    $("locationHistoryList").querySelectorAll("[data-history-index]").forEach((item) => {
      item.classList.toggle("is-selected", Number(item.dataset.historyIndex) === historyCursor);
    });
  }

  function drawHistoryRoute(fitBounds = false) {
    if (!map || !window.L) return;
    if (historyLayer) map.removeLayer(historyLayer);
    historyLayer = null;
    const points = historyEntries.map((entry) => [Number(entry.latitude), Number(entry.longitude)]);
    if (!points.length) {
      if (historyCursorMarker) map.removeLayer(historyCursorMarker);
      historyCursorMarker = null;
      return;
    }

    historyLayer = L.layerGroup().addTo(map);
    const dark = document.documentElement.dataset.theme === "dark";
    const routeColor = dark ? "#8ab4ff" : "#2563eb";
    if (points.length > 1) {
      L.polyline(points, {
        color: routeColor, weight: 4, opacity: 0.82,
        lineCap: "round", lineJoin: "round",
        className: "history-route-line"
      }).addTo(historyLayer);
    }
    L.circleMarker(points[0], {
      radius: 5, color: "#ffffff", weight: 2, fillColor: "#16a34a",
      fillOpacity: 1
    }).bindTooltip("First report in this range").addTo(historyLayer);
    if (points.length > 1) {
      L.circleMarker(points[points.length - 1], {
        radius: 5, color: "#ffffff", weight: 2, fillColor: "#2563eb",
        fillOpacity: 1
      }).bindTooltip("Latest report in this range").addTo(historyLayer);
    }
    if (historyCursor < 0 || historyCursor >= points.length) historyCursor = points.length - 1;
    setHistoryCursor(historyCursor, false);

    if (fitBounds) {
      if (points.length > 1) {
        map.fitBounds(L.latLngBounds(points).pad(0.14), {
          maxZoom: defaultMapZoom, animate: true, duration: 0.55
        });
      } else {
        map.setView(points[0], defaultMapZoom, { animate: true, duration: 0.45 });
      }
    }
  }

  function renderHistoryHeatmap() {
    const button = $("historyHeatmapToggle");
    const status = $("historyHeatmapStatus");
    if (!button || !status) return;

    const cells = Array.isArray(historyHeatmapData?.cells) ? historyHeatmapData.cells : [];
    const usable = Number(historyHeatmapData?.usable_reports) || 0;
    const excluded = Number(historyHeatmapData?.excluded_low_quality_reports) || 0;
    const cellSize = Number(historyHeatmapData?.cell_size_meters) || 120;
    if (!cells.length) historyHeatmapEnabled = false;

    button.disabled = cells.length === 0;
    button.textContent = historyHeatmapEnabled ? "Hide heatmap" : "Show heatmap";
    button.setAttribute("aria-pressed", String(historyHeatmapEnabled));
    status.textContent = cells.length
      ? usable.toLocaleString() + " quality-filtered report(s) · " + cells.length.toLocaleString()
        + " density cell(s) · approx. " + Math.round(cellSize).toLocaleString() + " m grid"
        + (excluded ? " · " + excluded.toLocaleString() + " low-confidence report(s) excluded" : "")
      : "No quality-filtered reports are available in this date range.";

    if (historyHeatLayer && map) map.removeLayer(historyHeatLayer);
    historyHeatLayer = null;
    if (!historyHeatmapEnabled || !map || !window.L || !cells.length) return;

    const maximum = Math.max(1, ...cells.map((cell) => Number(cell.report_count) || 0));
    const layer = L.layerGroup();
    cells.forEach((cell) => {
      const latitude = Number(cell.latitude);
      const longitude = Number(cell.longitude);
      const count = Number(cell.report_count);
      if (!Number.isFinite(latitude) || !Number.isFinite(longitude)
          || !Number.isInteger(count) || count < 1
          || latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180) return;
      const strength = Math.log1p(count) / Math.log1p(maximum);
      const color = strength >= 0.78 ? "#ef4444"
        : strength >= 0.56 ? "#f97316"
          : strength >= 0.34 ? "#eab308" : "#2563eb";
      const metersPerPixel = 156543.03392
        * Math.max(0.01, Math.cos(latitude * Math.PI / 180))
        / Math.pow(2, map.getZoom());
      const radius = Math.max(4, Math.min(28, cellSize / (2 * metersPerPixel)));
      L.circleMarker([latitude, longitude], {
        radius,
        stroke: false,
        fillColor: color,
        fillOpacity: 0.22 + strength * 0.42,
        interactive: true,
        className: "history-heat-cell"
      }).bindTooltip(count.toLocaleString() + " recorded report(s) in this area", {
        direction: "top",
        opacity: 0.95
      }).addTo(layer);
    });
    historyHeatLayer = layer.addTo(map);
    if (historyCursorMarker) historyCursorMarker.bringToFront();
  }

  function formatInsightMinutes(value) {
    const total = Math.max(0, Math.round(Number(value) || 0));
    const hours = Math.floor(total / 60);
    const minutes = total % 60;
    if (hours && minutes) return hours + "h " + minutes + "m";
    if (hours) return hours + "h";
    return minutes + "m";
  }

  function formatInsightTimestamp(value) {
    if (!value) return "Unknown time";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? "Unknown time" : parsed.toLocaleString();
  }

  function renderLocationInsights(insights) {
    const panel = $("historyInsights");
    if (!panel) return;
    const summary = insights && insights.summary ? insights.summary : null;
    if (!summary || Number(summary.usable_reports) < 2) {
      panel.hidden = true;
      $("historyStopsList").innerHTML = "";
      $("historyTripsList").innerHTML = "";
      return;
    }

    panel.hidden = false;
    const stops = Array.isArray(insights.stops) ? insights.stops : [];
    const trips = Array.isArray(insights.trips) ? insights.trips : [];
    const thresholds = insights.thresholds || {};
    $("historyInsightReports").textContent = Number(summary.usable_reports || 0).toLocaleString();
    $("historyInsightStops").textContent = Number(summary.detected_stops || 0).toLocaleString();
    $("historyInsightTrips").textContent = Number(summary.detected_trips || 0).toLocaleString();
    $("historyInsightDistance").textContent = Number(summary.estimated_straight_line_km || 0).toFixed(1) + " km";
    const gapText = Number(summary.unobserved_gap_count || 0) + " gap(s) over "
      + Math.round(Number(thresholds.maximum_connected_gap_minutes || 120)) + " minutes were left unconnected.";
    const qualityText = Number(summary.excluded_low_quality_reports || 0)
      + " low-confidence report(s) excluded from insights.";
    $("historyInsightNote").textContent = "Estimated from observed reports only. "
      + gapText + " " + qualityText
      + " Stops are proximity patterns, not proof of continuous presence; distance is straight-line between sightings, not a GPS route. Google Maps directions are suggestions, not recorded tracker paths.";

    $("historyStopsList").innerHTML = stops.length ? stops.slice(0, 12).map((stop, index) => {
      const start = escapeHtml(formatInsightTimestamp(stop.start_at));
      const end = escapeHtml(formatInsightTimestamp(stop.end_at));
      const latitude = Number(stop.latitude);
      const longitude = Number(stop.longitude);
      const coordinates = Number.isFinite(latitude) && Number.isFinite(longitude)
        ? latitude.toFixed(5) + ", " + longitude.toFixed(5) : "Coordinates unavailable";
      const mapUrl = Number.isFinite(latitude) && Number.isFinite(longitude)
        && latitude >= -90 && latitude <= 90 && longitude >= -180 && longitude <= 180
        ? googleMapsSearchUrl(latitude.toFixed(6) + "," + longitude.toFixed(6)) : "";
      return '<div class="history-insight-item"><strong>Stop ' + (index + 1) + '</strong>'
        + '<span>' + start + ' → ' + end + '</span>'
        + '<small>Observed window ' + escapeHtml(formatInsightMinutes(stop.observed_window_minutes))
        + ' · ' + Number(stop.report_count || 0) + ' report(s) · ' + escapeHtml(coordinates) + '</small>'
        + (mapUrl ? '<a class="history-insight-map-link" href="' + escapeHtml(mapUrl)
          + '" target="_blank" rel="noopener noreferrer">Open stop in Google Maps</a>' : "") + '</div>';
    }).join("") : '<p class="history-insight-empty">No stop pattern met the current detection thresholds.</p>';

    $("historyTripsList").innerHTML = trips.length ? trips.slice(0, 12).map((trip) => {
      const start = escapeHtml(formatInsightTimestamp(trip.start_at));
      const end = escapeHtml(formatInsightTimestamp(trip.end_at));
      const origin = stops[Number(trip.from_stop) - 1];
      const destination = stops[Number(trip.to_stop) - 1];
      const directionsUrl = origin && destination ? googleMapsDirectionsUrl(origin, destination) : "";
      return '<div class="history-insight-item"><strong>Stop ' + Number(trip.from_stop)
        + ' → Stop ' + Number(trip.to_stop) + '</strong>'
        + '<span>' + start + ' → ' + end + '</span>'
        + '<small>About ' + Number(trip.distance_km || 0).toFixed(2) + ' km straight-line · '
        + escapeHtml(formatInsightMinutes(trip.observed_window_minutes)) + ' observed window · '
        + Number(trip.report_count || 0) + ' report(s)</small>'
        + (directionsUrl ? '<a class="history-insight-map-link" href="' + escapeHtml(directionsUrl)
          + '" target="_blank" rel="noopener noreferrer">Get suggested directions in Google Maps</a>' : "")
        + '</div>';
    }).join("") : '<p class="history-insight-empty">No trip could be estimated between detected stops without crossing a long report gap.</p>';
  }

  function renderLocationHistory(data, options = {}) {
    const section = $("locationHistorySection");
    const entries = Array.isArray(data.entries) ? data.entries : [];
    const previousSelection = historyEntries[historyCursor]?.last_reported_at;
    const unchanged = entries.length === historyEntries.length
      && entries.every((entry, index) =>
        entry.last_reported_at === historyEntries[index]?.last_reported_at
        && Number(entry.latitude) === Number(historyEntries[index]?.latitude)
        && Number(entry.longitude) === Number(historyEntries[index]?.longitude));
    if (!unchanged) stopHistoryPlayback();

    historyEntries = entries;
    historyHeatmapData = data.heatmap && typeof data.heatmap === "object"
      ? data.heatmap
      : { cells: [], usable_reports: 0, excluded_low_quality_reports: 0, cell_size_meters: 120 };
    historyTotalCount = Number(data.total_count) || entries.length;
    lastHistoryResponse = { ...data, entries };
    initializeHistoryDates(data.retention_days, data.from, data.to);

    section.hidden = !data.enabled && entries.length === 0;
    $("locationHistoryStatus").textContent = data.enabled
      ? "Background collection on · checks every " + (data.refresh_seconds || 30) + "s · deletes after " + data.retention_days + " day(s)"
      : (entries.length ? "Collection is off. Saved reports remain until expiry or you clear them." : "History is disabled.");
    $("clearLocationHistory").hidden = entries.length === 0;

    const summary = historyTotalCount > entries.length
      ? "Showing latest " + entries.length.toLocaleString() + " of " + historyTotalCount.toLocaleString() + " matching reports"
      : historyTotalCount.toLocaleString() + " report(s) in this date range";
    $("historyRouteStats").textContent = entries.length > 30 ? summary + " · latest 30 listed below" : summary;
    renderLocationInsights(data.insights);
    $("historyExportActions").hidden = entries.length === 0;
    $("historyPlayback").hidden = entries.length < 2;
    $("historyTimelineInput").disabled = entries.length < 2;

    if (!entries.length) {
      $("locationHistoryList").innerHTML = '<div class="empty-activity">No reports in this date range. Try widening the dates or check whether the tracker has reported.</div>';
      historyCursor = -1;
      stopHistoryPlayback();
      drawHistoryRoute(false);
      renderHistoryHeatmap();
      return;
    }

    if (!unchanged) {
      const visible = entries.slice(-30).reverse();
      $("locationHistoryList").innerHTML = visible.map((entry) => {
        const index = entries.indexOf(entry);
        const coordinates = escapeHtml(entry.coordinates || "");
        const timestamp = escapeHtml(entry.reported_display || entry.last_reported_at || "");
        const quality = [];
        const accuracy = Number(entry.accuracy_meters);
        if (entry.accuracy_meters !== null && entry.accuracy_meters !== undefined && Number.isFinite(accuracy)) {
          quality.push("±" + Math.round(accuracy) + " m");
        }
        const samples = Number(entry.sample_count);
        if (Number.isInteger(samples) && samples > 1) quality.push(samples.toLocaleString() + " sightings");
        if (entry.is_inaccurate === true) quality.push("Low confidence");
        if (entry.is_old === true) quality.push("Old report");
        if (entry.location_finished === false) quality.push("Fix not settled");
        const batteryLabels = { 1: "Battery good", 2: "Battery medium", 3: "Battery low", 4: "Battery critical" };
        if (batteryLabels[Number(entry.battery_status)]) quality.push(batteryLabels[Number(entry.battery_status)]);
        const qualityLine = quality.length
          ? '<small class="history-point-meta">' + escapeHtml(quality.join(" · ")) + '</small>' : "";
        return '<button type="button" class="history-point" data-history-index="' + index
          + '" aria-label="View report ' + (index + 1) + ': ' + coordinates + ', ' + timestamp + '">'
          + '<span class="history-point-dot" aria-hidden="true"></span>'
          + '<span class="history-point-copy"><strong>' + timestamp + '</strong><small>' + coordinates + '</small>' + qualityLine + '</span>'
          + '<span class="history-point-action">View</span></button>';
      }).join("");
      const priorIndex = previousSelection
        ? entries.findIndex((entry) => entry.last_reported_at === previousSelection)
        : -1;
      historyCursor = priorIndex >= 0 ? priorIndex : entries.length - 1;
      $("historyTimelineInput").max = String(Math.max(0, entries.length - 1));
      setHistoryCursor(historyCursor, false);
      drawHistoryRoute(Boolean(options.fitBounds));
    } else {
      $("historyTimelineInput").max = String(Math.max(0, entries.length - 1));
      if (historyCursor < 0) historyCursor = entries.length - 1;
      setHistoryCursor(historyCursor, false);
    }
    renderHistoryHeatmap();
  }

  async function reloadLocationHistory(fitBounds = false) {
    const data = await api(historyRequestUrl());
    renderLocationHistory(data, { fitBounds });
  }

  async function downloadHistoryExport(format) {
    if (!["csv", "gpx"].includes(format)) return;
    if ($("historyFromInput").value !== historyAppliedFrom
        || $("historyToInput").value !== historyAppliedTo) {
      showToast("Apply the selected date range before exporting.", "error");
      return;
    }
    const button = format === "csv" ? $("exportHistoryCsv") : $("exportHistoryGpx");
    const originalText = button.textContent;
    button.disabled = true;
    button.textContent = "Preparing…";
    try {
      const params = new URLSearchParams();
      params.set("format", format);
      if (selectedTrackerId) params.set("tracker_id", selectedTrackerId);
      if (historyAppliedFrom) params.set("from", historyAppliedFrom);
      if (historyAppliedTo) params.set("to", historyAppliedTo);
      const response = await fetch("/api/location-history/export?" + params.toString(), {
        credentials: "same-origin",
        cache: "no-store"
      });
      if (response.status === 401) {
        lockDashboard("Your session expired. Sign in again.", false);
        throw new Error("Your session expired. Sign in again.");
      }
      if (!response.ok) {
        let message = "History export failed (" + response.status + ")";
        try {
          const payload = await response.json();
          if (payload.error) message = payload.error;
        } catch { /* The server may return a plain HTTP error. */ }
        throw new Error(message);
      }
      const blob = await response.blob();
      const disposition = response.headers.get("Content-Disposition") || "";
      const nameMatch = disposition.match(/filename="([A-Za-z0-9._-]+)"/);
      const filename = nameMatch ? nameMatch[1] : "pingrelay-history." + format;
      const objectUrl = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = objectUrl;
      link.download = filename;
      link.hidden = true;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1500);
      showToast(format.toUpperCase() + " history export prepared.", "success");
    } catch (error) {
      if (!String(error.message).includes("session expired")) {
        showToast(error.message || "History export failed.", "error");
      }
    } finally {
      button.disabled = false;
      button.textContent = originalText;
    }
  }

  function toggleHistoryPlayback() {
    if (historyEntries.length < 2) return;
    if (historyPlaybackTimer !== null) {
      stopHistoryPlayback();
      return;
    }
    let next = historyCursor >= historyEntries.length - 1 ? 0 : Math.max(0, historyCursor);
    setHistoryCursor(next, false);
    const button = $("historyPlayButton");
    button.textContent = "Pause";
    button.setAttribute("aria-pressed", "true");
    button.title = "Pause report playback";
    historyPlaybackTimer = window.setInterval(() => {
      if (next >= historyEntries.length - 1) {
        stopHistoryPlayback();
        return;
      }
      next += 1;
      setHistoryCursor(next, false);
    }, 850);
  }
  function renderHistory(events) {
    const list = $("activityList");
    if (!events || !events.length) {
      list.innerHTML = '<div class="empty-activity">No activity yet. Send actions will appear here.</div>';
      return;
    }
    list.innerHTML = events.map((event) => {
      const kind = event.kind === "success" ? "" : event.kind === "warning" ? "warning" : "error";
      const icon = event.kind === "success"
        ? '<svg viewBox="0 0 24 24"><path d="m5 12 4 4L19 6"/></svg>'
        : event.kind === "warning"
          ? '<svg viewBox="0 0 24 24"><path d="M12 3 2.8 20h18.4L12 3Z"/><path d="M12 9v4m0 3h.01"/></svg>'
          : '<svg viewBox="0 0 24 24"><path d="m7 7 10 10M17 7 7 17"/></svg>';
      const date = event.timestamp ? new Date(event.timestamp).toLocaleString() : "";
      return `<div class="activity-item"><div class="activity-icon ${kind}">${icon}</div><div class="activity-copy"><strong>${escapeHtml(event.title || "Activity")}</strong><span>${escapeHtml(event.detail || "")} · ${escapeHtml(date)}</span></div></div>`;
    }).join("");
  }

  function geofenceRequestUrl() {
    const params = new URLSearchParams();
    if (selectedTrackerId) params.set("tracker_id", selectedTrackerId);
    return "/api/geofences" + (params.toString() ? "?" + params.toString() : "");
  }

  function formatVisitDuration(minutes) {
    const total = Math.max(0, Math.round(Number(minutes) || 0));
    const hours = Math.floor(total / 60);
    const remainder = total % 60;
    if (hours && remainder) return hours + "h " + remainder + "m";
    if (hours) return hours + "h";
    return remainder + "m";
  }

  function formatVisitTime(value) {
    if (!value) return "Unknown";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? "Unknown" : parsed.toLocaleString();
  }

  function corridorDisplayWeight(zone) {
    if (!map || !Array.isArray(zone.path) || !zone.path.length) return 4;
    const meanLatitude = zone.path.reduce((sum, point) => sum + Number(point.latitude), 0) / zone.path.length;
    const latitudeScale = Math.max(0.01, Math.cos(meanLatitude * Math.PI / 180));
    const metersPerPixel = 156543.03392 * latitudeScale / Math.pow(2, map.getZoom());
    return Math.max(4, Math.min(160, Number(zone.width_meters) / Math.max(metersPerPixel, 0.01)));
  }

  function updateCorridorMapWidths() {
    if (!map) return;
    loadedGeofences.forEach((zone) => {
      if (zone.type !== "corridor") return;
      const layer = geofenceLayers.get(zone.id);
      if (layer) layer.setStyle({ weight: corridorDisplayWeight(zone) });
    });
  }

  function focusGeofenceOnMap(zoneId) {
    const zone = loadedGeofences.find((item) => item.id === zoneId);
    const layer = geofenceLayers.get(zoneId);
    if (!map || !zone || !layer || typeof layer.getBounds !== "function") {
      showToast("This zone is not available on the map yet. Refresh geofences and try again.", "error");
      return;
    }
    const bounds = layer.getBounds();
    if (!bounds || !bounds.isValid()) {
      showToast("This zone does not have valid map boundaries.", "error");
      return;
    }

    const focus = () => {
      if (!map || geofenceLayers.get(zoneId) !== layer) return;
      map.flyToBounds(bounds.pad(0.18), {
        padding: [40, 40],
        maxZoom: 16,
        duration: 0.75
      });
      window.setTimeout(() => {
        if (map && geofenceLayers.get(zoneId) === layer) layer.openPopup();
      }, 850);
    };

    // On narrow screens the navigation drawer covers the map, so close it first.
    if (window.matchMedia("(max-width: 700px)").matches) {
      setDrawerOpen(false, false);
      window.setTimeout(focus, 320);
    } else {
      focus();
    }
  }

  function renderGeofenceMap() {
    if (!map || !window.L) return;
    for (const layer of geofenceLayers.values()) map.removeLayer(layer);
    geofenceLayers.clear();
    loadedGeofences.forEach((zone) => {
      let layer = null;
      if (zone.type === "circle" && zone.center) {
        layer = L.circle(
          [Number(zone.center.latitude), Number(zone.center.longitude)],
          {
            radius: Number(zone.radius_meters),
            color: "#2563eb",
            weight: 2,
            opacity: 0.9,
            fillColor: "#3b82f6",
            fillOpacity: 0.08
          }
        );
      } else if (zone.type === "polygon" && Array.isArray(zone.vertices)) {
        layer = L.polygon(
          zone.vertices.map((point) => [Number(point.latitude), Number(point.longitude)]),
          { color: "#2563eb", weight: 2, opacity: 0.9, fillColor: "#3b82f6", fillOpacity: 0.08 }
        );
      } else if (zone.type === "corridor" && Array.isArray(zone.path)) {
        layer = L.polyline(
          zone.path.map((point) => [Number(point.latitude), Number(point.longitude)]),
          { color: "#0f766e", weight: corridorDisplayWeight(zone), opacity: 0.24, lineCap: "round", lineJoin: "round" }
        );
      }
      if (!layer) return;
      const state = zone.current_state === true ? "Inside" : zone.current_state === false ? "Outside" : "Waiting for report";
      const shapeLabel = zone.type === "circle"
        ? "Circle · " + Math.round(Number(zone.radius_meters)) + " m radius"
        : zone.type === "corridor"
          ? "Route corridor · " + Math.round(Number(zone.width_meters)) + " m wide"
          : "Polygon area";
      layer.bindPopup("<strong>" + escapeHtml(zone.name) + "</strong><br>"
        + escapeHtml(shapeLabel)
        + "<br><small>" + state + "</small>");
      layer.addTo(map);
      geofenceLayers.set(zone.id, layer);
    });
    updateCorridorMapWidths();
  }

  function geofenceVisitsRequestUrl() {
    const params = new URLSearchParams();
    if (selectedTrackerId) params.set("tracker_id", selectedTrackerId);
    const from = $("geofenceVisitFromInput").value;
    const to = $("geofenceVisitToInput").value;
    const zoneId = $("geofenceVisitZoneInput").value;
    if (from) params.set("from", from);
    if (to) params.set("to", to);
    if (zoneId) params.set("geofence_id", zoneId);
    return "/api/geofences/visits?" + params.toString();
  }

  function geofenceEventsRequestUrl() {
    return geofenceVisitsRequestUrl().replace("/api/geofences/visits", "/api/geofences/events");
  }

  function geofenceEventsExportUrl() {
    return geofenceVisitsRequestUrl().replace("/api/geofences/visits", "/api/geofences/events/export");
  }

  function updateGeofenceVisitZoneOptions() {
    const select = $("geofenceVisitZoneInput");
    const previous = select.value;
    select.innerHTML = '<option value="">All zones</option>' + loadedGeofences.map((zone) =>
      '<option value="' + escapeHtml(zone.id) + '">' + escapeHtml(zone.name) + '</option>'
    ).join("");
    select.value = loadedGeofences.some((zone) => zone.id === previous) ? previous : "";
  }

  function updateGeofenceDatePresetState() {
    const today = piCalendarToday();
    const from = $("geofenceVisitFromInput").value;
    const to = $("geofenceVisitToInput").value;
    document.querySelectorAll("[data-geofence-days]").forEach((button) => {
      const days = Number(button.dataset.geofenceDays);
      const active = [1, 7, 30].includes(days)
        && from === shiftIsoDate(today, 1 - days)
        && to === today;
      button.classList.toggle("is-active", active);
      button.setAttribute("aria-pressed", String(active));
    });
  }

  async function applyGeofenceVisitFilters() {
    const from = $("geofenceVisitFromInput").value;
    const to = $("geofenceVisitToInput").value;
    if (from && to && from > to) {
      showToast("The report start date must not be after its end date.", "error");
      return;
    }
    const button = $("applyGeofenceVisitFilter");
    const presets = Array.from(document.querySelectorAll("[data-geofence-days]"));
    button.disabled = true;
    presets.forEach((item) => { item.disabled = true; });
    try {
      await Promise.all([reloadGeofenceVisits(), reloadGeofenceEvents()]);
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      button.disabled = false;
      presets.forEach((item) => { item.disabled = false; });
      updateGeofenceDatePresetState();
    }
  }

  function applyGeofenceDatePreset(days) {
    const value = Number(days);
    if (![1, 7, 30].includes(value)) return;
    const today = piCalendarToday();
    $("geofenceVisitFromInput").value = shiftIsoDate(today, 1 - value);
    $("geofenceVisitToInput").value = today;
    updateGeofenceDatePresetState();
    void applyGeofenceVisitFilters();
  }

  function renderGeofenceVisits(data) {
    loadedGeofenceVisits = Array.isArray(data.visits) ? data.visits : [];
    const total = Number(data.total_count ?? loadedGeofenceVisits.length);
    const truncated = total > loadedGeofenceVisits.length;
    $("geofenceVisitStatus").textContent = total
      ? (truncated
        ? "Showing " + loadedGeofenceVisits.length + " of " + total + " visits. Narrow the date range to export a smaller report."
        : total + " visit(s) in this date range.")
      : "No visits found for this tracker and date range.";
    $("geofenceVisitList").innerHTML = loadedGeofenceVisits.length
      ? loadedGeofenceVisits.map((visit) => {
          const entry = formatVisitTime(visit.entry_at);
          const exit = visit.exit_at ? "Exited " + formatVisitTime(visit.exit_at)
            : visit.status === "interrupted" ? "Monitoring interrupted"
              : "Last seen " + formatVisitTime(visit.last_observed_at || visit.entry_at);
          const duration = visit.duration_minutes === null || visit.duration_minutes === undefined
            ? "Duration unavailable" : formatVisitDuration(visit.duration_minutes) + " observed";
          const start = visit.estimated_start ? "First seen " : "Entered ";
          return '<article class="geofence-report-row"><div><strong>' + escapeHtml(visit.geofence_name || "Geofence") + '</strong>'
            + '<small>' + escapeHtml(start + entry) + '</small></div><div><span>' + escapeHtml(exit) + '</span>'
            + '<small>' + escapeHtml(duration + " · " + String(visit.status || "unknown").replaceAll("_", " ")) + '</small></div></article>';
        }).join("")
      : '<div class="empty-activity">Visits will appear after valid location reports are observed inside a zone.</div>';
    $("exportGeofenceVisitsCsv").disabled = loadedGeofenceVisits.length === 0;
  }

  async function reloadGeofenceVisits() {
    const data = await api(geofenceVisitsRequestUrl());
    renderGeofenceVisits(data);
    return data;
  }

  function renderGeofenceEvents(data) {
    loadedGeofenceEvents = Array.isArray(data.events) ? data.events : [];
    const total = Number(data.total_count ?? loadedGeofenceEvents.length);
    const truncated = total > loadedGeofenceEvents.length;
    $("geofenceEventStatus").textContent = total
      ? (truncated
        ? "Showing the newest " + loadedGeofenceEvents.length + " of " + total + " events. Download CSV for the complete filtered log."
        : total + " event(s) in this date range.")
      : "No geofence events found for this tracker and date range.";
    $("geofenceEventList").innerHTML = loadedGeofenceEvents.length
      ? loadedGeofenceEvents.map((item) => {
          const zone = loadedGeofences.find((candidate) => candidate.id === item.geofence_id);
          const route = zone?.type === "corridor";
          const action = route
            ? (item.event === "entry" ? "Back on the route" : item.event === "exit" ? "Left the route" : "Still off the route")
            : (item.event === "entry" ? "Entered" : item.event === "exit" ? "Exited" : "Still outside");
          const duration = item.duration_minutes === null || item.duration_minutes === undefined
            ? "" : "Duration " + formatVisitDuration(item.duration_minutes);
          return '<article class="geofence-report-row"><div><strong>' + escapeHtml(item.geofence_name || "Geofence") + '</strong>'
            + '<small>' + escapeHtml(action + " · " + formatVisitTime(item.timestamp)) + '</small></div>'
            + '<div><span>' + escapeHtml(item.tracker_name || "Tracker") + '</span>'
            + (duration ? '<small>' + escapeHtml(duration) + '</small>' : '') + '</div></article>';
        }).join("")
      : '<div class="empty-activity">Entry, exit, and dwell events will appear here after valid reports are observed.</div>';
    $("exportGeofenceEventsCsv").disabled = loadedGeofenceEvents.length === 0;
  }

  async function reloadGeofenceEvents() {
    const data = await api(geofenceEventsRequestUrl());
    renderGeofenceEvents(data);
    return data;
  }

  function exportGeofenceEventsCsv() {
    if (!loadedGeofenceEvents.length) return;
    const link = document.createElement("a");
    link.href = geofenceEventsExportUrl();
    link.download = "pingrelay-events-" + ($("geofenceVisitFromInput").value || "start")
      + "-to-" + ($("geofenceVisitToInput").value || "end") + ".csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    showToast("Starting the filtered geofence event CSV download.", "success");
  }

  function csvCell(value) {
    let text = String(value ?? "");
    if (/^\s*[=+\-@]/.test(text)) text = "'" + text;
    return '"' + text.replaceAll('"', '""') + '"';
  }

  function exportGeofenceVisitsCsv() {
    if (!loadedGeofenceVisits.length) return;
    const columns = [
      "Tracker", "Zone", "Entry time", "Exit time", "Observed duration minutes",
      "Status", "Estimated start", "Last observed time"
    ];
    const rows = loadedGeofenceVisits.map((visit) => [
      visit.tracker_name, visit.geofence_name, visit.entry_at, visit.exit_at,
      visit.duration_minutes, visit.status, visit.estimated_start, visit.last_observed_at
    ]);
    const csv = "\uFEFF" + [columns, ...rows].map((row) => row.map(csvCell).join(",")).join("\r\n");
    const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
    const objectUrl = URL.createObjectURL(blob);
    const link = document.createElement("a");
    const from = $("geofenceVisitFromInput").value || "start";
    const to = $("geofenceVisitToInput").value || "end";
    link.href = objectUrl;
    link.download = "pingrelay-visits-" + from + "-to-" + to + ".csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
    window.setTimeout(() => URL.revokeObjectURL(objectUrl), 1000);
    showToast("Visit report exported without coordinates.", "success");
  }

  function stopGeofenceCirclePick(returnToEditor = false) {
    if (!geofenceCirclePickMode) return;
    geofenceCirclePickMode = false;
    $("geofenceCirclePickPanel").hidden = true;
    if (map) map.getContainer().style.cursor = pinpointMode ? "crosshair" : "";
    if (returnToEditor) $("geofenceOverlay").classList.remove("hidden");
  }

  function beginGeofenceCirclePick() {
    if (!map || !window.L) {
      $("geofenceError").textContent = "The map is not ready yet. Try again after it loads.";
      return;
    }
    if ($("geofenceShapeInput").value !== "circle") return;
    if (geofenceDrawing) {
      showToast("Finish or cancel the current boundary drawing first.", "error");
      return;
    }

    setPinpointMode(false);
    geofenceCirclePickMode = true;
    $("geofenceOverlay").classList.add("hidden");
    $("geofenceCirclePickPanel").hidden = false;
    if (window.matchMedia("(max-width: 700px)").matches) {
      setDrawerOpen(false, false);
      window.setTimeout(() => {
        if (map && geofenceCirclePickMode) map.invalidateSize();
      }, 320);
    }
    map.getContainer().style.cursor = "crosshair";
    showToast("Click the map once to set the circle center. Your other zone settings will be preserved.");
  }

  function updateGeofenceShapeFields() {
    const shape = $("geofenceShapeInput").value;
    const circle = shape === "circle";
    const corridor = shape === "corridor";
    $("geofenceCircleFields").hidden = !circle;
    $("geofencePolygonFields").hidden = circle;
    $("geofenceCorridorWidthFields").hidden = !corridor;
    $("geofenceLatitudeInput").required = circle;
    $("geofenceLongitudeInput").required = circle;
    $("geofenceRadiusInput").required = circle;
    $("geofenceWidthInput").required = corridor;
    const limit = corridor ? 1000 : 500;
    $("geofencePolygonPointCount").textContent = geofenceDraftVertices.length + " of " + limit + (corridor ? " route points" : " corners");
    $("geofenceDrawPolygon").textContent = geofenceDraftVertices.length >= (corridor ? 2 : 3)
      ? (corridor ? "Redraw or adjust route" : "Redraw or adjust area") : (corridor ? "Draw route" : "Draw area");
    $("geofenceDrawingTitle").textContent = corridor ? "Draw route corridor" : "Draw polygon area";
    $("geofenceDrawingDescription").textContent = corridor
      ? "Click the map to add route points in travel order. Add at least two points, then finish."
      : "Click the map to add corners. Add at least three points, then finish.";
  }

  function updateGeofenceDwellFields() {
    const enabled = $("geofenceDwellInput").checked;
    $("geofenceDwellOptions").hidden = !enabled;
    $("geofenceDwellMinutesInput").required = enabled;
  }

  function updateGeofenceDrawingPanel() {
    if (!geofenceDrawing) return;
    const corridor = geofenceDrawing.shape === "corridor";
    const limit = corridor ? 1000 : 500;
    $("geofenceDrawingCount").textContent = geofenceDrawing.points.length + " / " + limit + (corridor ? " route points" : " corners");
    $("geofenceDrawingUndo").disabled = geofenceDrawing.points.length === 0;
    $("geofenceDrawingClear").disabled = geofenceDrawing.points.length === 0;
    const points = geofenceDrawing.points.map((point) => [point.latitude, point.longitude]);
    geofenceDrawing.preview.clearLayers();
    if (!corridor && points.length >= 3) {
      geofenceDrawing.preview.addLayer(L.polygon(points, {
        color: "#2563eb", weight: 2, dashArray: "6 5", fillColor: "#3b82f6", fillOpacity: 0.12
      }));
    } else if (points.length >= 2) {
      geofenceDrawing.preview.addLayer(L.polyline(points, {
        color: corridor ? "#0f766e" : "#2563eb", weight: corridor ? 5 : 2, dashArray: "6 5"
      }));
    }
    points.forEach((point) => geofenceDrawing.preview.addLayer(L.circleMarker(point, {
      radius: 4, color: "#1d4ed8", weight: 2, fillColor: "#fff", fillOpacity: 1
    })));
  }

  function stopGeofenceDrawing(returnToEditor = false) {
    if (!geofenceDrawing) return;
    map?.off("click", geofenceDrawing.clickHandler);
    if (map) {
      map.doubleClickZoom.enable();
      map.getContainer().style.cursor = "";
      map.removeLayer(geofenceDrawing.preview);
    }
    geofenceDrawing = null;
    $("geofenceDrawingPanel").hidden = true;
    if (returnToEditor) $("geofenceOverlay").classList.remove("hidden");
  }

  function beginGeofenceDrawing() {
    setPinpointMode(false);
    if (!map || !window.L) {
      $("geofenceError").textContent = "The map is not ready yet. Try again after it loads.";
      return;
    }
    const shape = $("geofenceShapeInput").value;
    const points = geofenceDraftVertices.map((point) => ({
      latitude: Number(point.latitude), longitude: Number(point.longitude)
    }));
    const preview = L.layerGroup().addTo(map);
    const clickHandler = (event) => {
      const limit = shape === "corridor" ? 1000 : 500;
      if (!geofenceDrawing || geofenceDrawing.points.length >= limit) return;
      geofenceDrawing.points.push({
        latitude: Number(event.latlng.lat.toFixed(6)),
        longitude: Number(event.latlng.lng.toFixed(6))
      });
      updateGeofenceDrawingPanel();
    };
    geofenceDrawing = { points, preview, clickHandler, shape };
    $("geofenceOverlay").classList.add("hidden");
    $("geofenceDrawingPanel").hidden = false;
    map.doubleClickZoom.disable();
    map.getContainer().style.cursor = "crosshair";
    map.on("click", clickHandler);
    updateGeofenceDrawingPanel();
    if (points.length) {
      map.fitBounds(L.latLngBounds(points.map((point) => [point.latitude, point.longitude])), { padding: [48, 48], maxZoom: 17 });
    }
  }

  function finishGeofenceDrawing() {
    const corridor = $("geofenceShapeInput").value === "corridor";
    const minimum = corridor ? 2 : 3;
    if (!geofenceDrawing || geofenceDrawing.points.length < minimum) {
      showToast(corridor ? "Add at least two points to make a route corridor." : "Add at least three corners to make a polygon area.", "error");
      return;
    }
    geofenceDraftVertices = geofenceDrawing.points.map((point) => ({ ...point }));
    stopGeofenceDrawing(true);
    updateGeofenceShapeFields();
    $("geofenceError").textContent = "";
    $("geofenceNameInput").focus();
    showToast(corridor ? "Route corridor drafted. Save the zone to apply it." : "Polygon boundary drafted. Save the zone to apply it.", "success");
  }

  function renderGeofences(data) {
    loadedGeofences = Array.isArray(data.zones) ? data.zones : [];
    updateGeofenceVisitZoneOptions();
    if (geofenceReportsTrackerId !== selectedTrackerId) {
      geofenceReportsTrackerId = selectedTrackerId;
      const today = piCalendarToday();
      if (!$("geofenceVisitFromInput").value) $("geofenceVisitFromInput").value = shiftIsoDate(today, -29);
      if (!$("geofenceVisitToInput").value) $("geofenceVisitToInput").value = today;
    }
    updateGeofenceDatePresetState();
    const list = $("geofenceList");
    $("exportGeofencesCsv").disabled = loadedGeofences.length === 0;
    if (!loadedGeofences.length) {
      $("geofenceStatus").textContent = "No geofences for this tracker yet. Add a circle or polygon area to start recording visits.";
      list.innerHTML = '<div class="empty-activity">Create a zone around a place you want to monitor. Entry and exit detection starts with the next valid report.</div>';
      renderGeofenceMap();
      return;
    }

    const configured = loadedGeofences.filter((zone) => zone.enabled !== false).length;
    const paused = loadedGeofences.length - configured;
    $("geofenceStatus").textContent = configured + " active zone(s)"
      + (paused ? " · " + paused + " paused" : "")
      + " · monitored in the background while Ping-relay is running.";
    list.innerHTML = loadedGeofences.map((zone) => {
      const isEnabled = zone.enabled !== false;
      const state = !isEnabled ? "Monitoring paused"
        : zone.current_state === true ? "Last reported inside"
          : zone.current_state === false ? "Last reported outside"
            : "Awaiting a recent report";
      const visits = Array.isArray(zone.visits) ? zone.visits : [];
      const lastVisit = visits[0];
      const visitCount = Number(zone.visit_count || 0);
      const visitTotal = Number(zone.total_visit_minutes || 0);
      const visitText = visitCount
        ? "Last 30 days · " + visitCount + " visit(s) · " + formatVisitDuration(visitTotal) + " total"
        : "No visits recorded in the last 30 days";
      const visitRows = visits.slice(0, 3).map((visit) => {
        const startLabel = visit.estimated_start ? "First seen " : "Entered ";
        const endLabel = visit.exit_at
          ? " · Exited " + formatVisitTime(visit.exit_at)
          : visit.status === "interrupted"
            ? " · Monitoring interrupted after " + formatVisitTime(visit.observed_until)
            : " · Last seen " + formatVisitTime(visit.last_observed_at || visit.entry_at);
        const durationLabel = visit.duration_minutes !== null && visit.duration_minutes !== undefined
          ? " · " + formatVisitDuration(visit.duration_minutes) + " observed" : "";
        return '<small class="geofence-visit-row">' + escapeHtml(startLabel + formatVisitTime(visit.entry_at) + endLabel + durationLabel) + '</small>';
      }).join("");
      const shapeText = zone.type === "circle"
        ? "Circle · " + Math.round(Number(zone.radius_meters)) + " m"
        : zone.type === "corridor"
          ? "Corridor · " + Math.round(Number(zone.width_meters)) + " m wide · " + (Array.isArray(zone.path) ? zone.path.length : 0) + " points"
          : "Polygon area · " + (Array.isArray(zone.vertices) ? zone.vertices.length : 0) + " corners";
      const emailText = (zone.email_enabled ? "Email alerts on" : "Email alerts off")
        + (zone.dwell_enabled ? " · Dwell " + Number(zone.dwell_minutes) + " min" : "");
      const recentEvents = Array.isArray(zone.recent_events) ? zone.recent_events : [];
      const eventRows = recentEvents.slice(0, 3).map((item) => {
        const action = zone.type === "corridor"
          ? (item.event === "entry" ? "Back on the route" : item.event === "exit" ? "Left the route" : "Still off the route")
          : (item.event === "entry" ? "Entered" : item.event === "exit" ? "Exited" : "Still outside");
        return '<small class="geofence-event-row">' + escapeHtml(action + " · " + formatVisitTime(item.timestamp)) + '</small>';
      }).join("");
      return '<article class="geofence-card" data-geofence-card="' + escapeHtml(zone.id) + '">'
        + '<div class="geofence-card-heading"><strong>' + escapeHtml(zone.name) + '</strong>'
        + '<span class="geofence-state ' + (!isEnabled ? "paused" : zone.current_state === true ? "inside" : zone.current_state === false ? "outside" : "unknown") + '">'
        + escapeHtml(state) + '</span></div>'
        + '<p>' + escapeHtml(shapeText) + ' · ' + escapeHtml(emailText) + '</p>'
        + '<small>' + escapeHtml(visitText) + '</small>'
        + (visitRows ? '<div class="geofence-recent-visits">' + visitRows + '</div>' : '')
        + (eventRows ? '<div class="geofence-recent-events">' + eventRows + '</div>' : '')
        + '<div class="geofence-card-actions">'
        + '<button type="button" data-geofence-view="' + escapeHtml(zone.id) + '">View on map</button>'
        + '<button type="button" data-geofence-toggle="' + escapeHtml(zone.id) + '" aria-label="' + (isEnabled ? "Pause monitoring for " : "Resume monitoring for ") + escapeHtml(zone.name) + '">' + (isEnabled ? "Pause" : "Resume") + '</button>'
        + '<button type="button" data-geofence-edit="' + escapeHtml(zone.id) + '">Edit</button>'
        + '<button type="button" class="danger" data-geofence-delete="' + escapeHtml(zone.id) + '">Delete</button></div>'
        + '</article>';
    }).join("");
    renderGeofenceMap();
  }

  async function reloadGeofences() {
    const data = await api(geofenceRequestUrl());
    renderGeofences(data);
    await Promise.all([reloadGeofenceVisits(), reloadGeofenceEvents()]);
  }

  function openGeofenceEditor(zone = null) {
    const report = currentStatus?.location?.report;
    const sourcePoints = Array.isArray(zone?.vertices) ? zone.vertices : Array.isArray(zone?.path) ? zone.path : [];
    geofenceDraftVertices = sourcePoints.map((point) => ({
      latitude: Number(point.latitude), longitude: Number(point.longitude)
    }));
    $("geofenceIdInput").value = zone?.id || "";
    $("geofenceDialogTitle").textContent = zone ? "Edit geofence" : "Add geofence";
    $("geofenceNameInput").value = zone?.name || "";
    $("geofenceShapeInput").value = zone?.type || "circle";
    $("geofenceLatitudeInput").value = zone?.center?.latitude ?? (report && currentStatus.location.state !== "test" ? report.latitude : "");
    $("geofenceLongitudeInput").value = zone?.center?.longitude ?? (report && currentStatus.location.state !== "test" ? report.longitude : "");
    $("geofenceRadiusInput").value = zone?.radius_meters ?? 300;
    $("geofenceWidthInput").value = zone?.width_meters ?? 1000;
    $("geofenceEntryInput").checked = zone?.notify_on_entry !== false;
    $("geofenceExitInput").checked = zone?.notify_on_exit !== false;
    $("geofenceEmailInput").checked = Boolean(zone?.email_enabled);
    $("geofenceDwellInput").checked = Boolean(zone?.dwell_enabled);
    $("geofenceDwellMinutesInput").value = zone?.dwell_minutes ?? 30;
    $("geofenceEnabledInput").checked = zone?.enabled !== false;
    $("geofenceError").textContent = "";
    updateGeofenceShapeFields();
    updateGeofenceDwellFields();
    $("geofenceOverlay").classList.remove("hidden");
    $("geofenceNameInput").focus();
  }

  function closeGeofenceEditor() {
    $("geofenceOverlay").classList.add("hidden");
    $("addGeofenceButton").focus();
  }

  async function toggleGeofenceMonitoring(geofenceId, button) {
    const zone = loadedGeofences.find((item) => item.id === geofenceId);
    if (!zone || !button) return;
    const enabled = zone.enabled === false;
    button.disabled = true;
    try {
      await api("/api/geofences/save", {
        method: "POST",
        body: JSON.stringify({ ...zone, enabled })
      });
      showToast("Monitoring " + (enabled ? "resumed" : "paused") + " for '" + zone.name + "'.", "success");
      await reloadGeofences();
    } catch (error) {
      showToast(error.message || "Could not update geofence monitoring.", "error");
    } finally {
      if (button.isConnected) button.disabled = false;
    }
  }

  async function deleteGeofence(geofenceId) {
    const zone = loadedGeofences.find((item) => item.id === geofenceId);
    if (!zone) return;
    if (!window.confirm("Delete the geofence '" + zone.name + "' and its saved visit history?")) return;
    try {
      await api("/api/geofences/delete", {
        method: "POST",
        body: JSON.stringify({ id: geofenceId, tracker_id: selectedTrackerId })
      });
      showToast("Geofence and its visit history deleted.", "success");
      await reloadGeofences();
    } catch (error) {
      showToast(error.message, "error");
    }
  }

  async function refreshDashboard(showErrors = false, manual = false) {
    if (!authenticated || refreshInProgress) return;
    refreshInProgress = true;
    const refreshButton = $("mapRefreshButton");
    if (manual && refreshButton) {
      refreshButton.disabled = true;
      refreshButton.classList.add("is-loading");
      refreshButton.setAttribute("aria-busy", "true");
      refreshButton.title = "Checking location source…";
    }
    const previousReportAt = currentStatus?.location?.report?.last_reported_at || null;
    try {
      const statusRequest = manual
        ? api("/api/refresh", { method: "POST", body: JSON.stringify({ tracker_id: selectedTrackerId }) })
        : api("/api/status");
      const [status, history] = await Promise.all([statusRequest, api("/api/history")]);
      syncTrackerSelector(status);
      let locationHistory;
      try {
        locationHistory = await api(historyRequestUrl());
      } catch (error) {
        if (error.message === "Unauthorized") throw error;
        locationHistory = lastHistoryResponse;
        if (showErrors) showToast("Location history is temporarily unavailable.", "error");
      }
      let geofenceData = { zones: [] };
      try {
        geofenceData = await api(geofenceRequestUrl());
      } catch (error) {
        if (error.message === "Unauthorized") throw error;
        $("geofenceStatus").textContent = "Geofences are temporarily unavailable.";
        if (showErrors) showToast("Could not load geofences.", "error");
      }
      renderStatus(status);
      renderHistory(history.events);
      renderLocationHistory(locationHistory);
      renderGeofences(geofenceData);
      if (status.refresh_seconds) configureAutoRefresh(status.refresh_seconds);
      if (manual) {
        const report = status.location?.report;
        if (!report) {
          showToast(status.location?.state === "waiting"
            ? "Checked the source. No location report has been received yet."
            : "Checked the source, but it is currently unavailable.", status.location?.state === "waiting" ? "" : "error", 5000);
        } else if (previousReportAt && previousReportAt === report.last_reported_at) {
          showToast("Source checked. No newer location report is available.", "", 4500);
        } else {
          showToast("Location source checked and latest report loaded.", "success");
        }
      }
    } catch (error) {
      if (error.message !== "Unauthorized" && showErrors) showToast(error.message, "error");
    } finally {
      refreshInProgress = false;
      if (manual && refreshButton) {
        refreshButton.disabled = false;
        refreshButton.classList.remove("is-loading");
        refreshButton.removeAttribute("aria-busy");
        refreshButton.title = "Check for the latest location report (R)";
      }
    }
  }

  function configureAutoRefresh(seconds) {
    const normalized = Math.max(10, Math.min(600, Number(seconds) || 30));
    if (configuredRefreshSeconds === normalized && refreshTimer) return;
    configuredRefreshSeconds = normalized;
    if (refreshTimer) clearInterval(refreshTimer);
    refreshTimer = setInterval(() => {
      if (!document.hidden) refreshDashboard(false, false);
    }, normalized * 1000);
  }


  function formatDuration(seconds) {
    const value = Math.max(0, Number(seconds) || 0);
    const days = Math.floor(value / 86400);
    const hours = Math.floor((value % 86400) / 3600);
    const minutes = Math.floor((value % 3600) / 60);
    if (days) return days + "d " + hours + "h";
    if (hours) return hours + "h " + minutes + "m";
    return minutes + "m";
  }

  function formatBytes(value) {
    if (value === null || value === undefined || !Number.isFinite(Number(value))) return "Unavailable";
    const units = ["B", "KB", "MB", "GB", "TB"];
    let size = Math.max(0, Number(value));
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit += 1; }
    return size.toFixed(unit === 0 ? 0 : 1) + " " + units[unit];
  }

  function formatDiagnosticTime(value) {
    if (!value) return "Not recorded";
    const parsed = new Date(value);
    return Number.isNaN(parsed.getTime()) ? "Not recorded" : parsed.toLocaleString();
  }

  function diagnosticTone(state) {
    if (["online", "available", "sent", "healthy", "writable", "collecting", "configured", "readable", "tailscale_configured"].includes(state)) return "good";
    if (["unavailable", "failed", "not_writable", "low_space", "invalid"].includes(state)) return "bad";
    if (["stale", "test", "waiting", "backup_pending", "not_checked", "not_implemented", "needs_setup", "missing", "not_sent", "worker_stopped", "loopback", "warning", "dependency_missing", "known_compatibility_risk", "unverified", "metadata_unavailable"].includes(state)) return "warn";
    return "neutral";
  }

  function diagnosticLabel(state) {
    const labels = {
      online: "Online", available: "Available", stale: "Stale report", test: "Test data",
      waiting: "Waiting", unavailable: "Unavailable", not_checked: "Not checked",
      not_implemented: "Not implemented", unsupported: "Unsupported",
      sent: "Last delivery sent", sending: "Sending", not_sent: "Not sent",
      failed: "Failed", healthy: "Healthy", warning: "Review needed",
      low_space: "Low disk space", writable: "Writable", readable: "Readable",
      not_writable: "Not writable", missing: "Missing", invalid: "Invalid",
      configured: "Configured", needs_setup: "Needs setup", collecting: "Collecting",
      disabled: "Disabled", worker_stopped: "Worker stopped", loopback: "Loopback only",
      tailscale_configured: "Tailscale IP configured", private_interface: "Specific interface",
      dependency_missing: "Not installed", known_compatibility_risk: "Compatibility risk",
      unverified: "Not verified", metadata_unavailable: "Unable to inspect",
      backup_pending: "First backup pending", snapshot_present: "Snapshot found (verify before restore)"
    };
    return labels[state] || String(state || "Unknown").replaceAll("_", " ");
  }

  function diagnosticCard(title, state, detail, rows = []) {
    const items = rows.map((row) =>
      '<div class="diagnostic-detail"><span>' + escapeHtml(row[0]) + '</span><strong>' + escapeHtml(row[1] || "—") + '</strong></div>'
    ).join("");
    return '<article class="diagnostic-card"><div class="diagnostic-card-heading"><h3>' + escapeHtml(title) + '</h3>'
      + '<span class="diagnostic-state ' + diagnosticTone(state) + '">' + escapeHtml(diagnosticLabel(state)) + '</span></div>'
      + '<p>' + escapeHtml(detail || "") + '</p><div class="diagnostic-details">' + items + '</div></article>';
  }

  function renderDiagnostics(data) {
    const service = data.service || {};
    const provider = data.provider || {};
    const email = data.email || {};
    const storage = data.storage || {};
    const network = data.network || {};
    const history = data.history || {};
    const backups = data.backups || {};
    const findmy = data.findmy_readiness || {};
    const lastAttempt = email.last_attempt || {};
    let providerState = provider.state || "not_checked";
    if (provider.adapter_state === "not_implemented") providerState = "not_implemented";

    const providerRows = [
      ["Adapter", provider.adapter_state === "not_implemented" ? "Not connected" : provider.adapter_state === "implemented" ? "Installed" : "Unsupported"],
      ["Bridge file", provider.file_name ? provider.file_name + " · " + diagnosticLabel(provider.file_state) : "Not applicable"],
      ["Last check", formatDiagnosticTime(provider.checked_at)],
      ["Last report", provider.last_reported_at ? formatDiagnosticTime(provider.last_reported_at) : "No report recorded"],
      ["Report age", provider.report_age_text || "—"]
    ];
    const emailRows = [
      ["SMTP server", (email.host || "Unknown") + (email.port ? ":" + email.port : "")],
      ["Transport", (email.security || "Unknown").toUpperCase()],
      ["Credentials", email.credentials_configured ? "Present in protected environment" : "Missing"],
      ["Last attempt", lastAttempt.timestamp ? formatDiagnosticTime(lastAttempt.timestamp) : "No attempt this session"],
      ["Last result", lastAttempt.detail || "No email delivery attempted since service start"]
    ];
    const storageRows = [
      ["Data directory", diagnosticLabel(storage.data_directory)],
      ["Logs directory", diagnosticLabel(storage.logs_directory)],
      ["Free space", formatBytes(storage.free_bytes)],
      ["Total space", formatBytes(storage.total_bytes)]
    ];
    const networkRows = [
      ["Bind address", (network.bind_address || "Unknown") + ":" + (network.port || "—")],
      ["Scope", network.scope || "Unknown"],
      ["Tailnet-only rule", network.tailscale_only_enforced ? "Enforced" : "Not enforced"],
      ["Tailscale daemon", "Not queried"]
    ];
    const historyRows = [
      ["Retention", (history.retention_days || 7) + " days"],
      ["Collection interval", (history.refresh_seconds || 30) + " seconds"],
      ["Collection worker", !history.enabled ? "Idle (history off)" : history.worker_running ? "Active" : "Worker stopped"]
    ];
    const backupRows = [
      ["Directory", (backups.directory || "backups") + " · " + diagnosticLabel(backups.directory_state)],
      ["Available snapshots", String(backups.count ?? 0)],
      ["Latest backup", formatDiagnosticTime(backups.latest_created_at)],
      ["Schedule", (backups.interval_hours || 24) + " hours"],
      ["Retention", (backups.retention_count || 7) + " snapshots"],
      ["Backup worker", !backups.enabled ? "Disabled" : backups.worker_running ? "Active" : "Worker stopped"]
    ];

    $("diagnosticsGrid").innerHTML = [
      diagnosticCard("Ping-relay service", service.state || "unknown", "The authenticated dashboard API is responding.", [
        ["Version", service.version || "Unknown"],
        ["Uptime", formatDuration(service.uptime_seconds)],
        ["Started", formatDiagnosticTime(service.started_at)]
      ]),
      diagnosticCard("Location provider", providerState, provider.message || "No provider status has been recorded.", providerRows),
      diagnosticCard("Find My readiness", findmy.state || "unverified", findmy.message || "Local Find My package readiness has not been checked.", [
        ["Optional library", findmy.package_version || "Not inspected"],
        ["Apple sign-in", findmy.authentication_attempted ? "Attempted" : "Not attempted"],
        ["Network requests", findmy.network_checked ? "Performed" : "None"],
        ["Account/session files", findmy.account_session_state || "Not inspected"],
        ["Accessory key material", findmy.accessory_key_state || "Not inspected"]
      ]),
      diagnosticCard("Email delivery", email.state || "needs_setup",
        email.credentials_configured
          ? "SMTP credentials are configured. Connectivity is assessed only when an email is sent."
          : "SMTP credentials are missing from the protected environment file.", emailRows),
      diagnosticCard("Storage", storage.state || "warning", "Local filesystem checks for Ping-relay data and logs.", storageRows),
      diagnosticCard("Private network", network.state || "warning", network.detail || "Network daemon status is not checked.", networkRows),
      diagnosticCard("Location history", history.state || "disabled",
        history.enabled
          ? "Background history collection is enabled."
          : "Background history collection is disabled; existing saved reports remain subject to retention.", historyRows),
      diagnosticCard("Backups", backups.state || "waiting",
        backups.enabled
          ? "Scheduled local backups include config, environment credentials, and application data."
          : "Automatic backups are disabled. Manual backup and recovery commands remain available.", backupRows)
    ].join("");
    $("diagnosticsUpdated").textContent = "Checked " + formatDiagnosticTime(data.checked_at);
  }

  async function loadDiagnostics() {
    const button = $("refreshDiagnosticsButton");
    const status = $("diagnosticsStatus");
    button.disabled = true;
    button.classList.add("is-loading");
    status.textContent = "Reading local service checks…";
    try {
      const result = await api("/api/diagnostics");
      renderDiagnostics(result.diagnostics);
      status.textContent = "Diagnostics refreshed.";
    } catch (error) {
      if (error.message !== "Unauthorized") {
        status.textContent = error.message;
        showToast("Could not load diagnostics.", "error");
      }
    } finally {
      button.disabled = false;
      button.classList.remove("is-loading");
    }
  }

  function openDiagnostics() {
    $("diagnosticsOverlay").classList.remove("hidden");
    $("closeDiagnostics").focus();
    loadDiagnostics();
  }

  function closeDiagnostics() {
    $("diagnosticsOverlay").classList.add("hidden");
    $("diagnosticsButton").focus();
  }

  async function loadSettings() {
    const result = await api(settingsRequestUrl());
    const s = result.settings;
    $("deviceNameInput").value = s.device_name;
    $("timezoneInput").value = s.timezone;
    $("maxAgeInput").value = s.max_age_minutes;
    $("stalePolicyInput").value = s.stale_policy;
    $("precisionInput").value = String(s.coordinate_precision);
    $("refreshInput").value = String(s.refresh_seconds);
    $("mapZoomInput").value = String(s.map_zoom);
    $("historyEnabledInput").checked = Boolean(s.history_enabled);
    $("historyRetentionInput").value = String(s.history_retention_days || 7);
    $("settingsSender").textContent = s.sender;
    $("recipientsInput").value = s.recipients.join(", ");
    $("subjectInput").value = s.subject;
    $("themeInput").value = themePreference;
    $("settingsError").textContent = "";
    $("settingsOverlay").classList.remove("hidden");
    $("closeSettings").focus();
  }

  async function activateDashboard() {
    authenticated = true;
    try {
      const [status, history] = await Promise.all([
        api("/api/status"),
        api("/api/history")
      ]);
      syncTrackerSelector(status);
      let locationHistory;
      try {
        locationHistory = await api(historyRequestUrl());
      } catch (error) {
        if (error.message === "Unauthorized") throw error;
        locationHistory = lastHistoryResponse;
      }
      let geofenceData = { zones: [] };
      try {
        geofenceData = await api(geofenceRequestUrl());
      } catch (error) {
        if (error.message === "Unauthorized") throw error;
        $("geofenceStatus").textContent = "Geofences are temporarily unavailable.";
      }
      if (!authenticated) return;

      const shell = $("appShell");
      shell.hidden = false;
      shell.inert = false;
      shell.removeAttribute("aria-hidden");
      $("unlockOverlay").classList.add("hidden");

      renderStatus(status);
      renderHistory(history.events);
      renderLocationHistory(locationHistory);
      renderGeofences(geofenceData);
      configureAutoRefresh(status.refresh_seconds || 30);
      resetInactivityTimer();

      // Map delivery is independent of authentication and dashboard data loading.
      // A slow/unavailable CDN must not keep a correctly authenticated user locked out.
      loadMapLibrary().then(() => {
        if (!authenticated) return;
        initMap();
        if (map && currentStatus) renderTrackerMarkers(syncTrackerSelector(currentStatus));
        drawHistoryRoute(true);
        renderGeofenceMap();
        window.setTimeout(() => { if (authenticated && map) map.invalidateSize(); }, 120);
      });
    } catch (error) {
      if (authenticated) {
        authenticated = false;
        fetch("/api/logout", { method: "POST", credentials: "same-origin", cache: "no-store" }).catch(() => {});
      }
      lockDashboard("Unable to load the private dashboard. Please sign in again.", false);
      throw error;
    }
  }

  async function unlockWithCredentials(password) {
    const response = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      cache: "no-store",
      body: JSON.stringify({ password })
    });
    let payload;
    try { payload = await response.json(); } catch { payload = { error: `HTTP ${response.status}` }; }
    if (!response.ok || payload.ok === false) {
      const error = new Error(payload.error === "too_many_attempts"
        ? `Too many attempts. Try again in ${payload.retry_after_seconds || 300} seconds.`
        : "Password is incorrect.");
      error.status = response.status;
      throw error;
    }
    $("passwordInput").value = "";
    await activateDashboard();
  }

  $("unlockForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter || $("unlockForm").querySelector('button[type="submit"]');
    button.disabled = true;
    $("unlockError").textContent = "Logging in…";
    try {
      await unlockWithCredentials($("passwordInput").value);
    } catch (error) {
      authenticated = false;
      $("unlockError").textContent = error.message;
    } finally {
      button.disabled = false;
      $("passwordInput").value = "";
    }
  });

  $("mapLayersButton").addEventListener("click", () => {
    const menu = $("mapLayersMenu");
    const opening = menu.hidden;
    menu.hidden = !opening;
    $("mapLayersButton").setAttribute("aria-expanded", String(opening));
  });
  document.querySelectorAll("[data-map-layer]").forEach((button) => {
    button.addEventListener("click", () => setMapLayer(button.dataset.mapLayer));
  });
  document.addEventListener("pointerdown", (event) => {
    if (!(event.target instanceof Element) || !event.target.closest(".map-layers-control")) {
      closeMapLayersMenu();
    }
  }, { passive: true });
  $("mapPinButton").addEventListener("click", () => setPinpointMode(!pinpointMode));
  $("mapZoomIn").addEventListener("click", () => { if (map) map.zoomIn(); });
  $("mapZoomOut").addEventListener("click", () => { if (map) map.zoomOut(); });
  $("mobileSheetPeek").addEventListener("click", () => setDrawerOpen(true, false));
  $("sheetGrabber").addEventListener("click", () => setDrawerOpen(false));
  let sheetDragStartY = null;
  $("sheetGrabber").addEventListener("pointerdown", (event) => {
    sheetDragStartY = event.clientY;
    $("sheetGrabber").setPointerCapture?.(event.pointerId);
  });
  $("sheetGrabber").addEventListener("pointerup", (event) => {
    if (sheetDragStartY !== null && event.clientY - sheetDragStartY > 52) setDrawerOpen(false);
    sheetDragStartY = null;
  });
  $("sheetGrabber").addEventListener("pointercancel", () => { sheetDragStartY = null; });
  $("trackerSelector").addEventListener("change", () => changeSelectedTracker($("trackerSelector").value));
  updateMapSearchPlaceholder();
  window.addEventListener("resize", updateMapSearchPlaceholder, { passive: true });
  $("mapSearchForm").addEventListener("submit", (event) => {
    event.preventDefault();
    searchMapCoordinates($("mapSearchInput").value);
  });
  document.querySelectorAll("[data-map-section]").forEach((button) => {
    button.addEventListener("click", () => focusDetailsSection(button.dataset.mapSection));
  });
  $("addGeofenceButton").addEventListener("click", () => openGeofenceEditor());
  $("closeGeofence").addEventListener("click", closeGeofenceEditor);
  $("cancelGeofence").addEventListener("click", closeGeofenceEditor);
  $("geofenceOverlay").addEventListener("click", (event) => {
    if (event.target === $("geofenceOverlay")) closeGeofenceEditor();
  });
  $("exportGeofencesCsv").addEventListener("click", () => {
    if (!loadedGeofences.length) return;
    const params = new URLSearchParams();
    if (selectedTrackerId) params.set("tracker_id", selectedTrackerId);
    const link = document.createElement("a");
    link.href = "/api/geofences/export?" + params.toString();
    link.download = "pingrelay-" + (selectedTrackerId || "default") + "-geofences.csv";
    document.body.appendChild(link);
    link.click();
    link.remove();
  });
  $("importGeofencesButton").addEventListener("click", () => $("importGeofencesFile").click());
  $("importGeofencesFile").addEventListener("change", async () => {
    const input = $("importGeofencesFile");
    const file = input.files?.[0];
    if (!file) return;
    if (file.size > 512 * 1024) {
      showToast("CSV files must be 512 KiB or smaller.", "error");
      input.value = "";
      return;
    }
    if (!window.confirm("Import the geofence definitions from this CSV? They will be added to the selected tracker; existing zones will not be replaced.")) {
      input.value = "";
      return;
    }
    try {
      const csv = await file.text();
      const result = await api("/api/geofences/import", {
        method: "POST",
        body: JSON.stringify({ tracker_id: selectedTrackerId, csv })
      });
      showToast("Imported " + Number(result.imported_count || 0) + " geofence(s).", "success");
      await reloadGeofences();
    } catch (error) {
      showToast(error.message || "Could not import geofences.", "error");
    } finally {
      input.value = "";
    }
  });
  $("geofenceList").addEventListener("click", (event) => {
    const view = event.target.closest("[data-geofence-view]");
    const toggle = event.target.closest("[data-geofence-toggle]");
    const edit = event.target.closest("[data-geofence-edit]");
    const remove = event.target.closest("[data-geofence-delete]");
    if (view) {
      focusGeofenceOnMap(view.dataset.geofenceView);
    } else if (toggle) {
      toggleGeofenceMonitoring(toggle.dataset.geofenceToggle, toggle);
    } else if (edit) {
      const zone = loadedGeofences.find((item) => item.id === edit.dataset.geofenceEdit);
      if (zone) openGeofenceEditor(zone);
    } else if (remove) {
      deleteGeofence(remove.dataset.geofenceDelete);
    }
  });
  $("geofenceShapeInput").addEventListener("change", updateGeofenceShapeFields);
  $("geofencePickCenterButton").addEventListener("click", beginGeofenceCirclePick);
  $("geofenceCirclePickCancel").addEventListener("click", () => {
    stopGeofenceCirclePick(true);
    showToast("Map selection cancelled. Your geofence settings are unchanged.");
  });
  $("geofenceDwellInput").addEventListener("change", updateGeofenceDwellFields);
  $("geofenceDrawPolygon").addEventListener("click", beginGeofenceDrawing);
  $("geofenceDrawingUndo").addEventListener("click", () => {
    if (geofenceDrawing?.points.length) {
      geofenceDrawing.points.pop();
      updateGeofenceDrawingPanel();
    }
  });
  $("geofenceDrawingClear").addEventListener("click", () => {
    if (geofenceDrawing) {
      geofenceDrawing.points = [];
      updateGeofenceDrawingPanel();
    }
  });
  $("geofenceDrawingCancel").addEventListener("click", () => stopGeofenceDrawing(true));
  $("geofenceDrawingFinish").addEventListener("click", finishGeofenceDrawing);
  $("applyGeofenceVisitFilter").addEventListener("click", applyGeofenceVisitFilters);
  document.querySelectorAll("[data-geofence-days]").forEach((button) => {
    button.addEventListener("click", () => applyGeofenceDatePreset(button.dataset.geofenceDays));
  });
  $("geofenceVisitFromInput").addEventListener("change", updateGeofenceDatePresetState);
  $("geofenceVisitToInput").addEventListener("change", updateGeofenceDatePresetState);
  $("exportGeofenceEventsCsv").addEventListener("click", exportGeofenceEventsCsv);
  $("exportGeofenceVisitsCsv").addEventListener("click", exportGeofenceVisitsCsv);
  $("geofenceForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("saveGeofence");
    button.disabled = true;
    button.textContent = "Saving…";
    $("geofenceError").textContent = "";
    const shape = $("geofenceShapeInput").value;
    const dwellEnabled = $("geofenceDwellInput").checked;
    const payload = {
      id: $("geofenceIdInput").value || undefined,
      tracker_id: selectedTrackerId,
      name: $("geofenceNameInput").value.trim(),
      type: shape,
      ...(shape === "circle" ? {
        center: {
          latitude: Number($("geofenceLatitudeInput").value),
          longitude: Number($("geofenceLongitudeInput").value)
        },
        radius_meters: Number($("geofenceRadiusInput").value)
      } : shape === "corridor" ? {
        path: geofenceDraftVertices,
        width_meters: Number($("geofenceWidthInput").value)
      } : {
        vertices: geofenceDraftVertices
      }),
      enabled: $("geofenceEnabledInput").checked,
      notify_on_entry: $("geofenceEntryInput").checked,
      notify_on_exit: $("geofenceExitInput").checked,
      email_enabled: $("geofenceEmailInput").checked,
      dwell_enabled: dwellEnabled,
      dwell_minutes: dwellEnabled ? Number($("geofenceDwellMinutesInput").value) : null
    };
    const minimumPoints = shape === "corridor" ? 2 : 3;
    if (shape !== "circle" && geofenceDraftVertices.length < minimumPoints) {
      $("geofenceError").textContent = shape === "corridor"
        ? "Draw a route with at least two points before saving."
        : "Draw a polygon with at least three corners before saving.";
      button.disabled = false;
      button.textContent = "Save zone";
      return;
    }
    try {
      await api("/api/geofences/save", { method: "POST", body: JSON.stringify(payload) });
      $("geofenceOverlay").classList.add("hidden");
      showToast("Geofence saved.", "success");
      await reloadGeofences();
    } catch (error) {
      $("geofenceError").textContent = error.message;
    } finally {
      button.disabled = false;
      button.textContent = "Save zone";
    }
  });
  $("lockButton").addEventListener("click", () => lockDashboard("Dashboard locked. Sign in to continue."));
  $("mapRefreshButton").addEventListener("click", () => refreshDashboard(true, true));
  const historyPresetButtons = Array.from(document.querySelectorAll("[data-history-days]"));
  historyPresetButtons.forEach((button) => {
    button.addEventListener("click", () => {
      const days = Number(button.dataset.historyDays);
      if (![1, 7, 14].includes(days)) return;
      const today = piCalendarToday();
      $("historyFromInput").value = shiftIsoDate(today, 1 - days);
      $("historyToInput").value = today;
      historyPresetButtons.forEach((item) => item.classList.toggle("is-active", item === button));
      $("applyHistoryFilter").click();
    });
  });
  for (const input of [$("historyFromInput"), $("historyToInput")]) {
    input.addEventListener("input", () => historyPresetButtons.forEach((button) => button.classList.remove("is-active")));
  }

  $("applyHistoryFilter").addEventListener("click", async () => {
    const from = $("historyFromInput").value;
    const to = $("historyToInput").value;
    if (from && to && from > to) {
      showToast("The start date must not be after the end date.", "error");
      return;
    }
    historyAppliedFrom = from;
    historyAppliedTo = to;
    if (!from && !to) {
      historyFilterInitialized = false;
      historyFilterRetention = null;
    }
    const button = $("applyHistoryFilter");
    button.disabled = true;
    button.classList.add("is-loading");
    try {
      stopHistoryPlayback();
      await reloadLocationHistory(true);
    } catch (error) {
      showToast(error.message, "error");
    } finally {
      button.disabled = false;
      button.classList.remove("is-loading");
    }
  });
  $("historyTimelineInput").addEventListener("input", () => {
    stopHistoryPlayback();
    setHistoryCursor(Number($("historyTimelineInput").value), false);
  });
  $("historyPlayButton").addEventListener("click", toggleHistoryPlayback);
  $("historyHeatmapToggle").addEventListener("click", () => {
    if (!Array.isArray(historyHeatmapData?.cells) || !historyHeatmapData.cells.length) return;
    historyHeatmapEnabled = !historyHeatmapEnabled;
    renderHistoryHeatmap();
  });
  $("exportHistoryCsv").addEventListener("click", () => downloadHistoryExport("csv"));
  $("exportHistoryGpx").addEventListener("click", () => downloadHistoryExport("gpx"));
  $("locationHistoryList").addEventListener("click", (event) => {
    const target = event.target.closest("[data-history-index]");
    if (!target) return;
    stopHistoryPlayback();
    setHistoryCursor(Number(target.dataset.historyIndex), true);
  });
  $("clearLocationHistory").addEventListener("click", async () => {
    if (!window.confirm("Permanently delete all saved location history?")) return;
    try {
      await api("/api/location-history/clear", { method: "POST", body: JSON.stringify({ tracker_id: selectedTrackerId }) });
      showToast("Location history cleared", "success");
      await refreshDashboard(false);
    } catch (error) {
      showToast(error.message, "error");
    }
  });
  $("locateButton").addEventListener("click", () => {
    const report = currentStatus?.location?.report;
    if (map && report) {
      if (searchMarker) { map.removeLayer(searchMarker); searchMarker = null; }
      map.setView([report.latitude, report.longitude], defaultMapZoom);
    }
  });
  $("copyCoordinates").addEventListener("click", async () => {
    const value = currentStatus?.location?.report?.coordinates;
    if (!value) return;
    try { await copyTextToClipboard(value, "Coordinates copied"); }
    catch { showToast("Clipboard access is unavailable in this browser", "error"); }
  });
  $("copyMapLink").addEventListener("click", async () => {
    const value = currentStatus?.location?.report?.map_url;
    if (!value) return;
    try { await copyTextToClipboard(value, "Google Maps link copied"); }
    catch { showToast("Clipboard access is unavailable in this browser", "error"); }
  });

  $("sendButton").addEventListener("click", () => {
    if (!currentStatus?.location?.report || !currentStatus.location.can_send) return;
    const stale = currentStatus.location.state === "stale";
    $("confirmTitle").textContent = "Send " + (currentStatus.device_name || "tracker") + " location email?";
    $("confirmMessage").textContent = stale
      ? `This report is old (${currentStatus.location.report.age_text}). It will be sent with a stale-location warning to ${currentStatus.recipient_count} configured recipient(s).`
      : `The latest available report (${currentStatus.location.report.age_text}) will be sent to ${currentStatus.recipient_count} configured recipient(s). Find My does not guarantee a live GPS update.`;
    $("confirmOverlay").classList.remove("hidden");
  });
  $("cancelSend").addEventListener("click", () => $("confirmOverlay").classList.add("hidden"));
  $("confirmSend").addEventListener("click", async () => {
    const button = $("confirmSend");
    button.disabled = true;
    button.textContent = "Sending…";
    try {
      const result = await api("/api/send", { method: "POST", body: JSON.stringify({ action: "send", tracker_id: selectedTrackerId }) });
      $("confirmOverlay").classList.add("hidden");
      showToast(result.message || "Location email sent", "success");
      await refreshDashboard(false);
    } catch (error) {
      showToast(error.message, "error", 5500);
      await refreshDashboard(false);
    } finally {
      button.disabled = false;
      button.textContent = "Send email";
    }
  });

  $("diagnosticsButton").addEventListener("click", openDiagnostics);
  $("refreshDiagnosticsButton").addEventListener("click", loadDiagnostics);
  $("closeDiagnostics").addEventListener("click", closeDiagnostics);
  $("diagnosticsDone").addEventListener("click", closeDiagnostics);
  $("diagnosticsOverlay").addEventListener("click", (event) => {
    if (event.target === $("diagnosticsOverlay")) closeDiagnostics();
  });

  $("settingsButton").addEventListener("click", async () => {
    try { await loadSettings(); }
    catch (error) { showToast(error.message, "error"); }
  });
  $("closeSettings").addEventListener("click", () => $("settingsOverlay").classList.add("hidden"));
  $("cancelSettings").addEventListener("click", () => $("settingsOverlay").classList.add("hidden"));
  $("settingsForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = $("saveSettings");
    button.disabled = true;
    button.textContent = "Saving…";
    $("settingsError").textContent = "";
    const recipients = $("recipientsInput").value.split(",").map((item) => item.trim()).filter(Boolean);
    const payload = {
      tracker_id: selectedTrackerId,
      device_name: $("deviceNameInput").value.trim(),
      timezone: $("timezoneInput").value.trim(),
      max_age_minutes: Number($("maxAgeInput").value),
      stale_policy: $("stalePolicyInput").value,
      coordinate_precision: Number($("precisionInput").value),
      refresh_seconds: Number($("refreshInput").value),
      map_zoom: Number($("mapZoomInput").value),
      history_enabled: $("historyEnabledInput").checked,
      history_retention_days: Number($("historyRetentionInput").value),
      recipients,
      subject: $("subjectInput").value.trim()
    };
    try {
      await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
      if (historyFilterRetention !== payload.history_retention_days) {
        historyFilterInitialized = false;
        historyFilterRetention = null;
        historyAppliedFrom = "";
        historyAppliedTo = "";
      }
      $("settingsOverlay").classList.add("hidden");
      showToast("Settings saved", "success");
      await refreshDashboard(false);
    } catch (error) {
      $("settingsError").textContent = error.message;
    } finally {
      button.disabled = false;
      button.textContent = "Save changes";
    }
  });

  window.addEventListener("offline", probeServiceConnection);
  window.addEventListener("online", probeServiceConnection);

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && authenticated) refreshDashboard(false, false);
  });

  function applyTheme(preference, persist = true) {
    themePreference = ["light", "dark", "system"].includes(preference) ? preference : "system";
    if (persist) storageSet("localStorage", THEME_KEY, themePreference);
    const resolved = themePreference === "system"
      ? (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light")
      : themePreference;
    document.documentElement.dataset.theme = resolved;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.content = resolved === "dark" ? "#111827" : "#f8fafc";
    const button = $("themeButton");
    if (button) {
      const sunIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M4.93 4.93l1.42 1.42m11.3 11.3 1.42 1.42M2 12h2m16 0h2M4.93 19.07l1.42-1.42m11.3-11.3 1.42-1.42"/></svg>';
      const moonIcon = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20.5 14.2A8.5 8.5 0 0 1 9.8 3.5 8.5 8.5 0 1 0 20.5 14.2Z"/></svg>';
      button.innerHTML = resolved === "dark" ? moonIcon : sunIcon;
      button.title = resolved === "dark" ? "Dark mode is active. Switch to light mode" : "Light mode is active. Switch to dark mode";
      button.setAttribute("aria-label", button.title);
      button.setAttribute("aria-pressed", String(resolved === "dark"));
    }
    const selector = $("themeInput");
    if (selector && selector.value !== themePreference) selector.value = themePreference;
    drawHistoryRoute(false);
  }

  function setDrawerOpen(open, returnFocus = true) {
    const shell = $("appShell");
    const sidebar = shell.querySelector(".sidebar");
    const menuButton = $("mapMenuButton");
    shell.classList.toggle("drawer-open", open);
    $("sidebarBackdrop").hidden = !open;
    sidebar.inert = !open;
    sidebar.setAttribute("aria-hidden", String(!open));
    const peek = $("mobileSheetPeek");
    peek.inert = open;
    peek.setAttribute("aria-hidden", String(open));
    peek.setAttribute("aria-expanded", String(open));
    const label = open ? "Close navigation drawer" : "Open navigation drawer";
    menuButton.setAttribute("aria-expanded", String(open));
    menuButton.setAttribute("aria-label", label);
    menuButton.title = label;
    $("sidebarToggle").setAttribute("aria-expanded", String(open));
    $("sidebarToggle").setAttribute("aria-label", label);
    $("sidebarToggle").title = label;
    if (!open && returnFocus && sidebar.contains(document.activeElement)) menuButton.focus();
    window.setTimeout(() => { if (map) map.invalidateSize(); }, 300);
  }

  function focusDetailsSection(sectionId) {
    const target = $(sectionId);
    if (!target) return;
    if (target.hidden) {
      if (sectionId === "locationHistorySection") {
        showToast("Location history is disabled. Enable it in Settings to collect reports.");
        $("settingsButton").click();
        setDrawerOpen(false, false);
      }
      return;
    }
    if (target.tagName === "DETAILS") target.open = true;
    setDrawerOpen(true, false);
    document.querySelectorAll("[data-map-section]").forEach((button) => {
      button.classList.remove("is-active", "is-selected");
      button.blur();
    });
    window.setTimeout(() => target.scrollIntoView({behavior:"smooth",block:"start"}),170);
  }

  function resetInactivityTimer() {
    clearTimeout(inactivityTimer);
    if (authenticated) {
      inactivityTimer = window.setTimeout(() => lockDashboard("Signed out after 30 minutes of inactivity."), 30 * 60 * 1000);
    }
  }

  async function restoreSession() {
    try {
      const response = await fetch("/api/session", { credentials: "same-origin", cache: "no-store" });
      const session = await response.json();
      if (!response.ok || !session.authenticated) {
        lockDashboard();
        return;
      }
      await activateDashboard();
    } catch {
      lockDashboard("Unable to verify your session. Sign in to continue.", false);
    }
  }

  $("themeButton").addEventListener("click", () => applyTheme(document.documentElement.dataset.theme === "dark" ? "light" : "dark"));
  $("themeInput").addEventListener("change", () => applyTheme($("themeInput").value));
  $("togglePassword").addEventListener("click", () => {
    const input = $("passwordInput");
    const visible = input.type === "text";
    input.type = visible ? "password" : "text";
    $("togglePassword").setAttribute("aria-pressed", String(!visible));
    $("togglePassword").setAttribute("aria-label", visible ? "Show password" : "Hide password");
    $("togglePassword").innerHTML = visible
      ? '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/></svg>'
      : '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="m3 3 18 18M10.6 10.6a2 2 0 0 0 2.8 2.8"/><path d="M9.9 5.2A11 11 0 0 1 12 5c6.4 0 10 7 10 7a17 17 0 0 1-3.1 4.1M6.2 6.2C3.5 8 2 12 2 12s3.6 7 10 7c1 0 1.9-.2 2.7-.5"/></svg>';
    input.focus();
  });
  if (window.matchMedia) {
    window.matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", () => {
      if (themePreference === "system") applyTheme("system", false);
    });
  }
  $("sidebarToggle").addEventListener("click", () => setDrawerOpen(false));
  $("mapMenuButton").addEventListener("click", () => {
    setDrawerOpen(!$("appShell").classList.contains("drawer-open"));
  });
  $("sidebarBackdrop").addEventListener("click", () => setDrawerOpen(false));

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (!$("mapLayersMenu").hidden) { closeMapLayersMenu(); return; }
      if (!$("diagnosticsOverlay").classList.contains("hidden")) {
        closeDiagnostics();
        return;
      }
      if (!$("settingsOverlay").classList.contains("hidden")) {
        $("settingsOverlay").classList.add("hidden");
        $("settingsButton").focus();
        return;
      }
      if (!$("confirmOverlay").classList.contains("hidden")) {
        $("confirmOverlay").classList.add("hidden");
        $("sendButton").focus();
        return;
      }
      if ($("appShell").classList.contains("drawer-open")) setDrawerOpen(false);
      return;
    }

    if (!authenticated || event.repeat || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    const target = event.target;
    if (target instanceof HTMLElement
        && (target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(target.tagName))) return;
    const modalOpen = ["settingsOverlay", "confirmOverlay", "diagnosticsOverlay", "geofenceOverlay"]
      .some((id) => !$(id).classList.contains("hidden"));
    if (modalOpen) return;

    const key = event.key.toLowerCase();
    if (key === "/") {
      event.preventDefault();
      $("mapSearchInput").focus();
    } else if (key === "r") {
      event.preventDefault();
      refreshDashboard(true, true);
    } else if (key === "l" && !$("locateButton").disabled) {
      event.preventDefault();
      $("locateButton").click();
    } else if (key === "d") {
      event.preventDefault();
      setDrawerOpen(!$("appShell").classList.contains("drawer-open"));
    }
  });
  for (const eventName of ["pointerdown", "keydown", "touchstart"]) {
    document.addEventListener(eventName, resetInactivityTimer, { passive: true });
  }

  applyTheme(themePreference, false);
  function syncResponsivePanel(initial = false) {
    if (initial) {
      $("appShell").classList.remove("sidebar-collapsed");
      setDrawerOpen(false, false);
    }
    window.setTimeout(() => { if (map) map.invalidateSize(); }, 100);
  }
  syncResponsivePanel(true);
  window.addEventListener("resize", () => syncResponsivePanel(false), { passive: true });
  $("passwordInput").focus();
  restoreSession();
})();
