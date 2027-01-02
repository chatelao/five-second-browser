"use strict";

const PROXY_BASE = "http://127.0.0.1:8555";
const GMAIL_URL = "https://mail.google.com/";
const YOUTUBE_URL = "https://www.youtube.com/";
const MEDIA_URL = "http://debian.local:8096/web/#/home";
const DISCOVER_URL = "http://debian.local:8095/#/discover";
const DISC_URL = `${PROXY_BASE}/app?tab=disc`;
const DIAG_URL = `${PROXY_BASE}/diag`;

const tabIds = {
  gmail: null,
  youtube: null,
  disc: null,
  media: null,
  discover: null,
  diag: null
};

let onlineNotified = false;
let enabledFeatures = { media: true, discover: false, gmail: true, youtube: true, disc: true };
let latestStatus = {
  online: true,
  ssid: "",
  signal_percent: null,
  signal_dbm: null,
  net_error: ""
};

function appLog(level, message, extra) {
  fetch(`${PROXY_BASE}/__5s__/app-log`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      level: level,
      source: "extension",
      message: message,
      extra: extra || {}
    })
  }).catch(() => {});
}

async function ensureTab(name, url, activate) {
  if (tabIds[name] !== null) {
    try {
      const existing = await chrome.tabs.get(tabIds[name]);
      if (existing) {
        const needsNav =
          url &&
          !url.startsWith(PROXY_BASE) &&
          (!existing.url || existing.url.startsWith(PROXY_BASE) || existing.url.startsWith("chrome-error://"));
        const upd = {};
        if (activate) upd.active = true;
        if (needsNav) upd.url = url;
        if (Object.keys(upd).length > 0) {
          await chrome.tabs.update(existing.id, upd);
        }
        return existing;
      }
    } catch (_) {
      tabIds[name] = null;
    }
  }
  const created = await chrome.tabs.create({ url: url, active: !!activate });
  tabIds[name] = created.id;
  appLog("info", `opened ${name} tab`, { tabId: created.id, url: url });
  return created;
}

async function switchTo(name) {
  if (name === "jellyfin") {
    name = "media";
  } else if (name === "jukebox") {
    name = "discover";
  }
  if (name in enabledFeatures && !enabledFeatures[name]) {
    return;
  }
  const isOnline = onlineNotified || !!latestStatus.online;
  if (name === "media") {
    const target = isOnline ? MEDIA_URL : `${PROXY_BASE}/app`;
    await ensureTab("media", target, true);
  } else if (name === "discover") {
    const target = isOnline ? DISCOVER_URL : `${PROXY_BASE}/app?tab=discover`;
    await ensureTab("discover", target, true);
  } else if (name === "gmail") {
    const target = isOnline ? GMAIL_URL : `${PROXY_BASE}/app?tab=gmail`;
    await ensureTab("gmail", target, true);
  } else if (name === "youtube") {
    await ensureTab("youtube", YOUTUBE_URL, true);
  } else if (name === "disc") {
    await ensureTab("disc", DISC_URL, true);
  } else if (name === "diag") {
    await ensureTab("diag", DIAG_URL, true);
  }
}

