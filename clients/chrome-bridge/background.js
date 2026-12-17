const WS_URL = "ws://127.0.0.1:8766";
let socket = null;
let reconnectTimer = null;

async function getToken() {
  const res = await chrome.storage.local.get(["bridgeToken"]);
  return (res.bridgeToken || "").trim();
}

async function connect() {
  const token = await getToken();
  if (!token) return;
  if (socket && (socket.readyState === WebSocket.OPEN || socket.readyState === WebSocket.CONNECTING)) return;

  socket = new WebSocket(WS_URL);
  socket.onopen = () => {
    socket.send(JSON.stringify({ token }));
  };
  socket.onmessage = async (ev) => {
    let req;
    try {
      req = JSON.parse(ev.data);
    } catch {
      return;
    }
    const { id, op, params } = req || {};
    try {
      const result = await handleOp(op, params || {});
      socket.send(JSON.stringify({ id, ok: true, result }));
    } catch (err) {
      socket.send(JSON.stringify({ id, ok: false, error: err?.message || String(err) }));
    }
  };
  socket.onclose = () => {
    socket = null;
    clearTimeout(reconnectTimer);
    reconnectTimer = setTimeout(connect, 3000);
  };
}

async function activeTab() {
  const [tab] = await chrome.tabs.query({ active: true, lastFocusedWindow: true });
  if (!tab || !tab.id) throw new Error("no active tab");
  return tab;
}

