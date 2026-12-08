"use strict";

(() => {
  const storageKey = "maildesk-tab";
  const page = crypto.randomUUID();
  let tab;
  let releaseLock;
  let attached;
  let leaving = false;

  function claim(candidate) {
    // Duplicating a tab can copy sessionStorage. Only the original tab can
    // retain its key while both documents are open.
    return new Promise((resolve, reject) => {
      const pending = new AbortController();
      const timeout = window.setTimeout(() => pending.abort(), 500);
      navigator.locks.request(storageKey + ":" + candidate, { signal: pending.signal }, () => {
        window.clearTimeout(timeout);
        return new Promise((release) => {
          releaseLock = release;
          resolve(true);
        });
      }).catch((error) => {
        window.clearTimeout(timeout);
        if (error.name === "AbortError") resolve(false);
        else reject(error);
      });
    });
  }

  function send(target, options = {}) {
    const url = new URL(target, location.href);
    if (url.origin !== location.origin) throw new Error("Maildesk can only sync from this site.");
    const headers = new Headers(options.headers);
    headers.set("X-Maildesk-Tab", tab);
    headers.set("X-Maildesk-Page", page);
    return fetch(url, { ...options, cache: "no-store", credentials: "same-origin", headers, mode: "same-origin" });
  }

  async function attach() {
    const saved = opener ? null : sessionStorage.getItem(storageKey);
    tab = saved || crypto.randomUUID();
    if (!await claim(tab)) {
      tab = crypto.randomUUID();
      if (!await claim(tab)) throw new Error("Could not open this Maildesk tab.");
    }
    sessionStorage.setItem(storageKey, tab);
    const response = await send("/_tab/attach", { method: "POST" });
    if (leaving) send("/_tab/detach", { method: "POST", keepalive: true }).catch(() => {});
    if (response.status === 401 && !leaving) location.reload();
    if (!response.ok) throw new Error("Could not start this Maildesk tab. Try refreshing the page.");
  }

  function connect() {
    attached = attach();
    attached.catch(() => {});
  }

  window.maildeskFetch = async (target, options) => {
    await attached;
    const response = await send(target, options);
    if ((response.status === 401 || response.status === 410) && !leaving) location.reload();
    return response;
  };

  function heartbeat() {
    if (!leaving) window.maildeskFetch("/_tab/alive", { method: "POST" }).catch(() => {});
  }

  window.addEventListener("pagehide", () => {
    leaving = true;
    if (tab) send("/_tab/detach", { method: "POST", keepalive: true }).catch(() => {});
    if (releaseLock) releaseLock();
  });
  window.addEventListener("pageshow", (event) => {
    // A restored document may still have mailbox contents in its DOM.
    if (event.persisted) location.reload();
  });
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") heartbeat();
  });
  connect();
  window.setInterval(heartbeat, 30_000);
})();
