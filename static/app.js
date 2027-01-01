(() => {
  "use strict";

  const TOKEN_KEY = "pingrelay_dashboard_token";
  const LEGACY_TOKEN_KEY = "finetrack_dashboard_token";
  const $ = (id) => document.getElementById(id);
  let token = sessionStorage.getItem(TOKEN_KEY) || sessionStorage.getItem(LEGACY_TOKEN_KEY) || "";
  let configuredRefreshSeconds = null;
  let defaultMapZoom = 15;
  let currentStatus = null;
  let map = null;
  let marker = null;
  let lastMapReportAt = null;
  let lastMarkerState = null;
  let refreshTimer = null;
  let refreshInProgress = false;
  let toastTimer = null;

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

  function setConnection(online, message) {
    $("serviceDot").className = `status-dot ${online ? "status-online" : "status-offline"}`;
    $("serviceStatus").textContent = message;
  }

  function lockDashboard(message = "Enter the private access token to continue.") {
    token = "";
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(LEGACY_TOKEN_KEY);
    $("unlockError").textContent = message;
    $("unlockOverlay").classList.remove("hidden");
    $("tokenInput").value = "";
    setConnection(false, "Dashboard locked");
  }

  async function api(path, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("Authorization", `Bearer ${token}`);
    if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
    const response = await fetch(path, { ...options, headers, cache: "no-store" });
    let payload;
    try { payload = await response.json(); } catch { payload = { ok: false, error: `HTTP ${response.status}` }; }
    if (response.status === 401) {
      lockDashboard("The token was rejected. Check it and try again.");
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

  function initMap() {
    if (!window.L) {
      $("mapEmptyState").querySelector("strong").textContent = "Map library unavailable";
      $("mapEmptyState").querySelector("span").textContent = "Check your internet connection. Your location details and Google Maps link remain available when a report is received.";
      return;
    }
    map = L.map("map", { zoomControl: false, preferCanvas: true, scrollWheelZoom: true }).setView([20, 0], 2);
    L.tileLayer("https://tile.openstreetmap.org/{z}/{x}/{y}.png", {
      maxZoom: 19,
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors'
    }).addTo(map);
    L.control.zoom({ position: "bottomright" }).addTo(map);
    setTimeout(() => map && map.invalidateSize(), 100);
  }

  function freshnessStyle(state) {
    if (state === "available") return ["fresh", "RECENT REPORT"];
    if (state === "stale") return ["stale", "STALE REPORT"];
    if (state === "unavailable") return ["error", "SOURCE OFFLINE"];
    if (state === "waiting") return ["neutral", "WAITING"];
    return ["neutral", "NO DATA"];
  }

  function renderStatus(data) {
    currentStatus = data;
    const location = data.location || {};
    const report = location.report;
    $("deviceName").textContent = data.device_name || "PingRelay";
    $("recipientCount").textContent = `${data.recipient_count} configured`;
    $("deviceSubtitle").textContent = report
      ? (location.state === "stale" ? "Last known location · stale" : "Latest location report available")
      : (location.state === "unavailable" ? "Location source unavailable" : (location.message || "Waiting for first report"));
    $("lastChecked").textContent = data.checked_at ? new Date(data.checked_at).toLocaleString() : "—";
    defaultMapZoom = Number(data.map_zoom) || defaultMapZoom;
    const deviceStateClass = location.state === "unavailable"
      ? "status-offline"
      : report
        ? (location.state === "stale" ? "status-warning" : "status-online")
        : "status-idle";
    $("deviceDot").className = `status-dot ${deviceStateClass}`;

    const [style, pillText] = freshnessStyle(location.state);
    $("freshnessPill").className = `freshness-pill ${style}`;
    $("freshnessPill").textContent = pillText;

    if (report) {
      $("locationHeadline").textContent = location.state === "stale" ? "Last known position" : "Latest reported position";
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
      $("mapBottomAge").textContent = `Reported ${report.age_text}`;
      $("mapBottomLink").href = report.map_url;
      $("mapEmptyState").hidden = true;
      $("locateButton").disabled = false;
      $("sendButton").disabled = !location.can_send;
      $("sendButtonSub").textContent = location.can_send
        ? (location.state === "stale" ? "Send with a stale-location warning" : `Send to ${data.recipient_count} recipient(s)`)
        : (location.blocked_reason || "Sending is blocked by settings");
      $("mapSubtitle").textContent = report.last_reported_display;
      updateMapMarker(report, location.state);
    } else {
      $("locationHeadline").textContent = location.state === "unavailable"
        ? "Location source unavailable"
        : "Waiting for the first report";
      $("mapEmptyState").classList.toggle("state-unavailable", location.state === "unavailable");
      $("mapEmptyState").querySelector("strong").textContent = location.state === "unavailable"
        ? "Location source unavailable"
        : "Waiting for a location report";
      $("locationMessage").textContent = location.message || (location.state === "unavailable"
        ? "PingRelay cannot read the configured location source. Check the provider and Pi logs."
        : "PingRelay is ready and will display a position when the configured source provides its first report.");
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
      $("mapSubtitle").textContent = location.state === "unavailable" ? "Location source unavailable" : "Waiting for device data";
      $("lastChecked").textContent = data.checked_at ? new Date(data.checked_at).toLocaleString() : "—";
      if (marker && map) { map.removeLayer(marker); marker = null; }
      lastMapReportAt = null;
      lastMarkerState = null;
    }
  }

  function updateMapMarker(report, state = "available") {
    if (!map) return;
    const latLng = [report.latitude, report.longitude];
    const icon = L.divIcon({
      className: "custom-tracker-marker",
      html: '<div class="tracker-pin ' + (state === "stale" ? "stale" : "") + '"><span class="pin-pulse"></span></div>',
      iconSize: [40, 48],
      iconAnchor: [20, 44]
    });
    if (!marker) {
      marker = L.marker(latLng, { icon, keyboard: true, title: "PingRelay last reported location" }).addTo(map);
      marker.bindPopup(`<strong>${escapeHtml(report.device_name)}</strong><br>${escapeHtml(report.coordinates)}<br><small>${escapeHtml(report.last_reported_display)}</small>`);
      map.setView(latLng, defaultMapZoom, { animate: false });
      lastMapReportAt = report.last_reported_at;
    } else {
      marker.setLatLng(latLng);
      marker.setPopupContent(`<strong>${escapeHtml(report.device_name)}</strong><br>${escapeHtml(report.coordinates)}<br><small>${escapeHtml(report.last_reported_display)}</small>`);
      if (lastMarkerState !== state) marker.setIcon(icon);
      if (lastMapReportAt !== report.last_reported_at) {
        map.flyTo(latLng, Math.max(map.getZoom(), defaultMapZoom), { animate: true, duration: 0.8 });
        lastMapReportAt = report.last_reported_at;
      }
    }
    lastMarkerState = state;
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

  async function refreshDashboard(showErrors = false, manual = false) {
    if (!token || refreshInProgress) return;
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
        ? api("/api/refresh", { method: "POST", body: JSON.stringify({}) })
        : api("/api/status");
      const [status, history] = await Promise.all([statusRequest, api("/api/history")]);
      renderStatus(status);
      renderHistory(history.events);
      setConnection(true, `PingRelay online · ${status.smtp_ready ? "Email ready" : "Email needs setup"}`);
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
      if (error.message !== "Unauthorized") setConnection(false, "Cannot reach Raspberry Pi");
    } finally {
      refreshInProgress = false;
      if (manual && refreshButton) {
        refreshButton.disabled = false;
        refreshButton.classList.remove("is-loading");
        refreshButton.removeAttribute("aria-busy");
        refreshButton.title = "Check for the latest location report";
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

  async function loadSettings() {
    const result = await api("/api/settings");
    const s = result.settings;
    $("deviceNameInput").value = s.device_name;
    $("timezoneInput").value = s.timezone;
    $("maxAgeInput").value = s.max_age_minutes;
    $("stalePolicyInput").value = s.stale_policy;
    $("precisionInput").value = String(s.coordinate_precision);
    $("refreshInput").value = String(s.refresh_seconds);
    $("mapZoomInput").value = String(s.map_zoom);
    $("settingsSender").textContent = s.sender;
    $("recipientsInput").value = s.recipients.join(", ");
    $("subjectInput").value = s.subject;
    $("settingsError").textContent = "";
    $("settingsOverlay").classList.remove("hidden");
  }

  async function unlockWithToken(candidate) {
    token = candidate.trim();
    const result = await api("/api/status");
    sessionStorage.setItem(TOKEN_KEY, token);
    sessionStorage.removeItem(LEGACY_TOKEN_KEY);
    $("tokenInput").value = "";
    $("unlockOverlay").classList.add("hidden");
    renderStatus(result);
    setConnection(true, `Pi online · ${result.smtp_ready ? "SMTP ready" : "SMTP needs setup"}`);
    await refreshDashboard(false);
  }

  $("unlockForm").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter;
    button.disabled = true;
    $("unlockError").textContent = "Checking token…";
    try {
      await unlockWithToken($("tokenInput").value);
    } catch (error) {
      token = "";
      sessionStorage.removeItem(TOKEN_KEY);
      sessionStorage.removeItem(LEGACY_TOKEN_KEY);
      $("unlockError").textContent = error.message === "Unauthorized" ? "Token not accepted. Check the value and try again." : error.message;
    } finally {
      button.disabled = false;
    }
  });

  $("lockButton").addEventListener("click", () => lockDashboard("Dashboard locked. Enter your token to unlock it again."));
  $("mapRefreshButton").addEventListener("click", () => refreshDashboard(true, true));
  $("refreshActivity").addEventListener("click", () => refreshDashboard(true));
  $("locateButton").addEventListener("click", () => {
    const report = currentStatus?.location?.report;
    if (map && report) map.setView([report.latitude, report.longitude], Math.max(map.getZoom(), 15));
  });
  $("copyCoordinates").addEventListener("click", async () => {
    const value = currentStatus?.location?.report?.coordinates;
    if (!value) return;
    try {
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
      showToast("Coordinates copied", "success");
    } catch { showToast("Clipboard access is unavailable in this browser", "error"); }
  });

  $("sendButton").addEventListener("click", () => {
    if (!currentStatus?.location?.report || !currentStatus.location.can_send) return;
    const stale = currentStatus.location.state === "stale";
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
      const result = await api("/api/send", { method: "POST", body: JSON.stringify({ action: "send" }) });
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
      device_name: $("deviceNameInput").value.trim(),
      timezone: $("timezoneInput").value.trim(),
      max_age_minutes: Number($("maxAgeInput").value),
      stale_policy: $("stalePolicyInput").value,
      coordinate_precision: Number($("precisionInput").value),
      refresh_seconds: Number($("refreshInput").value),
      map_zoom: Number($("mapZoomInput").value),
      recipients,
      subject: $("subjectInput").value.trim()
    };
    try {
      await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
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

  document.addEventListener("visibilitychange", () => {
    if (!document.hidden && token) refreshDashboard(false, false);
  });

  initMap();
  if (token) {
    unlockWithToken(token).catch(() => {
      token = "";
      sessionStorage.removeItem(TOKEN_KEY);
      lockDashboard("Your saved session token was rejected. Enter it again.");
    });
  } else {
    lockDashboard();
  }
})();