async function handleOp(op, params) {
  if (op === "tab_list") {
    const tabs = await chrome.tabs.query({});
    return tabs.slice(0, 30).map((t) => ({
      id: t.id,
      title: (t.title || "").slice(0, 120),
      url: (t.url || "").split("?")[0].slice(0, 200),
      active: Boolean(t.active),
    }));
  }
  if (op === "tab_switch") {
    const q = String(params.query || "").toLowerCase();
    const tabs = await chrome.tabs.query({});
    const match = tabs.find(
      (t) => String(t.id) === q || (t.title || "").toLowerCase().includes(q) || (t.url || "").toLowerCase().includes(q)
    );
    if (!match || !match.id) throw new Error("tab not found");
    await chrome.tabs.update(match.id, { active: true });
    if (match.windowId) await chrome.windows.update(match.windowId, { focused: true });
    return { id: match.id, title: match.title };
  }
  if (op === "tab_new" || op === "tab_open") {
    const url = String(params.url || "").trim();
    if (!/^https?:\/\//i.test(url)) throw new Error("only http/https URLs allowed");
    if (op === "tab_new") {
      const created = await chrome.tabs.create({ url, active: true });
      return { id: created.id, url };
    }
    const tab = await activeTab();
    await chrome.tabs.update(tab.id, { url });
    return { id: tab.id, url };
  }
  if (op === "tab_close") {
    const q = String(params.query || "").trim().toLowerCase();
    if (q) {
      const tabs = await chrome.tabs.query({});
      const match = tabs.find(
        (t) => String(t.id) === q || (t.title || "").toLowerCase().includes(q) || (t.url || "").toLowerCase().includes(q)
      );
      if (!match || !match.id) throw new Error("tab not found");
      await chrome.tabs.remove(match.id);
      return { closed: match.id, title: match.title };
    }
    const tab = await activeTab();
    await chrome.tabs.remove(tab.id);
    return { closed: tab.id, title: tab.title };
  }
  const tab = await activeTab();
  if (op === "nav_back") {
    await chrome.tabs.goBack(tab.id);
    return { ok: true };
  }
  if (op === "nav_forward") {
    await chrome.tabs.goForward(tab.id);
    return { ok: true };
  }
  if (op === "nav_reload") {
    await chrome.tabs.reload(tab.id);
    return { ok: true };
  }
  if (op === "page_scroll") {
    const dir = String(params.direction || "down").toLowerCase();
    const amount = Number(params.amount || 520);
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      args: [dir, amount],
      func: (direction, px) => {
        const yBefore = window.scrollY;
        if (direction === "top") {
          window.scrollTo({ top: 0, behavior: "smooth" });
        } else if (direction === "bottom") {
          window.scrollTo({ top: document.documentElement.scrollHeight, behavior: "smooth" });
        } else {
          const dy = direction === "up" ? -Math.abs(px) : Math.abs(px);
          window.scrollBy({ top: dy, behavior: "auto" });
          if (window.scrollY === yBefore) {
            const scrollers = [...document.querySelectorAll("ytd-app,main,[role='main'],section,div")].filter(
              (el) => el.scrollHeight > el.clientHeight + 40 && getComputedStyle(el).overflowY !== "hidden"
            );
            for (const el of scrollers) {
              const prev = el.scrollTop;
              el.scrollBy({ top: dy, behavior: "auto" });
              if (el.scrollTop !== prev) break;
            }
          }
        }
        return { ok: true, direction, scrollY: Math.round(window.scrollY) };
      },
    });
    return result;
  }
  if (op === "page_media") {
    const action = String(params.action || "play_pause").toLowerCase();
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      args: [action],
      func: (act) => {
        if (act === "skip_ad") {
          const skip = document.querySelector(".ytp-skip-ad-button, .ytp-ad-skip-button, .ytp-ad-skip-button-modern");
          if (skip) {
            skip.click();
            return { ok: true, action: "skip_ad" };
          }
          return { ok: false, error: "no skip-ad button visible" };
        }
        if (act === "next") {
          const nxt = document.querySelector("a.ytp-next-button, [data-testid='control-button-skip-forward']");
          if (nxt) {
            nxt.click();
            return { ok: true, action: "next" };
          }
        }
        const media = document.querySelector("video, audio");
        if (!media) return { ok: false, error: "no media element on page" };
        if (act === "play_pause") {
          if (media.paused) {
            media.play();
            return { ok: true, state: "playing" };
          }
          media.pause();
          return { ok: true, state: "paused" };
        }
        if (act === "mute") {
          media.muted = !media.muted;
          return { ok: true, muted: media.muted };
        }
        if (act === "seek_forward") {
          media.currentTime += 10;
          return { ok: true, currentTime: Math.round(media.currentTime) };
        }
        if (act === "seek_back") {
          media.currentTime = Math.max(0, media.currentTime - 10);
          return { ok: true, currentTime: Math.round(media.currentTime) };
        }
        return { ok: false, error: "unknown media action" };
      },
    });
    if (!result?.ok) throw new Error(result?.error || "media failed");
    return result;
  }
  if (op === "dom_click") {
    const target = String(params.target || "").trim();
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      args: [target],
      func: (q) => {
        const needle = q.toLowerCase();
        const nodes = [...document.querySelectorAll('a,button,[role="button"],input[type="submit"],[aria-label]')];
        const hit =
          nodes.find((el) => (el.getAttribute("aria-label") || "").toLowerCase() === needle) ||
          nodes.find((el) => (el.innerText || el.value || "").trim().toLowerCase() === needle) ||
          nodes.find((el) => (el.innerText || el.getAttribute("aria-label") || "").toLowerCase().includes(needle));
        if (!hit) return { ok: false, error: "element not found" };
        if (hit.type === "password") return { ok: false, error: "refused password element" };
        hit.scrollIntoView({ block: "center" });
        hit.click();
        return { ok: true, clicked: (hit.innerText || hit.getAttribute("aria-label") || q).slice(0, 80) };
      },
    });
    if (!result?.ok) throw new Error(result?.error || "click failed");
    return result;
  }
  if (op === "dom_fill") {
    const target = String(params.target || "").trim();
    const text = String(params.text || "");
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      args: [target, text],
      func: (q, val) => {
        const needle = q.toLowerCase();
        const inputs = [...document.querySelectorAll("input,textarea,[contenteditable='true']")];
        const hit = inputs.find(
          (el) =>
            (el.getAttribute("aria-label") || "").toLowerCase().includes(needle) ||
            (el.getAttribute("placeholder") || "").toLowerCase().includes(needle) ||
            (el.getAttribute("name") || "").toLowerCase().includes(needle)
        );
        if (!hit) return { ok: false, error: "input not found" };
        if (hit.type === "password" || /password|passcode|otp|cvv/i.test(hit.name || "")) {
          return { ok: false, error: "refused sensitive field" };
        }
        hit.focus();
        if ("value" in hit) {
          hit.value = val;
          hit.dispatchEvent(new Event("input", { bubbles: true }));
          hit.dispatchEvent(new Event("change", { bubbles: true }));
        } else {
          hit.textContent = val;
        }
        return { ok: true };
      },
    });
    if (!result?.ok) throw new Error(result?.error || "fill failed");
    return result;
  }
  if (op === "dom_fill_batch") {
    const fields = Array.isArray(params.fields) ? params.fields.slice(0, 20) : [];
    if (!fields.length) throw new Error("fields list required");
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      args: [fields],
      func: (items) => {
        const inputs = [...document.querySelectorAll("input,textarea,[contenteditable='true']")];
        const filled = [];
        const skipped = [];
        for (const item of items) {
          const q = String(item?.target || "").trim().toLowerCase();
          const val = String(item?.text || "");
          if (!q || !val) continue;
          const hit = inputs.find(
            (el) =>
              (el.getAttribute("aria-label") || "").toLowerCase().includes(q) ||
              (el.getAttribute("placeholder") || "").toLowerCase().includes(q) ||
              (el.getAttribute("name") || "").toLowerCase().includes(q)
          );
          if (!hit) {
            skipped.push(q);
            continue;
          }
          if (hit.type === "password" || /password|passcode|otp|cvv|ssn|card/i.test(hit.name || "")) {
            skipped.push(q);
            continue;
          }
          hit.focus();
          if ("value" in hit) {
            hit.value = val;
            hit.dispatchEvent(new Event("input", { bubbles: true }));
            hit.dispatchEvent(new Event("change", { bubbles: true }));
          } else {
            hit.textContent = val;
          }
          filled.push(q);
        }
        return { ok: filled.length > 0, filled, skipped };
      },
    });
    if (!result?.ok) throw new Error("no matching form inputs found");
    return result;
  }
  if (op === "page_read") {
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => (document.body?.innerText || "").replace(/\s+/g, " ").trim().slice(0, 3000),
    });
    return { title: tab.title || "", text: result || "" };
  }
  throw new Error("unknown browser op");
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg?.type === "reconnect") {
    if (socket) socket.close();
    connect().then(() => sendResponse({ connected: socket?.readyState === WebSocket.OPEN }));
    return true;
  }
  if (msg?.type === "status") {
    sendResponse({ connected: socket?.readyState === WebSocket.OPEN });
  }
});

connect();
