const tokenEl = document.getElementById("token");
const statusEl = document.getElementById("status");

chrome.storage.local.get(["bridgeToken"], (res) => {
  if (res.bridgeToken) tokenEl.value = res.bridgeToken;
});

chrome.runtime.sendMessage({ type: "status" }, (res) => {
  statusEl.textContent = res?.connected ? "Connected to Freefall brain" : "Not connected";
});

document.getElementById("save").onclick = async () => {
  await chrome.storage.local.set({ bridgeToken: tokenEl.value.trim() });
  chrome.runtime.sendMessage({ type: "reconnect" }, (res) => {
    statusEl.textContent = res?.connected ? "Connected" : "Saved; reconnecting…";
  });
};
