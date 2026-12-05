const D = { port: 9614, takeover: true, minSizeKB: 0 };
const $ = id => document.getElementById(id);
chrome.storage.local.get(D, c => {
  $("takeover").checked = c.takeover;
  $("min").value = c.minSizeKB;
  $("port").value = c.port;
});
$("takeover").onchange = e => chrome.storage.local.set({ takeover: e.target.checked });
$("min").onchange = e => chrome.storage.local.set({ minSizeKB: Number(e.target.value) || 0 });
$("port").onchange = e => chrome.storage.local.set({ port: Number(e.target.value) || 9614 });
chrome.runtime.sendMessage("status", ok => {
  $("st").textContent = ok ? "running" : "not running";
  $("st").className = ok ? "on" : "off";
});