async function pollProxyOnline() {
  try {
    const res = await fetch(`${PROXY_BASE}/__5s__/status`);
    if (!res.ok) return;
    const st = await res.json();
    latestStatus = {
      online: !!st.online,
      ssid: st.ssid || "",
      signal_percent: st.signal_percent !== undefined ? st.signal_percent : null,
      signal_dbm: st.signal_dbm !== undefined ? st.signal_dbm : null,
      net_error: st.net_error || "",
      active_profile: st.active_profile || null,
      battery: st.battery || null
    };
    if (st.features && typeof st.features === "object") {
      enabledFeatures = {
        media: st.features.media !== false,
        discover: st.features.discover === true,
        gmail: st.features.gmail !== false,
        youtube: st.features.youtube !== false,
        disc: st.features.disc !== false
      };
    }
    if (st.online && !onlineNotified) {
      onlineNotified = true;
      appLog("info", "network online; launching enabled web tabs", {
        ssid: st.ssid || "",
        ip: st.ip || "",
        features: enabledFeatures
      });
      if (!st.pending_tab) {
        const allTabs = await chrome.tabs.query({});
        let startKey = "";
        let startUrl = "";
        if (enabledFeatures.media) {
          startKey = "media";
          startUrl = MEDIA_URL;
        } else if (enabledFeatures.discover) {
          startKey = "discover";
          startUrl = DISCOVER_URL;
        } else if (enabledFeatures.gmail) {
          startKey = "gmail";
          startUrl = GMAIL_URL;
        } else if (enabledFeatures.youtube) {
          startKey = "youtube";
          startUrl = YOUTUBE_URL;
        }
        if (startKey) {
          const startBase = startUrl.split("#")[0];
          if (tabIds[startKey] === null && allTabs.length > 0) {
            const existingTarget = allTabs.find((t) => {
              const u = (t && (t.url || t.pendingUrl || "")) || "";
              return u && u.startsWith(startBase);
            });
            if (existingTarget) {
              tabIds[startKey] = existingTarget.id;
            } else {
              const first = allTabs[0];
              const firstUrl = (first && (first.url || first.pendingUrl || "")) || "";
              if (firstUrl.startsWith(`${PROXY_BASE}/app`) && !firstUrl.includes("tab=disc")) {
                tabIds[startKey] = first.id;
              }
            }
          }
          if (tabIds[startKey] !== null) {
            try {
              const sTab = await chrome.tabs.get(tabIds[startKey]);
              const pendingUrl = (sTab && (sTab.pendingUrl || "")) || "";
              const curUrl = (sTab && (sTab.url || "")) || "";
              if (sTab && curUrl.startsWith(PROXY_BASE) && pendingUrl !== startUrl && !pendingUrl.startsWith(startBase)) {
                await chrome.tabs.update(sTab.id, { url: startUrl });
              }
            } catch (_) {}
          } else if (allTabs.length > 0 && !(allTabs[0].url || "").includes("tab=disc")) {
            tabIds[startKey] = allTabs[0].id;
            await chrome.tabs.update(allTabs[0].id, { url: startUrl, active: true }).catch(() => {});
          } else {
            await ensureTab(startKey, startUrl, true);
          }
        }
      }
    }
    if (st.pending_tab) {
      appLog("info", `switch_tab(${st.pending_tab}) via proxy`);
      switchTo(st.pending_tab).catch((err) => {
        appLog("error", `switch_tab(${st.pending_tab}) failed: ${err}`);
      });
    }
  } catch (_) {}
}

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  if (!msg || !msg.type) return false;
  if (msg.type === "get_features") {
    sendResponse({ features: enabledFeatures });
    return false;
  }
  if (msg.type === "get_status") {
    sendResponse({ status: latestStatus });
    return false;
  }
  if (msg.type === "app_log" && msg.message) {
    appLog(msg.level || "info", msg.message, msg.extra || {});
    return false;
  }
  if (msg.type === "proxy_get" && msg.path) {
    fetch(`${PROXY_BASE}${msg.path}`)
      .then((r) => r.json())
      .then((data) => sendResponse({ ok: true, data: data }))
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
  if (msg.type === "proxy_post" && msg.path) {
    fetch(`${PROXY_BASE}${msg.path}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(msg.body || {})
    })
      .then(async (r) => {
        const data = await r.json().catch(() => ({}));
        sendResponse({ ok: r.ok, status: r.status, data: data });
      })
      .catch((err) => sendResponse({ ok: false, error: String(err) }));
    return true;
  }
  if (msg.type === "switch_tab" && msg.tab) {
    appLog("info", `switch_tab(${msg.tab}) requested`);
    if (sender && sender.tab && sender.tab.url) {
      if (sender.tab.url.startsWith(PROXY_BASE) && sender.tab.url.includes("tab=discover")) {
        tabIds.discover = sender.tab.id;
      } else if (sender.tab.url.startsWith(PROXY_BASE) && !sender.tab.url.includes("tab=disc")) {
        tabIds.media = sender.tab.id;
      } else if (sender.tab.url.includes("debian.local:8095")) {
        tabIds.discover = sender.tab.id;
      } else if (sender.tab.url.includes("debian.local")) {
        tabIds.media = sender.tab.id;
      } else if (sender.tab.url.includes("mail.google.com") || sender.tab.url.includes("accounts.google.com")) {
        tabIds.gmail = sender.tab.id;
      } else if (sender.tab.url.includes("youtube.com")) {
        tabIds.youtube = sender.tab.id;
      } else if (sender.tab.url.includes("tab=disc")) {
        tabIds.disc = sender.tab.id;
      }
    }
    switchTo(msg.tab).catch((err) => {
      appLog("error", `switch_tab(${msg.tab}) failed: ${err}`);
    });
  }
  return false;
});

chrome.webNavigation.onErrorOccurred.addListener((details) => {
  if (details.frameId === 0) {
    appLog("error", `navigation failed: ${details.error}`, {
      url: details.url,
      tabId: details.tabId
    });
  }
});

chrome.webNavigation.onCompleted.addListener((details) => {
  if (details.frameId === 0 && !details.url.startsWith("chrome")) {
    appLog("info", `page loaded: ${details.url}`, { tabId: details.tabId });
    if (details.url.startsWith(`${PROXY_BASE}/app`) && !onlineNotified) {
      pollProxyOnline();
    }
  }
});

chrome.tabs.onRemoved.addListener((tabId) => {
  for (const k of Object.keys(tabIds)) {
    if (tabIds[k] === tabId) tabIds[k] = null;
  }
});

try {
  if (chrome.declarativeNetRequest && typeof chrome.declarativeNetRequest.updateDynamicRules === "function") {
    chrome.declarativeNetRequest.updateDynamicRules(
      {
        removeRuleIds: [1, 2],
        addRules: [
          {
            id: 1,
            priority: 1,
            action: {
              type: "modifyHeaders",
              requestHeaders: [
                {
                  header: "User-Agent",
                  operation: "set",
                  value: "Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.5) AppleWebKit/537.36 (KHTML, like Gecko) 85.0.4183.93/6.5 TV Safari/537.36"
                }
              ]
            },
            condition: {
              urlFilter: "||youtube.com/tv",
              resourceTypes: ["main_frame", "sub_frame", "xmlhttprequest", "script"]
            }
          },
          {
            id: 2,
            priority: 1,
            action: {
              type: "block"
            },
            condition: {
              urlFilter: "||debian.local:8096/web/serviceworker.js",
              resourceTypes: ["script", "other", "xmlhttprequest"]
            }
          }
        ]
      },
      function () {
        void chrome.runtime.lastError;
      }
    );
  }
} catch (_) {}

appLog("info", "5s-browser extension background worker started");
pollProxyOnline();
setInterval(pollProxyOnline, 1500);
