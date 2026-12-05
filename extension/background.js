// Xload browser bridge. Developed by Datix AI.
const DEFAULTS = { port: 9614, takeover: true, minSizeKB: 0 };

async function cfg() {
  return Object.assign({}, DEFAULTS, await chrome.storage.local.get(DEFAULTS));
}

async function appAlive(port) {
  try {
    const r = await fetch(`http://127.0.0.1:${port}/ping`, { signal: AbortSignal.timeout(800) });
    return (await r.json()).app === "Xload";
  } catch (e) {
    return false;
  }
}

async function cookiesFor(url) {
  try {
    const list = await chrome.cookies.getAll({ url });
    return list.map(c => `${c.name}=${c.value}`).join("; ");
  } catch (e) {
    return "";
  }
}

async function sendToXload(items) {
  const { port } = await cfg();
  for (const i of items) i.cookies = await cookiesFor(i.url);
  const r = await fetch(`http://127.0.0.1:${port}/add`, {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Xload": "1" },
    body: JSON.stringify({ items })
  });
  return r.ok;
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({ id: "xload-link", title: "Download with Xload", contexts: ["link"] });
  chrome.contextMenus.create({ id: "xload-media", title: "Download this media with Xload", contexts: ["video", "audio", "image"] });
});

async function onMenuClick(info, tab) {
  const url = info.linkUrl || info.srcUrl;
  if (!url || !/^https?:/i.test(url)) return;
  const { port } = await cfg();
  if (!(await appAlive(port))) {
    chrome.downloads.download({ url });   // Xload is closed: let the browser handle it
    return;
  }
  await sendToXload([{ url, referer: (tab && tab.url) || "" }]);
}
chrome.contextMenus.onClicked.addListener(onMenuClick);

// Take over normal browser downloads while Xload is running.
chrome.downloads.onCreated.addListener(async (item) => {
  const c = await cfg();
  if (!c.takeover) return;
  const url = item.finalUrl || item.url;
  if (!/^https?:/i.test(url)) return;              // skip blob: and data: downloads
  if (c.minSizeKB && item.totalBytes > 0 && item.totalBytes < c.minSizeKB * 1024) return;
  if (!(await appAlive(c.port))) return;
  try {
    await chrome.downloads.cancel(item.id);
    await chrome.downloads.erase({ id: item.id });
    const name = (item.filename || "").split(/[\/]/).pop();
    await sendToXload([{ url, referer: item.referrer || "", filename: name }]);
  } catch (e) {
    console.warn("Xload takeover failed", e);
  }
});

chrome.runtime.onMessage.addListener((msg, _s, reply) => {
  if (msg === "status") cfg().then(c => appAlive(c.port)).then(reply);
  return true;
});
