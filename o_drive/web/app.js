"use strict";
var token = new URLSearchParams(window.location.search).get("token");
var devicesEl = document.getElementById("devices");
var messageEl = document.getElementById("message");
var scanBtn = document.getElementById("scan-again");
var progressEl = document.getElementById("scan-progress");
var pollTimer = null;

var NEED_TOKEN = "Open the address printed by o_drive serve; it includes the access token.";

function setMessage(text) { messageEl.textContent = text; }

function api(path, method) {
  return fetch(path, { method: method || "GET", headers: { "Authorization": "Bearer " + token } })
    .then(function (resp) {
      if (resp.status === 401) { setMessage(NEED_TOKEN); throw new Error("unauthorized"); }
      return resp.json().then(function (body) { return { status: resp.status, body: body }; });
    });
}

function el(tag, text, cls) {
  var e = document.createElement(tag);
  if (text !== undefined) e.textContent = text;
  if (cls) e.className = cls;
  return e;
}

function renderDisk(d) {
  var box = el("div");
  var pct = d.size > 0 ? Math.min(100, Math.max(0, d.used / d.size * 100)) : 0;
  box.appendChild(el("div", d.mount + ": " + d.size_text + " total, " + d.used_text + " used, " + d.free_text + " free"));
  var bar = el("div", undefined, "usage-bar");
  var fill = el("div", undefined, "usage-fill");
  fill.style.width = pct + "%";
  bar.appendChild(fill);
  box.appendChild(bar);
  return box;
}

function folderList(device, folders, container, parent) {
  container.textContent = "";
  if (parent !== null) {
    var up = el("button", "Back up");
    up.type = "button";
    up.addEventListener("click", function () {
      var i = parent.lastIndexOf("/");
      var above = i > 0 ? parent.slice(0, i) : null;
      if (above === null || above === "") { loadTop(); } else { openFolder(device, above, container); }
    });
    container.appendChild(up);
    container.appendChild(el("div", parent, "muted"));
  }
  var ul = el("ul");
  folders.forEach(function (f) {
    var li = el("li");
    var a = el("span", f.path, "folder");
    a.addEventListener("click", function () { openFolder(device, f.path, container); });
    li.appendChild(a);
    li.appendChild(el("span", " " + f.bytes_text, "folder-size"));
    ul.appendChild(li);
  });
  if (!folders.length) ul.appendChild(el("li", "No subfolders.", "muted"));
  container.appendChild(ul);
}

var topFolders = {};
function loadTop() { loadSummary(); }

function openFolder(device, path, container) {
  api("/api/folders?device=" + encodeURIComponent(device) + "&path=" + encodeURIComponent(path))
    .then(function (r) {
      if (r.status !== 200) { setMessage(r.body.error || "Could not load folder. Press Scan again."); return; }
      setMessage("");
      folderList(device, r.body.folders, container, path);
    }).catch(function () {});
}

function renderDevice(dev) {
  var sec = el("section", undefined, "device");
  sec.appendChild(el("h2", dev.device));
  dev.disks.forEach(function (d) { sec.appendChild(renderDisk(d)); });
  var s = dev.scan;
  sec.appendChild(el("p", "Last scan: " + new Date(s.started_at * 1000).toLocaleString() + ", " +
    s.files + " files, " + s.unreadable_dirs + " unreadable folders", "muted"));
  sec.appendChild(el("h3", "Biggest folders"));
  var fc = el("div");
  folderList(dev.device, dev.folders, fc, null);
  sec.appendChild(fc);
  sec.appendChild(el("h3", "Flagged space: " + dev.flagged.total_text));
  dev.flagged.groups.forEach(function (g) {
    var gd = el("div");
    gd.appendChild(el("strong", g.label + " — " + g.bytes_text));
    gd.appendChild(el("div", g.why, "muted"));
    var ul = el("ul");
    g.biggest.forEach(function (b) { ul.appendChild(el("li", b.path + " " + b.bytes_text)); });
    gd.appendChild(ul);
    sec.appendChild(gd);
  });
  return sec;
}

function loadSummary() {
  if (!token) { setMessage(NEED_TOKEN); return Promise.resolve(); }
  return api("/api/summary").then(function (r) {
    devicesEl.textContent = "";
    if (r.status !== 200) { setMessage(r.body.error || "Could not load the summary."); return; }
    setMessage("");
    if (!r.body.devices.length) {
      devicesEl.appendChild(el("p", "No scan has been done yet. Press Scan again or run o_drive scan."));
      return;
    }
    r.body.devices.forEach(function (d) { devicesEl.appendChild(renderDevice(d)); });
  }).catch(function () {});
}

function showProgress(s) {
  progressEl.textContent = s.files + " files, " + s.bytes_text + " " + (s.current || "");
}

function poll() {
  clearTimeout(pollTimer);
  api("/api/scan").then(function (r) {
    var s = r.body;
    if (s.state === "running") {
      scanBtn.disabled = true;
      showProgress(s);
      pollTimer = setTimeout(poll, 1000);
    } else if (s.state === "done") {
      scanBtn.disabled = false;
      progressEl.textContent = "";
      loadSummary();
    } else if (s.state === "failed") {
      scanBtn.disabled = false;
      progressEl.textContent = s.error;
    } else {
      scanBtn.disabled = false;
    }
  }).catch(function () { scanBtn.disabled = false; });
}

scanBtn.addEventListener("click", function () {
  if (!token) { setMessage(NEED_TOKEN); return; }
  scanBtn.disabled = true;
  api("/api/scan", "POST").then(function (r) {
    if (r.status === 409) progressEl.textContent = "A scan is already running.";
    else if (r.status !== 202 && r.status !== 200) {
      progressEl.textContent = r.body.error || "Could not start the scan.";
      scanBtn.disabled = false;
      return;
    }
    pollTimer = setTimeout(poll, 1000);
  }).catch(function () { scanBtn.disabled = false; });
});

loadSummary();
if (token) {
  api("/api/scan").then(function (r) {
    if (r.body.state === "running") { scanBtn.disabled = true; poll(); }
  }).catch(function () {});
}
