(function () {
  "use strict";

  // 1. Broadwell Gen8 VA-API Media Filter (H.264/VP8 <= 1080p hardware decode; block VP9/AV1)
  const BLOCKED_CODECS = /vp0?9|av01/i;
  const HIGH_RES = /height=(?:1[1-9]\d{2}|[2-9]\d{3,})/i;

  if (typeof MediaSource !== "undefined" && typeof MediaSource.isTypeSupported === "function") {
    const origIsSupported = MediaSource.isTypeSupported.bind(MediaSource);
    MediaSource.isTypeSupported = function (mime) {
      if (typeof mime === "string" && (BLOCKED_CODECS.test(mime) || HIGH_RES.test(mime))) {
        return false;
      }
      return origIsSupported(mime);
    };
  }

  if (typeof HTMLMediaElement !== "undefined" && HTMLMediaElement.prototype.canPlayType) {
    const origCanPlay = HTMLMediaElement.prototype.canPlayType;
    HTMLMediaElement.prototype.canPlayType = function (mime) {
      if (typeof mime === "string" && BLOCKED_CODECS.test(mime)) {
        return "";
      }
      return origCanPlay.call(this, mime);
    };
  }

  // 2. Offline Banner Suppression during initial 0-5s boot window
  try {
    Object.defineProperty(navigator, "onLine", {
      get: function () { return true; },
      configurable: true
    });
  } catch (_) {}

  // 3. 24px Multi-Tab Appliance Bar + Hotkeys (F1/Alt+1 = Jellyfin, F2/Alt+2 = Gmail, F3/Alt+3 = YouTube, F5/Alt+5 = Disc, F6/Alt+6 = Jukebox)
  const GMAIL_URL = "https://mail.google.com/";
  const YOUTUBE_URL = "https://www.youtube.com/";
  const MEDIA_URL = "http://debian.local:8096/web/#/home";
  const DISCOVER_URL = "http://debian.local:8095/#/discover";
  let isOnline = false;
  let hasRedirectedLive = false;
  let enabledFeatures = { media: true, discover: false, gmail: true, youtube: true, disc: true };

  function getRequestedTab() {
    try {
      if (typeof URLSearchParams !== "undefined") {
        return (new URLSearchParams(window.location.search).get("tab") || "").toLowerCase();
      }
    } catch (_) {}
    return "";
  }

  function isExplicitDiscTab() {
    return getRequestedTab() === "disc";
  }

  function maybeNavigateLive(preferredTab) {
    if (!isOnline || hasRedirectedLive) return;
    if (window.location.pathname !== "/app") return;
    if (!preferredTab && isExplicitDiscTab()) return;

    const effectiveTab = preferredTab || getRequestedTab();
    let target = "";
    let label = "";
    if ((effectiveTab === "media" || effectiveTab === "jellyfin") && enabledFeatures.media) {
      target = MEDIA_URL;
      label = "Jellyfin";
    } else if ((effectiveTab === "discover" || effectiveTab === "jukebox") && enabledFeatures.discover) {
      target = DISCOVER_URL;
      label = "Jukebox";
    } else if (effectiveTab === "youtube" && enabledFeatures.youtube) {
      target = YOUTUBE_URL;
      label = "YouTube";
    } else if (effectiveTab === "gmail" && enabledFeatures.gmail) {
      target = GMAIL_URL;
      label = "Gmail";
    } else if (!effectiveTab) {
      if (enabledFeatures.media) {
        target = MEDIA_URL;
        label = "Jellyfin";
      } else if (enabledFeatures.discover) {
        target = DISCOVER_URL;
        label = "Jukebox";
      } else if (enabledFeatures.gmail) {
        target = GMAIL_URL;
        label = "Gmail";
      } else if (enabledFeatures.youtube) {
        target = YOUTUBE_URL;
        label = "YouTube";
      }
    }
    if (!target) return;

    hasRedirectedLive = true;
    const g = document.getElementById("gmail-feed");
    const y = document.getElementById("youtube-feed");
    if (g && target === GMAIL_URL) {
      g.innerHTML = '<div class="mail-row"><b>Opening live ' + label + '...</b></div>';
    }
    if (y && target === YOUTUBE_URL) {
      y.innerHTML = '<div class="yt-card"><b>Opening live ' + label + '...</b></div>';
    }
    /* The extension navigates this tab itself (tabs.update) as soon as the network is
     * online. Only fall back to an in-page redirect if the page is still here afterwards,
     * otherwise both navigations race and the first one fails with net::ERR_ABORTED. */
    setTimeout(function () {
      if (window.location.pathname === "/app") window.location.href = target;
    }, 1500);
  }

  function switchTab(tabName) {
    if (tabName === "jellyfin") tabName = "media";
    if (tabName === "jukebox") tabName = "discover";
    if (isOnline && (tabName === "gmail" || tabName === "youtube" || tabName === "media" || tabName === "discover")) {
      hasRedirectedLive = false;
      maybeNavigateLive(tabName);
      return;
    }
    if (!document.getElementById("pane-" + tabName)) return;
    const tabs = ["media", "discover", "gmail", "youtube", "disc"];
    for (let i = 0; i < tabs.length; i++) {
      const name = tabs[i];
      const btn = document.getElementById("tab-btn-" + name);
      const pane = document.getElementById("pane-" + name);
      const active = name === tabName;
      if (btn) btn.classList.toggle("active", active);
      if (pane) {
        pane.classList.toggle("active", active);
        pane.style.visibility = active ? "visible" : "hidden";
        pane.style.pointerEvents = active ? "auto" : "none";
      }
    }
    if (tabName === "disc") {
      refreshDiscStatus();
    }
  }

  function setStatus(text, color) {
    const pill = document.getElementById("status-pill");
    if (!pill) return;
    pill.textContent = text;
    pill.style.color = color;
  }

  function setWifiStatus(ssid, signalPercent, signalDbm) {
    const el = document.getElementById("wifi-status");
    const textEl = document.getElementById("wifi-status-text") || el;
    if (!el || !textEl) return;
    if (ssid && signalPercent !== null && signalPercent !== undefined) {
      textEl.textContent = ssid + " (" + signalPercent + "%)";
      el.title = signalDbm !== null && signalDbm !== undefined
        ? (ssid + " (" + signalPercent + "%, " + signalDbm + " dBm)")
        : (ssid + " (" + signalPercent + "%)");
    } else if (ssid) {
      textEl.textContent = ssid;
      el.title = ssid;
    } else {
      textEl.textContent = "No Wi-Fi";
      el.title = "Wi-Fi Network & Signal";
    }
  }

  function updateClock() {
    const el = document.getElementById("topbar-clock");
    if (!el) return;
    try {
      el.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    } catch (_) {
      const d = new Date();
      el.textContent = String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
    }
  }

  function refreshTopbarStatus() {
    fetch("/__5s__/status")
      .then(function (r) { return r.json(); })
      .then(function (st) {
        if (st.features && typeof st.features === "object") {
          enabledFeatures = {
            media: st.features.media !== false,
            gmail: st.features.gmail !== false,
            youtube: st.features.youtube !== false,
            disc: st.features.disc !== false,
            discover: st.features.discover === true
          };
        }
        setWifiStatus(st.ssid, st.signal_percent, st.signal_dbm);
        isOnline = !!st.online;
        if (st.online) {
          setStatus("\u25CF Live", "#4ade80");
          maybeNavigateLive();
        } else {
          const msg = st.net_error ? ("\u25CF " + st.net_error) : "\u25CF Cached (Connecting...)";
          setStatus(msg, st.net_error ? "#f87171" : "#fbbf24");
        }
      })
      .catch(function () {});
  }

  function renderDiscState(data) {
    const titleEl = document.getElementById("disc-title");
    const capsEl = document.getElementById("disc-caps");
    const msgEl = document.getElementById("disc-msg");
    const playBtn = document.getElementById("btn-disc-play");
    const stopBtn = document.getElementById("btn-disc-stop");
    const ejectBtn = document.getElementById("btn-disc-eject");
    const discDot = document.getElementById("disc-tab-dot");
    if (!titleEl || !capsEl) return;

    if (!data || !data.drive_present) {
      titleEl.textContent = "No Optical Drive Detected";
      capsEl.textContent = "Waiting for built-in optical drive (/dev/sr0)...";
      if (playBtn) playBtn.disabled = true;
      if (stopBtn) stopBtn.disabled = true;
      if (ejectBtn) ejectBtn.disabled = true;
      if (discDot) discDot.hidden = true;
      return;
    }

    const dvdCap = data.supports_dvd ? "DVD: Supported" : "DVD: Unsupported";
    const bdCap = data.supports_bluray ? "Blu-ray: Supported" : "Blu-ray: Not supported (DVD-only drive)";
    const cssInfo = data.supports_dvd && data.libdvdcss_present === false
      ? " | DVD CSS: Not installed"
      : "";
    const keyInfo = data.supports_bluray
      ? (data.aacs_keydb_present ? " | AACS KEYDB.cfg: Ready" : " | AACS KEYDB.cfg: Not found")
      : "";

    if (data.disc_present) {
      const fmt = (data.media_type || "disc").toUpperCase();
      titleEl.textContent = (data.label || "Optical Disc") + " (" + fmt + ")";
      if (discDot) discDot.hidden = false;
    } else {
      titleEl.textContent = (data.model || "Optical Drive") + " \u2014 No Disc";
      if (discDot) discDot.hidden = true;
    }

    capsEl.textContent = (data.model || "Built-in Drive") + " \u2014 " + dvdCap + cssInfo + " | " + bdCap + keyInfo;

    const playableType = data.media_type === "dvd" || data.media_type === "bluray";
    const typeSupported =
      (data.media_type === "dvd" && data.supports_dvd) ||
      (data.media_type === "bluray" && data.supports_bluray);

    if (playBtn) playBtn.disabled = !(data.disc_present && playableType && typeSupported && !data.playing);
    if (stopBtn) stopBtn.disabled = !data.playing;
    if (ejectBtn) ejectBtn.disabled = !data.drive_present;

    if (msgEl) {
      if (data.playing) {
        msgEl.textContent = "Playing " + (data.playing_type || "").toUpperCase() + " fullscreen (press Esc or q to return)...";
      } else if (data.last_error) {
        msgEl.textContent = data.last_error;
      } else if (data.disc_present && data.media_type === "bluray" && !data.supports_bluray) {
        msgEl.textContent = "Blu-ray disc detected, but the built-in drive is DVD-only.";
      } else {
        msgEl.textContent = "";
      }
    }

    if (data.playing) {
      startDiscPoll();
    } else {
      stopDiscPoll();
    }
  }

  let discPollTimer = null;
  function startDiscPoll() {
    if (discPollTimer) return;
    discPollTimer = setInterval(refreshDiscStatus, 1500);
  }
  function stopDiscPoll() {
    if (!discPollTimer) return;
    clearInterval(discPollTimer);
    discPollTimer = null;
  }

  function refreshDiscStatus() {
    fetch("/__5s__/disc/status")
      .then(function (r) { return r.json(); })
      .then(renderDiscState)
      .catch(function () {});
  }

  function postDiscAction(endpoint) {
    const msgEl = document.getElementById("disc-msg");
    if (msgEl) msgEl.textContent = "Working...";
    fetch(endpoint, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: "{}"
    })
      .then(function (r) { return r.json(); })
      .then(function (res) {
        if (res.status) renderDiscState(res.status);
        if (!res.ok && res.message && msgEl) {
          msgEl.textContent = res.message;
        }
      })
      .catch(function (err) {
        if (msgEl) msgEl.textContent = "Request failed: " + err;
      });
  }

  function initUI() {
    const gmailBtn = document.getElementById("tab-btn-gmail");
    const ytBtn = document.getElementById("tab-btn-youtube");
    const discBtn = document.getElementById("tab-btn-disc");
    const mediaBtn = document.getElementById("tab-btn-media");
    const discoverBtn = document.getElementById("tab-btn-discover");
    if (gmailBtn) gmailBtn.addEventListener("click", function () { switchTab("gmail"); });
    if (ytBtn) ytBtn.addEventListener("click", function () { switchTab("youtube"); });
    if (discBtn) discBtn.addEventListener("click", function () { switchTab("disc"); });
    if (mediaBtn) mediaBtn.addEventListener("click", function () { switchTab("media"); });
    if (discoverBtn) discoverBtn.addEventListener("click", function () { switchTab("discover"); });

    const playBtn = document.getElementById("btn-disc-play");
    const stopBtn = document.getElementById("btn-disc-stop");
    const ejectBtn = document.getElementById("btn-disc-eject");
    if (playBtn) playBtn.addEventListener("click", function () { postDiscAction("/__5s__/disc/play"); });
    if (stopBtn) stopBtn.addEventListener("click", function () { postDiscAction("/__5s__/disc/stop"); });
    if (ejectBtn) ejectBtn.addEventListener("click", function () { postDiscAction("/__5s__/disc/eject"); });

    window.addEventListener("keydown", function (e) {
      if (e.key === "F1" || (e.altKey && e.key === "1")) {
        e.preventDefault();
        switchTab("media");
      } else if (e.key === "F2" || (e.altKey && e.key === "2")) {
        e.preventDefault();
        switchTab("gmail");
      } else if (e.key === "F3" || (e.altKey && e.key === "3")) {
        e.preventDefault();
        switchTab("youtube");
      } else if (e.key === "F5" || (e.altKey && e.key === "5")) {
        e.preventDefault();
        switchTab("disc");
      } else if (e.key === "F6" || (e.altKey && e.key === "6")) {
        e.preventDefault();
        switchTab("discover");
      } else if (e.key === "F12" || (e.altKey && (e.key === "d" || e.key === "D"))) {
        e.preventDefault();
        window.location.href = "/diag";
      }
    });

    if (typeof URLSearchParams !== "undefined") {
      const params = new URLSearchParams(window.location.search);
      const reqTab = params.get("tab");
      if (reqTab) {
        switchTab(reqTab);
      }
    }
    if (document.getElementById("pane-disc")) {
      refreshDiscStatus();
    }

    updateClock();
    setInterval(updateClock, 1000);
    refreshTopbarStatus();
    setInterval(refreshTopbarStatus, 3000);

    // 4. Live SSE Delta & Disc Listener
    if (typeof EventSource !== "undefined") {
      const es = new EventSource("/__5s__/events");
      es.addEventListener("delta", function (ev) {
        isOnline = true;
        setStatus("● Live", "#4ade80");
        try {
          const data = JSON.parse(ev.data);
          if (data.ssid !== undefined) {
            setWifiStatus(data.ssid, data.signal_percent, data.signal_dbm);
          }
          if (data.gmail_html) {
            const g = document.getElementById("gmail-feed");
            if (g) g.innerHTML = data.gmail_html;
          }
          if (data.youtube_html) {
            const y = document.getElementById("youtube-feed");
            if (y) y.innerHTML = data.youtube_html;
          }
        } catch (_) {}
        maybeNavigateLive();
      });
      es.addEventListener("net_status", function (ev) {
        try {
          const data = JSON.parse(ev.data);
          if (data.ssid !== undefined) {
            setWifiStatus(data.ssid, data.signal_percent, data.signal_dbm);
          }
          isOnline = !!data.online;
          if (data.online) {
            setStatus("● Live", "#4ade80");
            maybeNavigateLive();
          } else {
            const msg = data.error ? ("● " + data.error) : "● Offline";
            setStatus(msg, "#f87171");
          }
        } catch (_) {}
      });
      es.addEventListener("disc", function (ev) {
        try {
          renderDiscState(JSON.parse(ev.data));
        } catch (_) {}
      });
    }

    // 5. Shutdown Flush Hook
    window.addEventListener("5s-prepare-shutdown", function () {
      const g = document.getElementById("gmail-feed");
      const y = document.getElementById("youtube-feed");
      fetch("/__5s__/snapshot", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          gmail_html: g ? g.innerHTML : "",
          youtube_html: y ? y.innerHTML : ""
        })
      }).catch(function () {});
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initUI);
  } else {
    initUI();
  }
})();
