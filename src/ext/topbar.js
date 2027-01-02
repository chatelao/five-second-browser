(function () {
  "use strict";

  const BAR_HEIGHT = 34;
  const isLocalShell = window.location.hostname === "127.0.0.1";

  function sendSwitch(tab) {
    try {
      chrome.runtime.sendMessage({ type: "switch_tab", tab: tab });
    } catch (_) {}
  }

  function proxyGet(path, cb) {
    try {
      chrome.runtime.sendMessage({ type: "proxy_get", path: path }, function (resp) {
        if (cb) cb(resp && resp.ok ? resp.data : null);
      });
    } catch (_) {
      if (cb) cb(null);
    }
  }

  function proxyPost(path, body, cb) {
    try {
      chrome.runtime.sendMessage({ type: "proxy_post", path: path, body: body || {} }, function (resp) {
        if (cb) cb(resp || { ok: false });
      });
    } catch (_) {
      if (cb) cb({ ok: false });
    }
  }

  function extLog(level, message, extra) {
    try {
      chrome.runtime.sendMessage({ type: "app_log", level: level || "info", message: message, extra: extra || {} });
    } catch (_) {}
  }

  let toggleFamilyOverlay = function () {};
  let curVol = 80;
  let curMuted = false;
  let hwVolKeysDaemon = false;
  let syncTopbarVolUi = function () {};
  let volOsdTimer = null;
  let volRefreshTimer = null;

  function showVolumeOsd(vol, muted) {
    try {
      const root = document.fullscreenElement || document.webkitFullscreenElement || document.documentElement;
      if (!root) return;
      let osd = document.getElementById("fs-5s-vol-osd");
      if (!osd) {
        osd = document.createElement("div");
        osd.id = "fs-5s-vol-osd";
        osd.style.cssText = [
          "position:fixed", "top:48px", "left:50%", "transform:translateX(-50%)",
          "display:flex", "align-items:center", "gap:10px",
          "padding:8px 16px", "border-radius:999px",
          "background:rgba(15,23,42,0.92)", "color:#f8fafc",
          "border:1px solid rgba(255,255,255,0.18)",
          "box-shadow:0 8px 24px rgba(0,0,0,0.55)",
          "font:600 13px/1 system-ui,-apple-system,sans-serif",
          "z-index:2147483647", "pointer-events:none",
          "transition:opacity 0.18s ease"
        ].join(";");
      }
      if (osd.parentNode !== root) {
        root.appendChild(osd);
      }
      const eff = muted ? 0 : Math.max(0, Math.min(100, Number(vol) || 0));
      const icon = muted || eff === 0 ? "\uD83D\uDD07" : (eff < 45 ? "\uD83D\uDD09" : "\uD83D\uDD0A");
      const label = muted ? "Muted" : (eff + "%");
      osd.innerHTML =
        "<span style='font-size:15px;'>" + icon + "</span>" +
        "<div style='width:110px;height:6px;border-radius:999px;background:rgba(255,255,255,0.18);overflow:hidden;'>" +
        "<div style='width:" + eff + "%;height:100%;background:" + (muted ? "#ef4444" : "#3b82f6") + ";border-radius:999px;'></div>" +
        "</div>" +
        "<span style='min-width:42px;text-align:right;font-variant-numeric:tabular-nums;'>" + label + "</span>";
      osd.style.opacity = "1";
      osd.style.display = "flex";
      if (volOsdTimer) clearTimeout(volOsdTimer);
      volOsdTimer = setTimeout(function () {
        if (osd) osd.style.opacity = "0";
      }, 1600);
    } catch (_) {}
  }

  function applyHwVolume(vol, muted, showOsd) {
    if (typeof vol === "number" && !Number.isNaN(vol)) {
      curVol = Math.max(0, Math.min(100, Math.round(vol)));
    }
    if (typeof muted === "boolean") {
      curMuted = muted;
    }
    syncTopbarVolUi(curVol, curMuted);
    if (showOsd) {
      showVolumeOsd(curVol, curMuted);
    }
  }

  function refreshVolumeStatus(showOsd) {
    proxyGet("/__5s__/hw/status", function (hw) {
      if (!hw) return;
      if (typeof hw.hw_vol_keys === "boolean") {
        hwVolKeysDaemon = hw.hw_vol_keys;
      }
      applyHwVolume(hw.volume, hw.muted, !!showOsd);
    });
  }

  function handleHardwareVolumeKey(action) {
    if (hwVolKeysDaemon) {
      // 5s-init already invoked amixer on the evdev key; read back exact ALSA level for OSD/slider.
      if (volRefreshTimer) clearTimeout(volRefreshTimer);
      volRefreshTimer = setTimeout(function () {
        refreshVolumeStatus(true);
      }, 65);
      return;
    }
    const payload = action === "up" ? { delta: 5 } : (action === "down" ? { delta: -5 } : { mute: "toggle" });
    proxyPost("/__5s__/hw/volume", payload, function (res) {
      if (res && res.data && typeof res.data.volume === "number") {
        applyHwVolume(res.data.volume, !!res.data.muted, true);
      } else {
        refreshVolumeStatus(true);
      }
    });
  }

  window.addEventListener("keydown", function (e) {
    if (e.key === "AudioVolumeUp" || e.code === "AudioVolumeUp" || e.code === "VolumeUp") {
      e.preventDefault();
      e.stopPropagation();
      handleHardwareVolumeKey("up");
      return;
    } else if (e.key === "AudioVolumeDown" || e.code === "AudioVolumeDown" || e.code === "VolumeDown") {
      e.preventDefault();
      e.stopPropagation();
      handleHardwareVolumeKey("down");
      return;
    } else if (e.key === "AudioVolumeMute" || e.code === "AudioVolumeMute" || e.code === "VolumeMute") {
      e.preventDefault();
      e.stopPropagation();
      handleHardwareVolumeKey("mute");
      return;
    } else if (e.key === "F1" || (e.altKey && e.key === "1")) {
      e.preventDefault();
      sendSwitch("media");
    } else if (e.key === "F2" || (e.altKey && e.key === "2")) {
      e.preventDefault();
      sendSwitch("gmail");
    } else if (e.key === "F3" || (e.altKey && e.key === "3")) {
      e.preventDefault();
      sendSwitch("youtube");
    } else if (e.key === "F4" || (e.altKey && e.key === "4")) {
      e.preventDefault();
      toggleFamilyOverlay();
    } else if (e.key === "F5" || (e.altKey && e.key === "5")) {
      e.preventDefault();
      sendSwitch("disc");
    } else if (e.key === "F6" || (e.altKey && e.key === "6")) {
      e.preventDefault();
      sendSwitch("discover");
    } else if (e.key === "F12" || (e.altKey && (e.key === "d" || e.key === "D"))) {
      e.preventDefault();
      sendSwitch("diag");
    } else if (e.ctrlKey && !e.altKey && ["n", "N", "t", "T", "w", "W"].includes(e.key)) {
      e.preventDefault();
    } else if (e.ctrlKey && e.shiftKey && ["i", "I", "j", "J", "c", "C"].includes(e.key)) {
      e.preventDefault();
    }
  }, true);

  if (isLocalShell) {
    function bindLocalTabs() {
      const g = document.getElementById("tab-btn-gmail");
      const y = document.getElementById("tab-btn-youtube");
      const d = document.getElementById("tab-btn-disc");
      const m = document.getElementById("tab-btn-media");
      const discov = document.getElementById("tab-btn-discover");
      if (g) g.addEventListener("click", function () { sendSwitch("gmail"); });
      if (y) y.addEventListener("click", function () { sendSwitch("youtube"); });
      if (d) d.addEventListener("click", function () { sendSwitch("disc"); });
      if (m) m.addEventListener("click", function () { sendSwitch("media"); });
      if (discov) discov.addEventListener("click", function () { sendSwitch("discover"); });
    }
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", bindLocalTabs, { once: true });
    } else {
      bindLocalTabs();
    }
    return;
  }

  const host = window.location.hostname;
  const isYouTube = host.indexOf("youtube.com") !== -1;
  const isYouTubeTv = isYouTube && window.location.pathname.indexOf("/tv") === 0;
  const isGmail = host.indexOf("mail.google.com") !== -1;
  const isDiscover = host.indexOf("debian.local") !== -1 && window.location.port === "8095";
  const isMedia = host.indexOf("debian.local") !== -1 && window.location.port !== "8095";

  // Inject per-site layout offset immediately at document_start so fixed headers never clip.
  function injectOffsetStyle() {
    if (document.getElementById("fs-5s-offset-style")) return;
    const style = document.createElement("style");
    style.id = "fs-5s-offset-style";

    let siteCss = "";
    if (isYouTubeTv) {
      siteCss = "body { padding-top: var(--fs-5s-bar-h) !important; box-sizing: border-box !important; }";
    } else if (isYouTube) {
      siteCss = [
        "ytd-masthead, #masthead-container.ytd-app, ytd-masthead#masthead { top: var(--fs-5s-bar-h) !important; }",
        "#frosted-glass, #frosted-glass.with-chipbar { top: var(--fs-5s-bar-h) !important; }",
        "tp-yt-app-drawer#guide, ytd-mini-guide-renderer { top: var(--fs-5s-bar-h) !important; height: calc(100vh - var(--fs-5s-bar-h)) !important; }",
        "ytd-app { margin-top: var(--fs-5s-bar-h) !important; }"
      ].join("\n");
    } else if (isGmail) {
      siteCss = [
        "html { height: calc(100% - var(--fs-5s-bar-h)) !important; margin-top: var(--fs-5s-bar-h) !important; box-sizing: border-box !important; }",
        "body { height: 100% !important; }"
      ].join("\n");
    } else {
      siteCss = "html { padding-top: var(--fs-5s-bar-h) !important; box-sizing: border-box !important; }";
    }

    style.textContent = [
      ":root { --fs-5s-bar-h: " + BAR_HEIGHT + "px; }",
      "html.fs-5s-fullscreen, html:has(:fullscreen) { --fs-5s-bar-h: 0px !important; }",
      "html.fs-5s-fullscreen #fs-5s-topbar, html:has(:fullscreen) #fs-5s-topbar { display: none !important; }",
      siteCss
    ].join("\n");

    const target = document.head || document.documentElement;
    if (target) {
      target.appendChild(style);
    }
  }

  injectOffsetStyle();

  function syncFullscreenState() {
    const fs = !!(document.fullscreenElement || document.webkitFullscreenElement);
    if (document.documentElement) {
      document.documentElement.classList.toggle("fs-5s-fullscreen", fs);
    }
  }

  document.addEventListener("fullscreenchange", syncFullscreenState);
  document.addEventListener("webkitfullscreenchange", syncFullscreenState);

  const ICONS = {
    gmail: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="1.75" y="3" width="12.5" height="10" rx="1.5"/><path d="M2 4l6 4.5L14 4"/></svg>',
    youtube: '<svg viewBox="0 0 16 16" fill="currentColor"><path d="M5.5 3.8v8.4L12.5 8l-7-4.2z"/></svg>',
    disc: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5"><circle cx="8" cy="8" r="6"/><circle cx="8" cy="8" r="1.8"/></svg>',
    media: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="12" height="9" rx="1.5"/><path d="M6 14h4"/><path d="M8 12v2"/></svg>',
    discover: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"><path d="M6 12V4l7-1.5V10.5"/><circle cx="4.5" cy="12" r="1.5"/><circle cx="11.5" cy="10.5" r="1.5"/></svg>',
    wifi: '<svg viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"><path d="M2.2 6.2a8.5 8.5 0 0 1 11.6 0"/><path d="M4.6 8.9a5.2 5.2 0 0 1 6.8 0"/><circle cx="8" cy="12" r="1" fill="currentColor" stroke="none"/></svg>'
  };

  function mountBar() {
    if (document.getElementById("fs-5s-topbar") || !document.documentElement) return;
    injectOffsetStyle();

    const hostEl = document.createElement("div");
    hostEl.id = "fs-5s-topbar";
    hostEl.style.cssText = [
      "all:initial",
      "position:fixed",
      "top:0",
      "left:0",
      "right:0",
      "height:" + BAR_HEIGHT + "px",
      "z-index:2147483647",
      "display:block",
      "pointer-events:auto"
    ].join(";");

    const shadow = hostEl.attachShadow({ mode: "open" });
    const activeTab = isYouTube ? "youtube" : (isDiscover ? "discover" : (isMedia ? "media" : "gmail"));

    const style = document.createElement("style");
    style.textContent = [
      ":host { all: initial; display: block; }",
      ".bar { height: " + BAR_HEIGHT + "px; background: #0f172a; border-bottom: 1px solid rgba(255, 255, 255, 0.08); color: #e2e8f0; display: flex; align-items: center; justify-content: space-between; padding: 0 10px; box-sizing: border-box; font-family: system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif; font-size: 12px; user-select: none; }",
      ".tabs { display: flex; align-items: center; gap: 6px; }",
      ".tab-btn { display: inline-flex; align-items: center; gap: 6px; height: 24px; padding: 0 10px; border: 1px solid transparent; border-radius: 6px; background: rgba(255, 255, 255, 0.06); color: #cbd5e1; font-family: inherit; font-size: 12px; font-weight: 500; cursor: pointer; transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease; outline: none; }",
      ".tab-btn:hover { background: rgba(255, 255, 255, 0.12); color: #f8fafc; }",
      ".tab-btn.active { background: #2563eb; border-color: rgba(255, 255, 255, 0.15); color: #ffffff; font-weight: 600; box-shadow: 0 1px 2px rgba(0, 0, 0, 0.25); }",
      ".tab-btn svg, .wifi svg { width: 14px; height: 14px; flex-shrink: 0; display: block; }",
      "kbd { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 10px; line-height: 1; padding: 2px 5px; border-radius: 4px; background: rgba(0, 0, 0, 0.25); border: 1px solid rgba(255, 255, 255, 0.12); color: inherit; opacity: 0.85; }",
      ".right { display: flex; align-items: center; gap: 10px; }",
      ".wifi { display: inline-flex; align-items: center; gap: 5px; color: #94a3b8; font-size: 11px; white-space: nowrap; }",
      ".clock { color: #e2e8f0; font-size: 11px; font-variant-numeric: tabular-nums; white-space: nowrap; }",
      ".diag-btn { display: inline-flex; align-items: center; gap: 4px; height: 22px; padding: 0 8px; border-radius: 5px; border: 1px solid rgba(255, 255, 255, 0.1); background: transparent; color: #94a3b8; font-family: inherit; font-size: 11px; cursor: pointer; transition: background 0.15s ease, color 0.15s ease; }",
      ".diag-btn:hover { background: rgba(255, 255, 255, 0.08); color: #e2e8f0; }",
      ".qr-btn { display: inline-flex; align-items: center; gap: 5px; height: 22px; padding: 0 9px; border-radius: 5px; border: 1px solid rgba(239, 68, 68, 0.45); background: rgba(239, 68, 68, 0.16); color: #fecaca; font-family: inherit; font-size: 11px; font-weight: 600; cursor: pointer; transition: background 0.15s ease; }",
      ".qr-btn:hover { background: rgba(239, 68, 68, 0.3); color: #ffffff; }",
      ".pill { display: inline-flex; align-items: center; gap: 5px; font-size: 11px; font-weight: 500; color: #4ade80; padding: 2px 8px; border-radius: 999px; background: rgba(74, 222, 128, 0.1); border: 1px solid rgba(74, 222, 128, 0.2); white-space: nowrap; }",
      ".pill.offline { color: #f87171; background: rgba(248, 113, 113, 0.1); border-color: rgba(248, 113, 113, 0.2); }",
      ".dot { width: 6px; height: 6px; border-radius: 50%; background: currentColor; }",
      ".vol-wrap { display: inline-flex; align-items: center; gap: 5px; height: 22px; padding: 0 7px; border-radius: 5px; border: 1px solid rgba(255, 255, 255, 0.1); background: rgba(255, 255, 255, 0.04); }",
      ".vol-btn { background: none; border: none; color: #cbd5e1; cursor: pointer; padding: 0; font-size: 13px; line-height: 1; display: inline-flex; align-items: center; }",
      ".vol-btn:hover { color: #ffffff; }",
      ".vol-slider { width: 68px; height: 4px; accent-color: #3b82f6; cursor: pointer; margin: 0; }",
      ".vol-pct { color: #cbd5e1; font-size: 11px; min-width: 28px; text-align: right; font-variant-numeric: tabular-nums; }"
    ].join("\n");

    const bar = document.createElement("div");
    bar.className = "bar";

    function mkBtn(id, iconSvg, label, keyHint, tab) {
      const b = document.createElement("button");
      b.id = id;
      b.type = "button";
      b.className = tab === activeTab ? "tab-btn active" : "tab-btn";
      b.innerHTML = iconSvg + "<span>" + label + "</span><kbd>" + keyHint + "</kbd>";
      b.addEventListener("click", function () { sendSwitch(tab); });
      return b;
    }

    const left = document.createElement("div");
    left.className = "tabs";
    const btnMedia = mkBtn("fs-5s-media", ICONS.media, "Jellyfin", "F1", "media");
    const btnDiscover = mkBtn("fs-5s-discover", ICONS.discover, "Jukebox", "F6", "discover");
    btnDiscover.style.display = "none";
    const btnGmail = mkBtn("fs-5s-gmail", ICONS.gmail, "Gmail", "F2", "gmail");
    const btnYt = mkBtn("fs-5s-yt", ICONS.youtube, "YouTube", "F3", "youtube");
    const btnDisc = mkBtn("fs-5s-disc", ICONS.disc, "Disc", "F5", "disc");
    left.appendChild(btnMedia);
    left.appendChild(btnDiscover);
    left.appendChild(btnGmail);
    left.appendChild(btnYt);
    left.appendChild(btnDisc);

    try {
      chrome.runtime.sendMessage({ type: "get_features" }, function (resp) {
        if (resp && resp.features) {
          if (resp.features.media === false) btnMedia.style.display = "none";
          if (resp.features.discover === true) btnDiscover.style.display = "";
          if (resp.features.gmail === false) btnGmail.style.display = "none";
          if (resp.features.youtube === false) btnYt.style.display = "none";
          if (resp.features.disc === false) btnDisc.style.display = "none";
        }
      });
    } catch (_) {}

    const right = document.createElement("div");
    right.id = "fs-5s-right";
    right.className = "right";

    const profBtn = document.createElement("button");
    profBtn.id = "fs-5s-profile-btn";
    profBtn.type = "button";
    profBtn.className = "diag-btn";
    profBtn.innerHTML = '<span id="fs-5s-prof-dot" style="width:7px;height:7px;border-radius:50%;background:#3b82f6;display:inline-block;"></span><span id="fs-5s-prof-name">Standard</span><kbd>F4</kbd>';
    profBtn.title = "Switch Family Profile / Device Controls (F4)";
    const profDotEl = profBtn.querySelector("#fs-5s-prof-dot");
    const profNameEl = profBtn.querySelector("#fs-5s-prof-name");

    const batEl = document.createElement("div");
    batEl.id = "fs-5s-battery";
    batEl.className = "wifi";
    batEl.style.display = "none";

    const wifiEl = document.createElement("div");
    wifiEl.id = "fs-5s-wifi";
    wifiEl.className = "wifi";
    wifiEl.innerHTML = ICONS.wifi + '<span id="fs-5s-wifi-text">Wi-Fi</span>';
    const wifiTextEl = wifiEl.querySelector("#fs-5s-wifi-text");

    const clockEl = document.createElement("div");
    clockEl.id = "fs-5s-clock";
    clockEl.className = "clock";
    clockEl.textContent = "--:--";
    clockEl.title = "Local Time";

    const diagBtn = document.createElement("button");
    diagBtn.type = "button";
    diagBtn.className = "diag-btn";
    diagBtn.innerHTML = "<span>Diag</span><kbd>F12</kbd>";
    diagBtn.addEventListener("click", function () { sendSwitch("diag"); });

    const pill = document.createElement("div");
    pill.id = "fs-5s-pill";
    pill.className = "pill";
    pill.innerHTML = '<span class="dot"></span><span id="fs-5s-pill-text">Live</span>';
    const pillTextEl = pill.querySelector("#fs-5s-pill-text");

    let ytQrCard = null;
    if (isYouTube) {
      const ytModeBtn = document.createElement("button");
      ytModeBtn.id = "fs-5s-yt-qr-btn";
      ytModeBtn.type = "button";
      ytModeBtn.className = "qr-btn";
      if (isYouTubeTv) {
        ytModeBtn.textContent = "Desktop YouTube";
        ytModeBtn.title = "Switch back to Desktop YouTube";
        ytModeBtn.addEventListener("click", function () {
          extLog("info", "YouTube: switching from TV mode to Desktop");
          window.location.href = "https://www.youtube.com/?app=desktop";
        });
      } else {
        ytModeBtn.textContent = "Phone / QR Login";
        ytModeBtn.title = "Connect YouTube with Phone / QR-Code (YouTube TV mode)";
        ytModeBtn.addEventListener("click", function () {
          if (ytQrCard) {
            ytQrCard.style.display = ytQrCard.style.display === "none" ? "block" : "none";
          } else {
            window.location.href = "https://www.youtube.com/tv";
          }
        });
      }
      right.appendChild(ytModeBtn);
    }

    const volWrap = document.createElement("div");
    volWrap.id = "fs-5s-vol-wrap";
    volWrap.className = "vol-wrap";
    volWrap.title = "System Volume";
    volWrap.innerHTML =
      '<button id="fs-5s-top-vol-mute" type="button" class="vol-btn" title="Mute / Unmute">\uD83D\uDD0A</button>' +
      '<input id="fs-5s-top-vol" class="vol-slider" type="range" min="0" max="100" value="' + curVol + '" aria-label="Volume" />' +
      '<span id="fs-5s-top-vol-pct" class="vol-pct">' + curVol + '%</span>';
    const topVolMuteBtn = volWrap.querySelector("#fs-5s-top-vol-mute");
    const topVolSlider = volWrap.querySelector("#fs-5s-top-vol");
    const topVolPctEl = volWrap.querySelector("#fs-5s-top-vol-pct");

    syncTopbarVolUi = function (vol, muted) {
      const eff = muted ? 0 : vol;
      if (topVolMuteBtn) {
        topVolMuteBtn.textContent = (muted || eff === 0) ? "\uD83D\uDD07" : (eff < 45 ? "\uD83D\uDD09" : "\uD83D\uDD0A");
      }
      if (topVolSlider) {
        topVolSlider.value = String(eff);
      }
      if (topVolPctEl) {
        topVolPctEl.textContent = muted ? "Mute" : (vol + "%");
      }
      const ovVol = overlay.querySelector("#fs-5s-vol");
      if (ovVol) {
        ovVol.value = String(eff);
      }
    };

    let volInputTimer = null;
    if (topVolMuteBtn) {
      topVolMuteBtn.addEventListener("click", function () {
        proxyPost("/__5s__/hw/volume", { mute: "toggle" }, function (res) {
          if (res && res.data && typeof res.data.volume === "number") {
            applyHwVolume(res.data.volume, !!res.data.muted, false);
          } else {
            refreshVolumeStatus(false);
          }
        });
      });
    }
    if (topVolSlider) {
      topVolSlider.addEventListener("input", function () {
        const v = Number(topVolSlider.value);
        applyHwVolume(v, v === 0, false);
        if (volInputTimer) clearTimeout(volInputTimer);
        volInputTimer = setTimeout(function () {
          proxyPost("/__5s__/hw/volume", { percent: v }, function (res) {
            if (res && res.data && typeof res.data.volume === "number") {
              applyHwVolume(res.data.volume, !!res.data.muted, false);
            }
          });
        }, 70);
      });
      topVolSlider.addEventListener("change", function () {
        if (volInputTimer) clearTimeout(volInputTimer);
        const v = Number(topVolSlider.value);
        proxyPost("/__5s__/hw/volume", { percent: v }, function (res) {
          if (res && res.data && typeof res.data.volume === "number") {
            applyHwVolume(res.data.volume, !!res.data.muted, false);
          }
        });
      });
    }

    right.appendChild(volWrap);
    right.appendChild(profBtn);
    right.appendChild(batEl);
    right.appendChild(wifiEl);
    right.appendChild(clockEl);
    right.appendChild(diagBtn);
    right.appendChild(pill);

    if (isYouTube && !isYouTubeTv) {
      ytQrCard = document.createElement("div");
      ytQrCard.id = "fs-5s-yt-qr-card";
      ytQrCard.style.cssText = [
        "position:fixed", "top:" + (BAR_HEIGHT + 12) + "px", "right:14px", "width:340px",
        "background:#0f172a", "color:#f1f5f9", "border:1px solid rgba(239,68,68,0.45)",
        "border-radius:12px", "padding:14px 16px", "box-shadow:0 16px 36px rgba(0,0,0,0.7)",
        "z-index:2147483647", "font:13px/1.45 system-ui,-apple-system,sans-serif", "display:none"
      ].join(";");
      ytQrCard.innerHTML = [
        "<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;'>",
        "<b style='font-size:14px;color:#fff;'>Connect YouTube via Phone / QR-Code</b>",
        "<button id='fs-5s-yt-qr-close' type='button' style='background:none;border:none;color:#94a3b8;cursor:pointer;font-size:15px;padding:0 2px;'>\u2715</button>",
        "</div>",
        "<div style='color:#cbd5e1;font-size:12px;margin-bottom:12px;'>Sign in with a QR-Code / 8-digit code (<b>yt.be/activate</b>) or cast directly from your phone using YouTube TV mode.</div>",
        "<div style='display:flex;flex-direction:column;gap:8px;'>",
        "<button id='fs-5s-yt-open-tv' type='button' style='padding:9px 12px;border:none;border-radius:7px;background:#dc2626;color:#fff;font-weight:600;font-size:13px;cursor:pointer;'>Open QR-Code / Phone Connect</button>",
        "<div style='display:flex;gap:8px;'>",
        "<button id='fs-5s-yt-std-login' type='button' style='flex:1;padding:7px 10px;border:1px solid #334155;border-radius:7px;background:#1e293b;color:#e2e8f0;font-size:12px;cursor:pointer;'>Google Sign-In</button>",
        "<button id='fs-5s-yt-dismiss' type='button' style='padding:7px 10px;border:1px solid #334155;border-radius:7px;background:transparent;color:#94a3b8;font-size:12px;cursor:pointer;'>Later</button>",
        "</div></div>"
      ].join("");

      function dismissYtCard() {
        ytQrCard.style.display = "none";
        try { sessionStorage.setItem("fs5s_yt_qr_dismissed", "1"); } catch (_) {}
      }
      ytQrCard.querySelector("#fs-5s-yt-qr-close").addEventListener("click", dismissYtCard);
      ytQrCard.querySelector("#fs-5s-yt-dismiss").addEventListener("click", dismissYtCard);
      ytQrCard.querySelector("#fs-5s-yt-open-tv").addEventListener("click", function () {
        extLog("info", "YouTube: opening TV mode for QR-code / phone pairing");
        window.location.href = "https://www.youtube.com/tv";
      });
      ytQrCard.querySelector("#fs-5s-yt-std-login").addEventListener("click", function () {
        extLog("info", "YouTube: opening standard Google Sign-In");
        window.location.href = "https://accounts.google.com/ServiceLogin?service=youtube&continue=" + encodeURIComponent("https://www.youtube.com/");
      });
    }

    const overlay = document.createElement("div");
    overlay.id = "fs-5s-overlay";
    overlay.style.cssText = [
      "position:fixed", "top:" + (BAR_HEIGHT + 6) + "px", "right:10px", "width:320px",
      "background:#0f172a", "color:#f1f5f9", "border:1px solid rgba(255,255,255,0.14)",
      "border-radius:10px", "padding:12px", "box-shadow:0 12px 30px rgba(0,0,0,0.65)",
      "z-index:2147483647", "font:13px/1.4 system-ui,-apple-system,sans-serif", "display:none"
    ].join(";");

    function renderOverlay() {
      overlay.innerHTML = "<div style='color:#94a3b8;font-size:12px;'>Loading...</div>";
      proxyGet("/__5s__/profiles", function (pdata) {
        proxyGet("/__5s__/hw/status", function (hw) {
          const profiles = (pdata && pdata.profiles) || [];
          const activeId = (pdata && pdata.active_id) || "p1";
          let html = "<div style='display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;'>";
          html += "<b style='font-size:13px;'>Family Profiles (" + profiles.length + "/5)</b>";
          html += "<button id='fs-5s-ov-close' style='background:none;border:none;color:#94a3b8;cursor:pointer;font-size:14px;'>\u2715</button></div>";
          html += "<div style='display:flex;flex-direction:column;gap:6px;margin-bottom:10px;'>";
          for (const p of profiles) {
            const isAct = p.id === activeId;
            const lock = p.has_pin ? " \uD83D\uDD12" : "";
            html += "<button class='fs-5s-p-item' data-id='" + p.id + "' data-pin='" + (p.has_pin ? "1" : "0") + "' style='display:flex;align-items:center;justify-content:space-between;padding:7px 10px;border-radius:6px;border:1px solid " + (isAct ? "#3b82f6" : "#334155") + ";background:" + (isAct ? "#1e3a8a" : "#1e293b") + ";color:#fff;cursor:pointer;text-align:left;'>";
            html += "<span><span style='display:inline-block;width:10px;height:10px;border-radius:50%;background:" + (p.color || "#3b82f6") + ";margin-right:8px;'></span>" + p.name + lock + "</span>";
            html += "<span style='font-size:11px;color:#93c5fd;'>" + (isAct ? "Active" : "Switch") + "</span></button>";
          }
          html += "</div>";
          if (profiles.length < 5) {
            html += "<div style='display:flex;gap:6px;margin-bottom:10px;'>";
            html += "<input id='fs-5s-new-name' placeholder='New member name' maxlength='24' style='flex:1;padding:5px 8px;border-radius:5px;border:1px solid #334155;background:#1e293b;color:#fff;font-size:12px;' />";
            html += "<input id='fs-5s-new-pin' placeholder='PIN (opt)' maxlength='4' style='width:68px;padding:5px 6px;border-radius:5px;border:1px solid #334155;background:#1e293b;color:#fff;font-size:12px;' />";
            html += "<button id='fs-5s-add-prof' style='padding:5px 10px;border:none;border-radius:5px;background:#2563eb;color:#fff;cursor:pointer;font-size:12px;'>Add</button>";
            html += "</div>";
          }
          const vol = hw && typeof hw.volume === "number" ? hw.volume : 80;
          const bri = hw && typeof hw.brightness === "number" ? hw.brightness : 80;
          html += "<div style='border-top:1px solid #334155;padding-top:8px;margin-top:4px;font-size:12px;'>";
          html += "<div style='display:flex;align-items:center;justify-content:space-between;margin-bottom:6px;'><span>Volume</span><input id='fs-5s-vol' type='range' min='0' max='100' value='" + vol + "' style='width:170px;'/></div>";
          html += "<div style='display:flex;align-items:center;justify-content:space-between;margin-bottom:8px;'><span>Brightness</span><input id='fs-5s-bri' type='range' min='10' max='100' value='" + bri + "' style='width:170px;'/></div>";
          if (hw && typeof hw.overlay_usage_pct === "number" && hw.overlay_usage_pct >= 85) {
            html += "<div style='color:#fbbf24;font-size:11px;margin-bottom:6px;'>Storage " + hw.overlay_usage_pct + "% full</div>";
          }
          html += "<div style='display:flex;gap:8px;justify-content:flex-end;'>";
          html += "<button id='fs-5s-reboot' style='padding:5px 10px;border:none;border-radius:5px;background:#475569;color:#fff;cursor:pointer;font-size:12px;'>Reboot</button>";
          html += "<button id='fs-5s-poweroff' style='padding:5px 10px;border:none;border-radius:5px;background:#dc2626;color:#fff;cursor:pointer;font-size:12px;'>Power Off</button>";
          html += "</div></div>";
          overlay.innerHTML = html;

          const closeBtn = overlay.querySelector("#fs-5s-ov-close");
          if (closeBtn) closeBtn.addEventListener("click", function () { overlay.style.display = "none"; });

          overlay.querySelectorAll(".fs-5s-p-item").forEach(function (btn) {
            btn.addEventListener("click", function () {
              const id = btn.getAttribute("data-id");
              if (id === activeId) { overlay.style.display = "none"; return; }
              let pin = "";
              if (btn.getAttribute("data-pin") === "1") {
                pin = window.prompt("Enter 4-digit PIN:") || "";
                if (!pin) return;
              }
              proxyPost("/__5s__/profiles/switch", { id: id, pin: pin }, function (res) {
                if (!res || !res.ok) {
                  window.alert((res && res.data && res.data.error) || "Profile switch failed");
                } else {
                  overlay.style.display = "none";
                }
              });
            });
          });

          const addBtn = overlay.querySelector("#fs-5s-add-prof");
          if (addBtn) {
            addBtn.addEventListener("click", function () {
              const nm = (overlay.querySelector("#fs-5s-new-name").value || "").trim();
              const pn = (overlay.querySelector("#fs-5s-new-pin").value || "").trim();
              if (!nm) return;
              proxyPost("/__5s__/profiles/save", { name: nm, pin: pn }, function (res) {
                if (res && res.ok) renderOverlay();
                else window.alert((res && res.data && res.data.error) || "Could not add profile");
              });
            });
          }

          const volEl = overlay.querySelector("#fs-5s-vol");
          if (volEl) volEl.addEventListener("change", function () { proxyPost("/__5s__/hw/volume", { percent: Number(volEl.value) }); });
          const briEl = overlay.querySelector("#fs-5s-bri");
          if (briEl) briEl.addEventListener("change", function () { proxyPost("/__5s__/hw/brightness", { percent: Number(briEl.value) }); });
          const rebBtn = overlay.querySelector("#fs-5s-reboot");
          if (rebBtn) rebBtn.addEventListener("click", function () {
            if (window.confirm("Reboot laptop now?")) proxyPost("/__5s__/hw/power", { action: "reboot" });
          });
          const pwrBtn = overlay.querySelector("#fs-5s-poweroff");
          if (pwrBtn) pwrBtn.addEventListener("click", function () {
            if (window.confirm("Power off laptop now?")) proxyPost("/__5s__/hw/power", { action: "poweroff" });
          });
        });
      });
    }

    toggleFamilyOverlay = function () {
      if (overlay.style.display === "none") {
        overlay.style.display = "block";
        renderOverlay();
      } else {
        overlay.style.display = "none";
      }
    };
    profBtn.addEventListener("click", toggleFamilyOverlay);

    bar.appendChild(left);
    bar.appendChild(right);
    shadow.appendChild(style);
    shadow.appendChild(bar);
    shadow.appendChild(overlay);
    if (ytQrCard) {
      shadow.appendChild(ytQrCard);
    }
    document.documentElement.appendChild(hostEl);
    syncFullscreenState();

    if (ytQrCard) {
      let ytDismissed = false;
      try { ytDismissed = sessionStorage.getItem("fs5s_yt_qr_dismissed") === "1"; } catch (_) {}
      if (!ytDismissed) {
        let ytChecks = 0;
        const ytTimer = setInterval(function () {
          ytChecks += 1;
          const signedIn = !!document.querySelector("button#avatar-btn, #avatar-btn, ytd-topbar-menu-button-renderer img#img[alt]");
          if (signedIn) {
            ytQrCard.style.display = "none";
            clearInterval(ytTimer);
            return;
          }
          const signInBtn = document.querySelector(
            "ytd-masthead a[href*='accounts.google.com/ServiceLogin'], #buttons a[href*='ServiceLogin'], ytd-button-renderer a[href*='ServiceLogin']"
          );
          if (signInBtn || ytChecks >= 6) {
            ytQrCard.style.display = "block";
            extLog("info", "YouTube: showing Phone / QR-Code connect prompt on startup");
            clearInterval(ytTimer);
            return;
          }
          if (ytChecks >= 24) {
            clearInterval(ytTimer);
          }
        }, 500);
      }
    }

    function updateClock() {
      try {
        clockEl.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
      } catch (_) {
        const d = new Date();
        clockEl.textContent = String(d.getHours()).padStart(2, "0") + ":" + String(d.getMinutes()).padStart(2, "0");
      }
    }

    function applyStatus(st) {
      if (!st) return;
      if (st.active_profile && st.active_profile.name) {
        profNameEl.textContent = st.active_profile.name;
        if (st.active_profile.color) {
          profDotEl.style.background = st.active_profile.color;
        }
      }
      if (st.battery && st.battery.present) {
        batEl.style.display = "inline-flex";
        const icon = st.battery.status === "Charging" ? "\u26A1" : "\uD83D\uDD0B";
        batEl.textContent = icon + " " + st.battery.percent + "%";
        batEl.style.color = st.battery.percent <= 15 ? "#f87171" : "#cbd5e1";
      }
      if (st.ssid && st.signal_percent !== null && st.signal_percent !== undefined) {
        wifiTextEl.textContent = st.ssid + " (" + st.signal_percent + "%)";
        wifiEl.title = st.signal_dbm !== null && st.signal_dbm !== undefined
          ? (st.ssid + " (" + st.signal_percent + "%, " + st.signal_dbm + " dBm)")
          : (st.ssid + " (" + st.signal_percent + "%)");
      } else if (st.ssid) {
        wifiTextEl.textContent = st.ssid;
        wifiEl.title = st.ssid;
      } else {
        wifiTextEl.textContent = "No Wi-Fi";
        wifiEl.title = "Wi-Fi Network & Signal";
      }
      if (st.online) {
        pill.classList.remove("offline");
        pillTextEl.textContent = "Live";
      } else {
        pill.classList.add("offline");
        pillTextEl.textContent = st.net_error ? st.net_error : "Offline";
      }
    }

    function refreshStatus() {
      try {
        chrome.runtime.sendMessage({ type: "get_status" }, function (resp) {
          if (resp && resp.status) {
            applyStatus(resp.status);
          }
        });
      } catch (_) {}
    }

    updateClock();
    setInterval(updateClock, 1000);
    refreshStatus();
    setInterval(refreshStatus, 3000);
    refreshVolumeStatus(false);
    setInterval(function () { refreshVolumeStatus(false); }, 15000);
  }

  function initJellyfinGuestAutoLogin() {
    if (!isMedia) return;
    let alreadyTried = false;
    try { alreadyTried = sessionStorage.getItem("fs5s_jf_guest_done") === "1"; } catch (_) {}
    if (alreadyTried) return;

    function markDone() {
      try { sessionStorage.setItem("fs5s_jf_guest_done", "1"); } catch (_) {}
    }

    function isVisible(el) {
      if (!el) return false;
      if (el.closest && el.closest(".hide")) return false;
      const st = window.getComputedStyle(el);
      return st && st.display !== "none" && st.visibility !== "hidden" && el.offsetParent !== null;
    }

    let guestCardClicked = false;
    let attempts = 0;
    const timer = setInterval(function () {
      attempts += 1;
      const hash = (window.location.hash || "").toLowerCase();
      const onLogin = hash.indexOf("login") !== -1;

      // If Jellyfin has already landed on home/library (not login) after a few ticks, stop.
      if (!onLogin && attempts >= 8 && !document.querySelector(".visualLoginForm, .manualLoginForm, #txtManualName")) {
        markDone();
        clearInterval(timer);
        return;
      }

      // 1. Visual user list: click the "Guest" user card if visible
      if (!guestCardClicked) {
        const cards = document.querySelectorAll(".visualLoginForm .card, #divUsers .card, .card[data-username]");
        for (let i = 0; i < cards.length; i++) {
          const card = cards[i];
          if (!isVisible(card)) continue;
          const uname = (card.getAttribute("data-username") || "").trim().toLowerCase();
          const labelEl = card.querySelector(".cardText, .cardTextCentered, button, a");
          const label = ((labelEl && labelEl.textContent) || card.textContent || "").trim().toLowerCase();
          if (uname === "guest" || label === "guest") {
            guestCardClicked = true;
            const clickTarget = card.querySelector("button.cardContent, .cardImageContainer, .cardBox, button, a") || card;
            extLog("info", "Jellyfin auto-login: clicking Guest profile card");
            clickTarget.click();
            return;
          }
        }
      }

      // 2. Manual login form: fill "Guest" with empty password and submit once
      const nameInput = document.querySelector("#txtManualName");
      const passInput = document.querySelector("#txtManualPassword");
      if (nameInput && isVisible(nameInput)) {
        const form = nameInput.closest("form") || document.querySelector("form.manualLoginForm");
        const submitBtn = form
          ? form.querySelector("button[type='submit'], .button-submit, button.raised.submit")
          : document.querySelector("button[type='submit'], .button-submit");
        if (submitBtn && isVisible(submitBtn)) {
          nameInput.value = "Guest";
          nameInput.dispatchEvent(new Event("input", { bubbles: true }));
          nameInput.dispatchEvent(new Event("change", { bubbles: true }));
          if (passInput) {
            passInput.value = "";
            passInput.dispatchEvent(new Event("input", { bubbles: true }));
            passInput.dispatchEvent(new Event("change", { bubbles: true }));
          }
          markDone();
          clearInterval(timer);
          extLog("info", "Jellyfin auto-login: submitting Guest credentials");
          submitBtn.click();
          return;
        }
      }

      if (attempts >= 45) {
        if (guestCardClicked) markDone();
        clearInterval(timer);
      }
    }, 350);
  }

  function initJellyfinPerfTelemetry() {
    if (!isMedia) return;
    let logged = false;
    try { logged = sessionStorage.getItem("fs5s_jf_perf_logged") === "1"; } catch (_) {}
    if (logged) return;

    function collectAndLog() {
      if (logged) return;
      logged = true;
      try { sessionStorage.setItem("fs5s_jf_perf_logged", "1"); } catch (_) {}
      try {
        const nav = (performance.getEntriesByType && performance.getEntriesByType("navigation")[0]) || null;
        const res = (performance.getEntriesByType && performance.getEntriesByType("resource")) || [];
        let fromCache = 0;
        let fromNet = 0;
        let totalBytes = 0;
        const slow = [];
        for (let i = 0; i < res.length; i++) {
          const r = res[i];
          const ts = typeof r.transferSize === "number" ? r.transferSize : -1;
          if (ts === 0) fromCache += 1;
          else if (ts > 0) {
            fromNet += 1;
            totalBytes += ts;
          }
          let shortName = r.name || "";
          try {
            const u = new URL(shortName);
            shortName = u.pathname + (u.search ? u.search.slice(0, 24) : "");
            if (shortName.length > 48) shortName = "..." + shortName.slice(-45);
          } catch (_) {}
          slow.push({
            name: shortName,
            ms: Math.round(r.duration || 0),
            kb: ts >= 0 ? Math.round(ts / 1024) : -1,
            type: r.initiatorType || ""
          });
        }
        slow.sort(function (a, b) { return b.ms - a.ms; });
        const summary = {
          ttfb_ms: nav ? Math.round((nav.responseStart || 0) - (nav.requestStart || 0)) : null,
          dom_interactive_ms: nav ? Math.round(nav.domInteractive || 0) : null,
          dom_complete_ms: nav ? Math.round(nav.domComplete || 0) : null,
          load_ms: nav ? Math.round(nav.loadEventEnd || 0) : null,
          res_total: res.length,
          res_cache: fromCache,
          res_net: fromNet,
          net_kb: Math.round(totalBytes / 1024),
          slowest: slow.slice(0, 5)
        };
        extLog("info", "Jellyfin perf telemetry", summary);
      } catch (_) {}
    }

    if (document.readyState === "complete") {
      setTimeout(collectAndLog, 2200);
    } else {
      window.addEventListener("load", function () {
        setTimeout(collectAndLog, 2200);
      }, { once: true });
    }
  }

  function startContentHooks() {
    mountBar();
    initJellyfinGuestAutoLogin();
    initJellyfinPerfTelemetry();
    if (isMedia && navigator.serviceWorker && typeof navigator.serviceWorker.getRegistrations === "function") {
      navigator.serviceWorker.getRegistrations().then(function (regs) {
        for (let i = 0; i < regs.length; i++) {
          regs[i].unregister().catch(function () {});
        }
      }).catch(function () {});
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", startContentHooks, { once: true });
  } else {
    startContentHooks();
  }
})();
