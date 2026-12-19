"use strict";
/* ATR Tiger ID - single-page interface (no build step, no external libraries). */
const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
// Tigers are shown by their name (e.g. "ATR M 23"); the system ID (ATR-T-001) is secondary.
const tName = (code, name) => esc((name || "").trim() || code || "");
const tSub = (code, name) => (name || "").trim() && code ? ` <span class="muted" style="font-size:12px">${esc(code)}</span>` : "";
const tLabel = (code, name) => tName(code, name) + tSub(code, name);
const esc = v => String(v ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const ME = { user: null };
const can = p => ME.user && ME.user.permissions.includes(p);
const fmt = iso => iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "—";
const fmtD = iso => iso ? new Date(iso).toLocaleDateString("en-IN", { dateStyle: "medium" }) : "—";
const imgUrl = (id, kind) => `/api/images/${id}/file/${kind}`;
const STATUS = {
  processing: "Processing", needs_crop: "Needs crop", pending_review: "Waiting for review",
  awaiting_second_review: "Waiting for admin", disputed: "Reviewers disagree", confirmed: "Confirmed match",
  new_tiger: "New tiger (verified)", uncertain: "Uncertain", rejected: "Rejected", failed: "Processing failed"
};

async function api(path, opts = {}) {
  const o = { credentials: "same-origin", ...opts };
  if (o.json !== undefined) { o.body = JSON.stringify(o.json); o.headers = { "Content-Type": "application/json" }; delete o.json; }
  const r = await fetch(path, o);
  if (r.status === 401 && !path.startsWith("/api/auth/login")) { ME.user = null; location.hash = "#/login"; throw new Error("Please sign in"); }
  const ct = r.headers.get("content-type") || "";
  const body = ct.includes("json") ? await r.json() : await r.text();
  if (r.status === 403 && body && body.detail === "2FA_SETUP_REQUIRED") {
    if (ME.user) ME.user.must_setup_2fa = true;
    if (location.hash !== "#/account") location.hash = "#/account";
    throw new Error("Please set up 2-step sign-in first");
  }
  if (!r.ok) throw new Error(typeof body === "object" ? (Array.isArray(body.detail) ? body.detail.map(d => d.msg).join("; ") : body.detail) : body);
  return body;
}
function toast(msg, err) {
  const t = $("#toast"); t.textContent = msg; t.className = err ? "err" : ""; t.hidden = false;
  clearTimeout(toast.t); toast.t = setTimeout(() => t.hidden = true, err ? 7000 : 3500);
}
const guard = fn => async (...a) => { try { await fn(...a); } catch (e) { toast(e.message, true); } };
const pill = (txt, cls = "") => `<span class="pill ${cls}">${esc(txt)}</span>`;
const qpill = g => g ? pill("quality: " + g, g) : "";
const statusPill = s => pill(STATUS[s] || s, { confirmed: "good", new_tiger: "good", rejected: "poor", disputed: "poor", uncertain: "fair" }[s] || "");

/* ------------------------------------------------------------------ shell */
async function boot() {
  try { ME.user = await api("/api/auth/me"); } catch { ME.user = null; }
  window.addEventListener("hashchange", route);
  $("#logout").addEventListener("click", guard(async () => { await api("/api/auth/logout", { method: "POST" }); ME.user = null; location.hash = "#/login"; }));
  route();
}
async function nav() {
  $("#top").hidden = !ME.user;
  if (!ME.user) return;
  $("#who").textContent = `${ME.user.full_name} (${ME.user.role})`;
  let counts = {}, spot = 0;
  if (!ME.user.must_setup_2fa) try { const st = await api("/api/stats"); counts = st.images; spot = st.auto_accepted_unchecked || 0; } catch { }
  const links = [["#/", "Dashboard"]];
  if (can("upload")) links.push(["#/upload", "Upload"]);
  if (can("set_crop")) links.push(["#/queue/crop", "Crop", counts.needs_crop]);
  if (can("review")) links.push(["#/queue/first", "Review", counts.pending_review]);
  if (can("second_review")) links.push(["#/queue/second", "Admin check", counts.awaiting_second_review]);
  if (can("review") || can("resolve_dispute")) links.push(["#/queue/disputed", "Disputes", counts.disputed]);
  if (can("review") && spot) links.push(["#/queue/spotcheck", "Spot-check", spot]);
  links.push(["#/tigers", "Tigers"], ["#/images", "Photos"]);
  if (can("view_audit")) links.push(["#/audit", "Audit log"]);
  if (can("manage_users")) links.push(["#/users", "Users"]);
  if (can("configure_auto_accept")) links.push(["#/settings", "Settings"]);
  if (ME.user.must_setup_2fa) links.length = 0;
  links.push(["#/account", "My account"]);
  const h = location.hash || "#/";
  $("#nav").innerHTML = links.map(([href, t, n]) => `<a href="${href}" class="${h === href ? "on" : ""}">${t}${n ? `<span class="n">${n}</span>` : ""}</a>`).join("");
}
async function route() {
  const h = location.hash || "#/";
  if (!ME.user && h !== "#/login") { location.hash = "#/login"; return; }
  if (ME.user && ME.user.must_setup_2fa && h !== "#/account") { location.hash = "#/account"; return; }
  await nav();
  const m = $("#main");
  const parts = h.slice(2).split("/");
  const views = { "": dashboard, login, upload, queue, crop: cropView, review: reviewView, tigers, tiger: tigerView, images, audit: auditView, users: usersView, settings: settingsView, account: accountView };
  const v = views[parts[0]] || dashboard;
  m.innerHTML = `<p class="muted">Loading…</p>`;
  try { await v(m, ...parts.slice(1)); } catch (e) { m.innerHTML = `<div class="notice bad">${esc(e.message)}</div>`; }
  window.scrollTo(0, 0);
}

/* ------------------------------------------------------------------ login */
async function login(m) {
  m.innerHTML = `<div class="card login"><div class="loginlogos"><img src="/static/img/atr.png" alt="Amrabad Tiger Reserve"><img src="/static/img/telangana.png" alt="Government of Telangana"><img src="/static/img/ntca.png" alt="National Tiger Conservation Authority"></div>
  <h1>Amrabad Tiger Reserve - Telangana</h1><h2 class="sub">Tiger Stripes Database Management</h2>
  <p class="muted small">Restricted ATR system. Authorised staff only. All actions are logged.</p>
  <form id="f"><label for="lu">Username</label><input id="lu" name="username" autocomplete="username" autocapitalize="none" autocorrect="off" spellcheck="false" required>
  <label for="lp">Password</label><input id="lp" name="password" type="password" autocomplete="current-password" required>
  <p><button class="primary big">Sign in</button></p></form>
  <form id="f2" hidden><div class="notice">Open your authenticator app (for example Google Authenticator) and type the 6-digit code shown for <b>ATR Tiger Stripes</b>.</div>
  <label for="lc">6-digit code</label><input id="lc" name="code" class="otp" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9 ]*" maxlength="7" required>
  <p><button class="primary big">Continue</button></p>
  <details class="small"><summary>Phone lost or not with you?</summary><p>Type one of your <b>backup codes</b> instead (like <span class="mono">abcd-2345</span>). Each backup code works once.
  If you have none, ask an admin to reset your 2-step sign-in.</p>
  <label for="lb">Backup code</label><input id="lb" name="backup" autocapitalize="none" autocomplete="off" maxlength="12"></details>
  <p class="small"><button type="button" class="link" id="back">Back</button></p></form></div>`;
  let ticket = null;
  $("#lu").focus();
  $("#f").addEventListener("submit", guard(async e => {
    e.preventDefault();
    const fd = new FormData(e.target);
    const r = await api("/api/auth/login", { method: "POST", json: { username: fd.get("username"), password: fd.get("password") } });
    if (r.need_code) { ticket = r.ticket; $("#f").hidden = true; $("#f2").hidden = false; $("#lc").focus(); return; }
    signedIn(r);
  }));
  const lc = $("#lc"), lb = $("#lb");
  lb.addEventListener("input", () => { lc.required = !lb.value.trim(); });
  // Most phones paste or auto-fill the code: send it as soon as 6 digits are there.
  lc.addEventListener("input", () => { if (lc.value.replace(/\D/g, "").length === 6) $("#f2").requestSubmit(); });
  $("#f2").addEventListener("submit", guard(async e => {
    e.preventDefault();
    const code = lb.value.trim() || lc.value;
    try {
      const r = await api("/api/auth/login/code", { method: "POST", json: { ticket, code } });
      if (r.backup_codes_left !== undefined) toast(`Backup code used. ${r.backup_codes_left} left. Make new ones under My account.`);
      signedIn(r);
    } catch (err) { lc.value = ""; lb.value = ""; lc.focus(); throw err; }
  }));
  $("#back").addEventListener("click", () => { ticket = null; $("#f2").hidden = true; $("#f").hidden = false; $("#lp").value = ""; $("#lp").focus(); });
}
function signedIn(r) { ME.user = r.user; location.hash = r.user.must_setup_2fa ? "#/account" : "#/"; }

/* ------------------------------------------------------------------ my account / 2-step sign-in */
async function accountView(m) {
  const st = await api("/api/auth/2fa");
  const must = ME.user.must_setup_2fa;
  m.innerHTML = `<h1>My account</h1>
  <div class="card narrow"><p><b>${esc(ME.user.full_name)}</b> <span class="muted">(${esc(ME.user.username)}, ${esc(ME.user.role)})</span></p></div>
  <div class="card narrow" id="tfa"><h2>2-step sign-in ${pill(st.enabled ? "ON" : "OFF", st.enabled ? "good" : "poor")}</h2>
  ${must ? `<div class="notice warn"><b>Your admin has made 2-step sign-in compulsory.</b> Set it up now to continue. It takes about 2 minutes.</div>` : ""}
  ${st.enabled ? `<p>When you sign in, you type your password <b>and</b> a 6-digit code from the authenticator app on your phone. A stolen password alone is not enough.</p>
   <p>Backup codes left: <b>${st.backup_codes_left}</b>${st.backup_codes_left <= 3 ? ` ${pill("make new ones", "poor")}` : ""}</p>
   <div class="row"><input type="password" id="tpw" placeholder="Your password" autocomplete="current-password" style="max-width:260px">
   <button id="newbk">Make new backup codes</button>${st.required ? "" : `<button id="tfoff" class="bad">Switch off</button>`}</div>
   <p class="small muted">New phone? Ask an admin to reset your 2-step sign-in, then set it up again here.</p><div id="bk"></div>`
  : `<p>Protects your account even if someone learns your password. You need a phone with a free authenticator app:
   <b>Google Authenticator</b> or <b>Microsoft Authenticator</b> (Play Store / App Store). No SMS and no internet needed for the codes.</p>
   <p><button class="primary big" id="tfstart">Start setup</button></p><div id="tfsetup"></div>`}
  </div>
  <form class="card narrow" id="pwf"><h2>Change password</h2>
   <label>Current password</label><input type="password" name="old_password" autocomplete="current-password" required>
   <label>New password (at least 10 characters)</label><input type="password" name="new_password" autocomplete="new-password" minlength="10" required>
   <p><button class="primary">Change password</button></p><p class="small muted">This signs you out on your other devices.</p></form>`;
  $("#pwf").addEventListener("submit", guard(async e => {
    e.preventDefault(); await api("/api/auth/password", { method: "POST", json: Object.fromEntries(new FormData(e.target)) });
    toast("Password changed"); e.target.reset();
  }));
  if (st.enabled) {
    $("#newbk").addEventListener("click", guard(async () => {
      const r = await api("/api/auth/2fa/backup-codes", { method: "POST", json: { password: $("#tpw").value } });
      $("#tpw").value = ""; $("#bk").innerHTML = backupCodesHtml(r.backup_codes, "Your old backup codes no longer work."); wireBackup(r.backup_codes);
    }));
    const off = $("#tfoff");
    if (off) off.addEventListener("click", guard(async () => {
      if (!off.dataset.armed) { off.dataset.armed = 1; off.textContent = "Press again to switch off"; return; }
      await api("/api/auth/2fa/disable", { method: "POST", json: { password: $("#tpw").value } });
      ME.user.two_factor = false; toast("2-step sign-in is OFF"); route();
    }));
    return;
  }
  $("#tfstart").addEventListener("click", guard(async () => {
    const s = await api("/api/auth/2fa/setup", { method: "POST" });
    $("#tfstart").hidden = true;
    $("#tfsetup").innerHTML = `<ol class="steps">
     <li>Install <b>Google Authenticator</b> or <b>Microsoft Authenticator</b> on your phone, open it and press <b>+</b>.</li>
     <li><b>On a computer:</b> choose "Scan a QR code" and point the phone at this picture:
      <div class="qr"><img src="${s.qr}" alt="QR code for the authenticator app"></div>
      <b>On this phone:</b> <a class="btn" href="${esc(s.uri)}">Open authenticator app</a>
      <details class="small"><summary>QR or button not working? Type the key instead</summary>
      <p>Choose "Enter a setup key". Account: <b>${esc(s.issuer)}</b>. Key:</p><p class="mono key">${esc(s.key)}</p><p>Type: time-based.</p></details></li>
     <li>The app now shows a 6-digit code for <b>${esc(s.issuer)}</b>. Type it here:
      <div class="row"><input id="tfcode" class="otp" inputmode="numeric" autocomplete="one-time-code" maxlength="7" placeholder="123456" style="max-width:180px">
      <button class="primary" id="tfon">Switch on</button></div></li></ol>`;
    $("#tfcode").focus();
    $("#tfon").addEventListener("click", guard(async () => {
      const r = await api("/api/auth/2fa/enable", { method: "POST", json: { code: $("#tfcode").value } });
      ME.user.must_setup_2fa = false; ME.user.two_factor = true;
      $("#tfa").innerHTML = `<h2>2-step sign-in ${pill("ON", "good")}</h2><div class="notice ok">Done. From now on, sign in with your password and the code from your phone.</div>
        ${backupCodesHtml(r.backup_codes, "")}<p><a class="btn primary" href="#/">Continue</a></p>`;
      wireBackup(r.backup_codes); nav();
    }));
  }));
}
function backupCodesHtml(codes, note) {
  return `<div class="notice warn"><b>Save these backup codes now.</b> They are shown only once. If your phone is lost, each code lets you sign in one time.
   Write them on paper or keep them in a safe place (not on the same phone). ${esc(note)}</div>
   <div class="bkcodes mono">${codes.map(c => `<span>${esc(c)}</span>`).join("")}</div>
   <p class="row"><button id="bkcopy">Copy</button><button id="bkdl">Download as text file</button></p>`;
}
function wireBackup(codes) {
  const text = `ATR Tiger Stripes - backup codes for ${ME.user.username}\nEach code works once.\n\n${codes.join("\n")}\n`;
  $("#bkcopy").addEventListener("click", guard(async () => { await navigator.clipboard.writeText(text); toast("Copied"); }));
  $("#bkdl").addEventListener("click", () => {
    const a = document.createElement("a"); a.href = URL.createObjectURL(new Blob([text], { type: "text/plain" }));
    a.download = `atr-backup-codes-${ME.user.username}.txt`; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  });
}

/* ------------------------------------------------------------------ dashboard */
async function dashboard(m) {
  const s = await api("/api/stats");
  const n = k => s.images[k] || 0;
  const tig = (s.tigers.active || 0), prov = (s.tigers.provisional || 0);
  const rank = s.ai_rank_of_confirmed_matches;
  const totalConf = Object.values(rank).reduce((a, b) => a + b, 0);
  const top1 = rank["1"] || 0;
  m.innerHTML = `<h1>Dashboard</h1>
  <div class="grid g4">
    ${[["Tigers (verified)", tig, "#/tigers"], ["Provisional tigers", prov, "#/tigers"], ["Needs crop", n("needs_crop"), "#/queue/crop"],
      ["Waiting for review", n("pending_review"), "#/queue/first"], ["Waiting for admin", n("awaiting_second_review"), "#/queue/second"],
      ["Disputed", n("disputed"), "#/queue/disputed"], ["Uncertain", n("uncertain"), "#/queue/uncertain"],
      ["Processing / failed", n("processing") + n("failed"), "#/queue/processing"]]
      .concat(s.auto_accepted_unchecked ? [["Auto-accepted, not yet spot-checked", s.auto_accepted_unchecked, "#/queue/spotcheck"]] : [])
      .map(([l, v, href]) => `<a class="card" style="text-decoration:none;color:inherit" href="${href}"><div class="stat">${v}</div><div class="statl">${l}</div></a>`).join("")}
  </div>
  <div class="card"><h2>How often the reviewers picked the system's first suggestion</h2>
  <p>${totalConf ? `${top1} of ${totalConf} confirmed matches (${Math.round(100 * top1 / totalConf)}%) were the first suggestion.` : "No confirmed matches yet."}
  <span class="muted small">This monitors the matcher. It is not proof of identity, and is no substitute for testing on held-out photos (see docs/VALIDATION.md).</span></p>
  ${can("export") ? `<p><a class="btn" href="/api/export/detections.csv">Download detections (CSV)</a> ${can("view_gps") ? `<a class="btn" href="/api/export/detections.geojson">GeoJSON with GPS (restricted)</a>` : ""}</p>` : ""}
  </div>`;
}

/* ------------------------------------------------------------------ upload */
async function upload(m) {
  m.innerHTML = `<h1>Upload camera-trap photos</h1>
  <div class="notice">The original file is stored unchanged with its SHA-256 checksum. Exact copies of a photo already in the system are refused automatically, and near-identical copies are flagged.</div>
  <form id="f" class="card">
  <div class="drop" id="drop"><b>Drop photos or whole folders here</b><br>
    <span class="small muted">or</span> <label class="btn" style="display:inline-block">Choose photos<input type="file" id="files" multiple accept=".jpg,.jpeg,.png,.tif,.tiff" hidden></label>
    <label class="btn" style="display:inline-block">Choose a folder<input type="file" id="folder" webkitdirectory multiple hidden></label>
    <div class="small muted">Sub-folders are included. Only JPG, PNG and TIFF photos are uploaded; other files are skipped.</div></div>
  <p class="small" id="fcount"></p>
  <label id="byfolder-l" hidden><input type="checkbox" id="byfolder" style="width:auto"> Use each photo's folder name as its Camera ID (for cards sorted into one folder per camera)</label>
  <div class="grid g4">
    <div><label>Camera ID</label><input name="camera_id" placeholder="blank = auto from GPS (e.g. 300A)"></div>
    <div><label>Grid ID</label><input name="grid_id" placeholder="auto from GPS if grid map loaded"></div>
    <div><label>Date and time (used if the photo has no EXIF time)</label><input name="captured_at" type="datetime-local"></div>
    <div><label>Body side shown</label><select name="viewpoint"><option value="unknown">Unknown / mixed</option><option value="left">Left flank</option><option value="right">Right flank</option><option value="front">Front</option></select></div>
    <div><label>Range</label><input name="range_name" placeholder="auto from GPS if boundaries loaded"></div>
    <div><label>Beat</label><input name="beat" placeholder="auto from GPS if boundaries loaded"></div>
    <div><label>Compartment</label><input name="compartment" placeholder="auto from GPS if boundaries loaded"></div>
    <div><label>Location name</label><input name="location_name"></div>
    <div><label>Survey session</label><input name="session_label" placeholder="e.g. Phase IV 2026-27"></div>
    <div><label>Latitude (restricted)</label><input name="lat" inputmode="decimal"></div>
    <div><label>Longitude (restricted)</label><input name="lon" inputmode="decimal"></div>
  </div>
  <p class="small" id="area"></p>
  <label>Notes</label><textarea name="notes"></textarea>
  <p class="row"><button class="primary" id="go">Upload</button> <button type="button" id="stop" hidden>Stop after this batch</button></p>
  <div id="prog" hidden><div class="bar"><div id="barin"></div></div><p class="small" id="progt"></p></div></form>
  <div id="res"></div>`;
  const files = $("#files"), folder = $("#folder"), drop = $("#drop");
  const uf = $("#f");
  const findArea = guard(async () => {
    const lat = parseFloat(uf.elements.lat.value), lon = parseFloat(uf.elements.lon.value);
    if (isNaN(lat) || isNaN(lon)) { $("#area").textContent = ""; return; }
    const a = await api(`/api/areas/lookup?lat=${lat}&lon=${lon}`);
    if (!a.range_name && !a.beat && !a.compartment && !a.grid_id) { $("#area").textContent = "GPS point is outside the loaded boundary maps (or none are loaded). Type range, beat and camera ID by hand."; return; }
    $("#area").innerHTML = `From the boundary map: <b>Range</b> ${esc(a.range_name || "—")} · <b>Beat</b> ${esc(a.beat || "—")} · <b>Compartment</b> ${esc(a.compartment || "—")} · <b>Grid</b> ${esc(a.grid_id || "—")}. These will be used.`
      + (a.camera_id ? ` Leave Camera ID blank to use <b>${esc(a.camera_id)}</b>, or type just a letter (e.g. B) for ${esc(a.grid_id)}B.` : "");
    for (const k of ["range_name", "beat", "compartment", "grid_id"]) if (a[k]) uf.elements[k].value = a[k];
    uf.elements.camera_id.placeholder = a.camera_id ? `blank = ${a.camera_id}` : "blank = auto from GPS (e.g. 300A)";
  });
  uf.elements.lat.addEventListener("change", findArea); uf.elements.lon.addEventListener("change", findArea);
  const IMG = /\.(jpe?g|png|tiff?)$/i;
  const dirOf = path => { const parts = (path || "").split("/").filter(Boolean); return parts.length > 1 ? parts[parts.length - 2] : ""; };
  let picked = [], skipped = 0;  // [{file, path}]
  const setPicked = list => {
    const ok = list.filter(x => IMG.test(x.file.name) && !x.file.name.startsWith("."));
    skipped = list.length - ok.length;
    ok.sort((a, b) => a.path.localeCompare(b.path, undefined, { numeric: true }));
    picked = ok; show();
  };
  const show = () => {
    const dirs = new Set(picked.map(x => dirOf(x.path)).filter(Boolean));
    const mb = picked.reduce((a, x) => a + x.file.size, 0) / 1048576;
    $("#fcount").textContent = picked.length ? `${picked.length} photo(s) selected (${mb.toFixed(0)} MB)${dirs.size ? ` in ${dirs.size} folder(s)` : ""}${skipped ? `, ${skipped} other file(s) skipped` : ""}.` : (skipped ? `No photos found (${skipped} other files).` : "");
    $("#byfolder-l").hidden = dirs.size < 1;
  };
  files.addEventListener("change", () => { setPicked([...files.files].map(f => ({ file: f, path: f.name }))); });
  folder.addEventListener("change", () => { setPicked([...folder.files].map(f => ({ file: f, path: f.webkitRelativePath || f.name }))); });
  // Dropped folders: walk them with the File System entries API
  const walk = (entry, path, out) => new Promise(res => {
    if (entry.isFile) entry.file(f => { out.push({ file: f, path: path + f.name }); res(); }, () => res());
    else if (entry.isDirectory) {
      const rd = entry.createReader(), all = [];
      const more = () => rd.readEntries(async ents => {
        if (!ents.length) { for (const e of all) await walk(e, path + entry.name + "/", out); res(); }
        else { all.push(...ents); more(); }
      }, () => res());
      more();
    } else res();
  });
  drop.addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", guard(async e => {
    e.preventDefault(); drop.classList.remove("over");
    const items = [...(e.dataTransfer.items || [])].map(i => i.webkitGetAsEntry && i.webkitGetAsEntry()).filter(Boolean);
    $("#fcount").textContent = "Reading folders…";
    if (items.length) { const out = []; for (const it of items) await walk(it, "", out); setPicked(out); }
    else setPicked([...e.dataTransfer.files].map(f => ({ file: f, path: f.name })));
  }));
  let stopping = false;
  $("#stop").addEventListener("click", () => { stopping = true; $("#stop").textContent = "Stopping…"; });
  const row = x => `<tr><td>${esc(x.filename)}</td><td>${x.result === "created" ? pill("added", "good") : x.result === "duplicate" ? pill("duplicate - not added", "poor") : pill("error", "poor")}</td>
        <td>${esc(x.message || "")}${x.result === "created" && (x.camera_id || x.range_name || x.beat || x.compartment) ? `<div class="small">${esc([x.camera_id, x.grid_id && "Grid " + x.grid_id, x.range_name, x.beat, x.compartment && "Compt " + x.compartment].filter(Boolean).join(" / "))}${x.area_source === "kml" ? " (area from boundary map)" : ""}</div>` : ""}${x.warning ? `<div class="notice warn">${esc(x.warning)}</div>` : ""}
        ${x.image_id ? ` <a href="#/review/${x.image_id}">open #${x.image_id}</a>` : ""}</td></tr>`;
  $("#f").addEventListener("submit", guard(async e => {
    e.preventDefault();
    if (!picked.length) throw new Error("Choose photos or a folder first");
    const byFolder = $("#byfolder").checked && !$("#byfolder-l").hidden;
    if (byFolder && picked.some(x => !dirOf(x.path))) throw new Error("Some photos are not inside a folder. Untick the folder option or type a Camera ID.");
    const base = [...new FormData(e.target)];
    // batches: one camera per batch, at most 10 photos or ~150 MB
    const batches = [];
    for (const x of picked) {
      const cam = byFolder ? dirOf(x.path) : null;
      let b = batches[batches.length - 1];
      if (!b || b.cam !== cam || b.items.length >= 10 || b.bytes + x.file.size > 150 * 1048576) { b = { cam, items: [], bytes: 0 }; batches.push(b); }
      b.items.push(x); b.bytes += x.file.size;
    }
    const total = picked.length, results = [];
    let done = 0;
    stopping = false;
    $("#go").disabled = true; $("#stop").hidden = false; $("#stop").textContent = "Stop after this batch"; $("#prog").hidden = false;
    const tally = () => {
      const c = k => results.filter(r => r.result === k).length;
      $("#barin").style.width = `${Math.round(100 * done / total)}%`;
      $("#progt").textContent = `${done} of ${total} uploaded · ${c("created")} added · ${c("duplicate")} duplicates · ${c("error")} errors`;
    };
    tally();
    try {
      for (const b of batches) {
        if (stopping) break;
        const fd = new FormData();
        for (const [k, v] of base) if (k !== "camera_id" || !b.cam) fd.append(k, v);
        if (b.cam) fd.append("camera_id", b.cam);
        b.items.forEach(x => fd.append("files", x.file, x.file.name));
        let r;
        for (let attempt = 1; ; attempt++) {
          try { r = await api("/api/images", { method: "POST", body: fd }); break; }
          catch (err) {
            if (attempt >= 3 || /sign in/i.test(err.message)) { r = { results: b.items.map(x => ({ filename: x.path, result: "error", message: err.message })) }; break; }
            await new Promise(ok => setTimeout(ok, 2000 * attempt));
          }
        }
        r.results.forEach((x, i) => { x.filename = b.items[i] ? b.items[i].path : x.filename; if (b.cam && !x.camera_id) x.camera_id = b.cam; });
        results.push(...r.results); done += b.items.length; tally();
      }
    } finally { $("#go").disabled = false; $("#stop").hidden = true; }
    const stoppedAt = done < total ? `<div class="notice warn">Stopped: ${total - done} photo(s) were not sent. Choose the same folder again to continue; photos already uploaded are recognised as duplicates and skipped.</div>` : "";
    const order = { error: 0, created: 1, duplicate: 2 };
    results.sort((a, b) => (order[a.result] ?? 3) - (order[b.result] ?? 3));
    $("#res").innerHTML = `<div class="card"><h2>Result</h2>${stoppedAt}<p>${$("#progt").textContent}</p>
      <table><tr><th>File</th><th>Result</th><th>Details</th></tr>${results.slice(0, 500).map(row).join("")}</table>
      ${results.length > 500 ? `<p class="muted">Showing the first 500 of ${results.length}.</p>` : ""}
      <p><a class="btn primary" href="#/queue/crop">Go to crop queue</a></p></div>`;
    picked = []; skipped = 0; files.value = ""; folder.value = ""; show(); nav();
  }));
}

/* ------------------------------------------------------------------ queues */
async function queue(m, kind = "first") {
  const titles = { crop: "Crop queue - draw a box around the tiger's flank", first: "Review queue", second: "Admin check (two-person verification)",
    disputed: "Disputes - reviewers disagreed", uncertain: "Uncertain photos", processing: "Processing / failed",
    spotcheck: "Spot-check auto-accepted matches" };
  const rows = await api(`/api/review/queue?kind=${kind}`);
  const target = kind === "crop" ? "crop" : "review";
  m.innerHTML = `<h1>${titles[kind] || kind}</h1>
  ${kind === "spotcheck" ? `<div class="notice warn">These matches were confirmed by the automatic rule, not by a person. Open each one, compare the stripes, and press <b>Looks right</b> or <b>Wrong - undo</b>.</div>` : ""}
  ${kind === "second" ? `<div class="notice">An admin confirms each new tiger and each match decided by a biologist. Your own first reviews are marked and cannot be confirmed by you.</div>` : ""}
  ${rows.length ? `<div class="thumbs">${rows.map(r => `<a class="thumb" href="#/${target}/${r.id}"><img loading="lazy" src="${imgUrl(r.id, "thumb")}" alt="">
  <div><b>#${r.id}</b> ${esc(r.camera_id)} · ${esc(r.viewpoint)} ${r.is_night_ir ? pill("IR", "ir") : ""} ${qpill(r.quality_grade)}<br>${fmt(r.captured_at)}
  ${r.top_candidate && r.top_candidate.band !== "weak" ? `<br><span class="ai-label">AI suggests</span> ${tLabel(r.top_candidate.tiger_code, r.top_candidate.tiger_name)} ${pill(r.top_candidate.band, r.top_candidate.band)}`
    : r.status === "pending_review" ? `<br><span class="muted">No likely match found</span>` : ""}
  ${r.auto_accepted ? `<br>${pill("auto-accepted", "auto")} → ${tName(r.tiger_code, r.tiger_name)}` : ""}
  ${r.first_review ? `<br>1st: ${esc(r.first_review.decision)} by ${esc(r.first_review.reviewer)}${r.mine ? " (you)" : ""}` : ""}
  ${r.near_duplicate_of_id ? `<br>${pill("near-duplicate of #" + r.near_duplicate_of_id, "fair")}` : ""}
  ${r.status === "failed" ? `<br>${pill("failed", "poor")}` : ""}</div></a>`).join("")}</div>` : `<p class="muted">Nothing here.</p>`}`;
}

/* ------------------------------------------------------------------ crop */
async function cropView(m, id) {
  const img = await api(`/api/images/${id}`);
  m.innerHTML = `<h1>Crop photo #${img.id} <span class="small muted">${esc(img.original_filename)}</span></h1>
  <div class="grid g2" style="grid-template-columns:2fr 1fr">
   <div class="card"><div class="cropwrap" id="cw"><img id="ci" src="${imgUrl(img.id, "display")}" alt="" draggable="false"><div class="cropbox" id="cb" hidden></div></div>
   <p class="small muted">Drag a box over the body side with the clearest stripes, shoulder to hip. Leave out the face, legs, grass and other animals where you can. Hatched bands are the camera's data strip and are ignored.</p></div>
   <div class="card"><h3>Body side</h3><div class="row" id="vp">${["left", "right", "front", "unknown"].map(v => `<button data-v="${v}" class="${img.viewpoint === v ? "sel" : ""}">${v}</button>`).join("")}</div>
   <p class="small muted">Left flank = the tiger's left side faces the camera (head usually to the left of the picture).</p>
   <p><button class="primary" id="save" disabled>Save crop and find matches</button></p>
   <p><button id="whole">Use whole photo (not recommended)</button></p>
   <div class="kv small"><div>Camera</div><div>${esc(img.camera_id)}</div><div>Captured</div><div>${fmt(img.captured_at)}</div><div>Size</div><div>${img.width}×${img.height}</div></div>
   ${img.near_duplicate_of_id ? `<div class="notice warn">Almost identical to <a href="#/review/${img.near_duplicate_of_id}">#${img.near_duplicate_of_id}</a>. If it is the same frame, ask an admin to archive this copy.</div>` : ""}
   </div></div>`;
  let vp = img.viewpoint, box = img.crop_box ? [...img.crop_box] : null;
  $$("#vp button").forEach(b => b.addEventListener("click", () => { vp = b.dataset.v; $$("#vp button").forEach(x => x.classList.toggle("sel", x === b)); }));
  const ci = $("#ci"), cb = $("#cb"), cw = $("#cw");
  const scale = () => ci.clientWidth / img.width;
  const draw = () => {
    if (!box) { cb.hidden = true; return; }
    const s = scale(); cb.hidden = false;
    Object.assign(cb.style, { left: box[0] * s + "px", top: box[1] * s + "px", width: box[2] * s + "px", height: box[3] * s + "px" });
    $("#save").disabled = false;
  };
  ci.addEventListener("load", () => {
    const s = scale(), [t, b] = img.info_strip || [0, 0];
    if (t) cw.insertAdjacentHTML("beforeend", `<div class="strip" style="top:0;height:${t * s}px"></div>`);
    if (b) cw.insertAdjacentHTML("beforeend", `<div class="strip" style="bottom:0;height:${b * s}px"></div>`);
    draw();
  });
  let start = null;
  const pos = e => { const r = ci.getBoundingClientRect(); const p = e.touches ? e.touches[0] : e; return [(p.clientX - r.left) / scale(), (p.clientY - r.top) / scale()]; };
  const down = e => { e.preventDefault(); start = pos(e); };
  const move = e => {
    if (!start) return; const p = pos(e);
    const x = Math.max(0, Math.min(start[0], p[0])), y = Math.max(0, Math.min(start[1], p[1]));
    box = [x, y, Math.min(img.width, Math.max(start[0], p[0])) - x, Math.min(img.height, Math.max(start[1], p[1])) - y]; draw();
  };
  const up = () => { start = null; };
  cw.addEventListener("mousedown", down); window.addEventListener("mousemove", move); window.addEventListener("mouseup", up);
  cw.addEventListener("touchstart", down, { passive: false }); cw.addEventListener("touchmove", move); cw.addEventListener("touchend", up);
  const save = async whole => {
    await api(`/api/images/${img.id}/crop`, { method: "PUT", json: { box: whole ? null : box, viewpoint: vp } });
    toast("Saved. Matching…");
    const q = await api("/api/review/queue?kind=crop");
    const next = q.find(r => r.id !== img.id);
    location.hash = next ? `#/crop/${next.id}` : `#/review/${img.id}`;
  };
  $("#save").addEventListener("click", guard(() => save(false)));
  $("#whole").addEventListener("click", guard(() => save(true)));
}

/* ------------------------------------------------------------------ review */
async function reviewView(m, id) {
  let img = await api(`/api/images/${id}`);
  if (img.status === "processing") {
    m.innerHTML = `<p>Photo #${img.id} is being processed…</p>`;
    setTimeout(() => { if (location.hash === `#/review/${id}`) route(); }, 2000); return;
  }
  const tigersList = await api("/api/tigers");
  const cands = (img.candidates || []).filter(c => !c.pending_peer);
  const peers = (img.candidates || []).filter(c => c.pending_peer);
  const q = img.quality || {};
  const mode = img.status === "awaiting_second_review" ? "second" : img.status === "disputed" ? "dispute"
    : ["pending_review", "uncertain"].includes(img.status) ? "first" : "done";
  const first = (img.reviews || []).filter(r => r.stage === 1).slice(-1)[0];
  m.innerHTML = `<h1>Photo #${img.id} ${statusPill(img.status)} ${img.tiger_code ? `→ <a href="#/tiger/${img.tiger_id}">${tName(img.tiger_code, img.tiger_name)}</a>${tSub(img.tiger_code, img.tiger_name)}` : ""} ${img.auto_accepted ? pill(img.auto_checked ? "auto-accepted · spot-checked" : "auto-accepted · not yet checked", "auto") : ""}</h1>
  <div class="grid g2" style="grid-template-columns:5fr 6fr">
  <div>
    <div class="card"><h3>Photo being identified</h3>
      <img class="full" src="${imgUrl(img.id, img.crop_box ? "crop" : "display")}" alt="">
      <p class="row small">${img.is_night_ir ? pill("night / infrared", "ir") : pill("day")} ${qpill(img.quality_grade)} ${pill("side: " + img.viewpoint)}
      ${can("set_crop") && ["pending_review", "uncertain", "needs_crop", "failed"].includes(img.status) ? `<a href="#/crop/${img.id}">change crop / side</a>` : ""}</p>
      ${(q.problems || []).length ? `<div class="notice ${img.quality_grade === "poor" ? "bad" : "warn"}">${q.problems.map(esc).join("; ")}</div>` : ""}
      ${img.processing_error ? `<div class="notice bad">${esc(img.processing_error)}</div>` : ""}
      <details><summary class="small">Full frame and metadata</summary><img class="full" src="${imgUrl(img.id, "display")}" alt="">
      <div class="kv small" style="margin-top:8px">
       <div>Camera / grid</div><div>${esc(img.camera_id)} / ${esc(img.grid_id || "—")}</div>
       <div>Captured</div><div>${fmt(img.captured_at)} <span class="muted">(${esc(img.captured_at_source)})</span></div>
       <div>Range / beat / compartment</div><div>${esc(img.range_name || "—")} / ${esc(img.beat || "—")} / ${esc(img.compartment || "—")} ${img.area_source === "kml" ? `<span class="muted">(from boundary map)</span>` : ""}</div>
       <div>Location</div><div>${esc(img.location_name || "—")} ${img.lat !== undefined ? `<span class="mono">${img.lat}, ${img.lon}</span>` : (img.gps_restricted ? `<span class="muted">(GPS restricted)</span>` : "")}</div>
       <div>File</div><div>${esc(img.original_filename)} · ${img.width}×${img.height}</div>
       <div>SHA-256</div><div class="mono">${img.sha256}</div>
       <div>Quality</div><div>sharpness ${q.sharpness ?? "—"}, brightness ${q.brightness ?? "—"}, contrast ${q.contrast ?? "—"}, ${q.width ?? "?"}×${q.height ?? "?"}px crop, ${img.keypoint_count ?? 0} stripe points</div>
      </div>${can("download_original") ? `<p><a class="btn" href="${imgUrl(img.id, "original")}">Download original</a> <button id="chk">Verify checksum</button></p>` : ""}</details>
    </div>
    ${decisionPanel(img, mode, first, cands, tigersList)}
    ${(img.reviews || []).length ? `<div class="card"><h3>Review history</h3><table><tr><th>Stage</th><th>Decision</th><th>By</th><th>When</th><th>Reason</th></tr>
      ${img.reviews.map(r => `<tr><td>${["", "1st", "2nd", "resolution"][r.stage]}</td><td>${esc(r.decision)}${r.agrees === false ? " " + pill("disagreed", "poor") : r.agrees ? " " + pill("agreed", "good") : ""}${r.tiger_id ? " · " + esc(tigerCode(tigersList, r.tiger_id)) : ""}</td><td>${esc(r.reviewer)}</td><td>${fmt(r.at)}</td><td>${esc(r.reason || "")}</td></tr>`).join("")}</table></div>` : ""}
  </div>
  <div>
    <div class="notice"><b>Suggested matches only.</b> The scores count stripe points that line up between the two photos. They help you choose what to compare. They are not proof of identity. Compare the stripes yourself.</div>
    ${img.viewpoint === "unknown" ? `<div class="notice warn">Body side unknown: compared against all sides. Set the side before deciding.</div>` : ""}
    ${cands.length && cands.every(c => c.band === "weak") ? `<div class="notice warn">No likely match: every comparison below is weak (few matching stripe points). If none looks right, this may be a new tiger.</div>` : ""}
    ${cands.length ? cands.map(c => candCard(img, c)).join("") : `<div class="card"><p>No similar tiger found among verified ${esc(img.viewpoint)}-side photos.${tigersList.length ? "" : " The database has no tigers yet."}</p></div>`}
    ${peers.length ? `<div class="card"><h3>Similar photos still waiting for review</h3><p class="small muted">These may be the same animal. Review them together so one tiger does not get two IDs.</p>
      <div class="thumbs">${peers.map(p => `<a class="thumb" href="#/review/${p.image_id}"><img src="${imgUrl(p.image_id, "crop")}" alt=""><div>#${p.image_id} ${pill(p.inliers + " pts", p.band)}</div></a>`).join("")}</div></div>` : ""}
  </div></div>`;
  wireReview(img, mode, first);
  $$("[data-show]").forEach(b => b.addEventListener("click", () => {
    const fig = $(`#vis-${b.dataset.show}`); fig.hidden = !fig.hidden;
    if (!fig.dataset.loaded) { fig.innerHTML = `<img class="full" src="/api/images/${img.id}/compare/${b.dataset.show}" alt="matching stripe points">`; fig.dataset.loaded = 1; }
  }));
  const chk = $("#chk"); if (chk) chk.addEventListener("click", guard(async () => {
    const r = await api(`/api/images/${img.id}/verify-checksum`); toast(r.ok ? "Original file matches its SHA-256 checksum" : "CHECKSUM MISMATCH - report to admin", !r.ok);
  }));
}
const tigerCode = (list, id) => { const t = list.find(t => t.id === id) || {}; return (t.name || "").trim() || t.code || `tiger ${id}`; };

function candCard(img, c) {
  return `<div class="cand" data-cand="${c.tiger_id}"><div class="row" style="justify-content:space-between">
   <div><span class="ai-label">Suggestion ${c.rank}</span> <b style="font-size:17px"><a href="#/tiger/${c.tiger_id}">${tName(c.tiger_code, c.tiger_name)}</a></b>${tSub(c.tiger_code, c.tiger_name)}
   ${c.tiger_status === "provisional" ? pill("provisional", "prov") : ""}</div>
   <div>${pill(c.inliers + " matching points · " + c.band, c.band)} ${c.embedding_similarity != null ? pill("embedding " + c.embedding_similarity) : ""}</div></div>
   <div class="pair" style="margin-top:8px"><figure style="margin:0"><img src="${imgUrl(img.id, "crop")}" alt=""><figcaption>This photo · ${esc(img.viewpoint)} ${img.is_night_ir ? "· IR" : ""}</figcaption></figure>
   <figure style="margin:0"><img src="${imgUrl(c.ref_image_id, "crop")}" alt=""><figcaption>${tName(c.tiger_code, c.tiger_name)} photo #${c.ref_image_id} · ${esc(c.ref_viewpoint)} ${c.ref_night_ir ? "· IR" : ""} · best of ${c.refs_compared} compared</figcaption></figure></div>
   <p class="row"><button data-show="${c.ref_image_id}">Show matching stripe points</button>
   ${["pending_review", "uncertain"].includes(img.status) && can("review") ? `<button class="ok" data-pick="${c.tiger_id}">This is ${tName(c.tiger_code, c.tiger_name)}</button>` : ""}</p>
   <div id="vis-${c.ref_image_id}" hidden></div></div>`;
}

function tigerOptions(list, sel) {
  return `<option value="">— choose tiger —</option>` + list.map(t => `<option value="${t.id}" ${t.id === sel ? "selected" : ""}>${tName(t.code, t.name)}${(t.name || "").trim() ? ` (${esc(t.code)})` : ""} ${t.status === "provisional" ? "(provisional)" : ""}</option>`).join("");
}

function decisionPanel(img, mode, first, cands, tigersList) {
  if (!can("review") && !can("resolve_dispute")) return "";
  if (mode === "first" && can("review")) return `<div class="card" id="dp"><h3>Your decision</h3>
    <label><input type="checkbox" id="species" checked style="width:auto"> The animal in the photo is a tiger</label>
    <label>Body side</label><select id="vpsel">${["left", "right", "front", "unknown"].map(v => `<option ${v === img.viewpoint ? "selected" : ""}>${v}</option>`).join("")}</select>
    <div class="row" style="margin-top:10px">
      <button class="ok" data-d="confirmed_match">Confirmed match</button><button class="primary" data-d="new_tiger">New tiger</button>
      <button class="warn" data-d="uncertain">Uncertain</button><button class="bad" data-d="rejected">Reject photo</button></div>
    <div id="dx" style="margin-top:10px">
      <div data-for="confirmed_match" hidden><label>Tiger</label><select id="tsel">${tigerOptions(tigersList, cands[0] && cands[0].tiger_id)}</select></div>
      <div data-for="new_tiger" hidden class="grid g3"><div><label>Tiger name (e.g. ATR M 23)</label><input id="nt_name"></div>
        <div><label>Sex</label><select id="nt_sex"><option>unknown</option><option>male</option><option>female</option></select></div>
        <div><label>Age class</label><select id="nt_age"><option>unknown</option><option>cub</option><option>subadult</option><option>adult</option></select></div>
        <p class="small muted" style="grid-column:1/-1">The new ID is provisional until an admin agrees.</p></div>
      ${img.quality_grade === "poor" ? `<div><label>Quality is poor. To identify anyway, give a reason (otherwise reject the photo):</label><input id="qo"></div>` : ""}
      <label>Reason / notes (required for uncertain, reject, new flank, or overruling a strong suggestion)</label><textarea id="reason"></textarea>
      <p><button class="primary" id="submit" disabled>Submit decision</button></p></div></div>`;
  if (mode === "second" && can("second_review")) {
    const mine = first && first.reviewer_username === ME.user.username;
    return `<div class="card" id="dp"><h3>Admin check</h3>
    <p>First reviewer <b>${esc(first.reviewer)}</b> decided <b>${esc(first.decision)}</b>${first.tiger_id ? ` → <b>${esc(tigerCode(tigersList, first.tiger_id))}</b>` : ""}${first.reason ? `: “${esc(first.reason)}”` : ""}.</p>
    ${mine ? `<div class="notice warn">You made the first review. Another admin must do the check.</div>` : `
    <div class="row"><button class="ok" id="agree">I agree</button><button class="bad" id="disagree">I disagree</button></div>
    <div id="dis" hidden><label>What do you think it is?</label><select id="altd"><option value="uncertain">Uncertain</option><option value="confirmed_match">A different known tiger</option><option value="new_tiger">A new tiger</option><option value="rejected">Should be rejected</option></select>
    <select id="altt" style="margin-top:6px">${tigerOptions(tigersList)}</select>
    <label>Reason (required)</label><textarea id="dreason"></textarea><p><button class="bad" id="dsend">Record disagreement</button></p></div>`}</div>`;
  }
  if (mode === "dispute" && can("resolve_dispute")) return `<div class="card" id="dp"><h3>Resolve dispute</h3>
    <p class="small muted">Both reviews stay on record. Your resolution is the final decision.</p>
    <select id="rd"><option value="confirmed_match">Confirmed match</option><option value="new_tiger">New tiger</option><option value="uncertain">Uncertain</option><option value="rejected">Rejected</option></select>
    <select id="rt" style="margin-top:6px">${tigerOptions(tigersList, img.tiger_id)}</select>
    <label>Reason (required)</label><textarea id="rreason"></textarea><p><button class="primary" id="rsend">Resolve</button></p></div>`;
  if (mode === "dispute") return `<div class="card"><p>Reviewers disagree. An administrator will resolve it.</p></div>`;
  if (img.auto_accepted && !img.auto_checked && img.status === "confirmed" && can("review")) return `<div class="card" id="dp"><h3>Spot-check this automatic match</h3>
    <div class="notice warn">No person has looked at this yet. The automatic rule matched it to <b>${tName(img.tiger_code, img.tiger_name)}</b>${first && first.suggested_score ? ` (${first.suggested_score} matching points)` : ""}. Compare the stripes on the right.</div>
    <div class="row"><button class="ok" id="spok">Looks right</button><button class="bad" id="spbad">Wrong - undo</button></div>
    <div id="spw" hidden><label>What is wrong? (required)</label><textarea id="spr"></textarea>
    <p class="small muted">The photo goes back to the review queue without an identity. The automatic decision and your reason stay on record.</p>
    <p><button class="bad" id="spsend">Undo the automatic match</button></p></div></div>`;
  return "";
}

function wireReview(img, mode, first) {
  const after = async () => { toast("Decision recorded"); await nav(); const q = await api(`/api/review/queue?kind=${mode === "second" ? "second" : "first"}`); const n = q.find(r => r.id !== img.id && !r.mine); location.hash = n ? `#/review/${n.id}` : `#/review/${img.id}`; if (!n) route(); };
  if (mode === "first" && $("#dp")) {
    let d = null;
    const pick = v => { d = v; $$("[data-d]").forEach(b => b.classList.toggle("sel", b.dataset.d === v)); $$("[data-for]").forEach(x => x.hidden = x.dataset.for !== v); $("#submit").disabled = false; };
    $$("[data-d]").forEach(b => b.addEventListener("click", () => pick(b.dataset.d)));
    $$("[data-pick]").forEach(b => b.addEventListener("click", () => { pick("confirmed_match"); $("#tsel").value = b.dataset.pick; $("#dp").scrollIntoView({ behavior: "smooth" }); }));
    $("#submit").addEventListener("click", guard(async () => {
      const body = { decision: d, viewpoint: $("#vpsel").value, reason: $("#reason").value, species_confirmed_tiger: $("#species").checked };
      if (d === "confirmed_match") { body.tiger_id = +$("#tsel").value; if (!body.tiger_id) throw new Error("Choose the tiger"); }
      if (d === "new_tiger") body.new_tiger = { name: $("#nt_name").value, sex: $("#nt_sex").value, age_class: $("#nt_age").value };
      if ($("#qo")) body.quality_override_reason = $("#qo").value;
      await api(`/api/images/${img.id}/review`, { method: "POST", json: body }); await after();
    }));
  }
  if (mode === "second" && $("#agree")) {
    $("#agree").addEventListener("click", guard(async () => { await api(`/api/images/${img.id}/second-review`, { method: "POST", json: { agree: true } }); await after(); }));
    $("#disagree").addEventListener("click", () => $("#dis").hidden = false);
    $("#dsend").addEventListener("click", guard(async () => {
      await api(`/api/images/${img.id}/second-review`, { method: "POST", json: { agree: false, decision: $("#altd").value, tiger_id: +$("#altt").value || null, reason: $("#dreason").value } }); await after();
    }));
  }
  if ($("#spok")) {
    const next = async msg => { toast(msg); await nav(); const q = await api("/api/review/queue?kind=spotcheck"); const n = q.find(r => r.id !== img.id); if (n) location.hash = `#/review/${n.id}`; else route(); };
    $("#spok").addEventListener("click", guard(async () => { await api(`/api/images/${img.id}/spot-check`, { method: "POST", json: { correct: true } }); await next("Marked as checked"); }));
    $("#spbad").addEventListener("click", () => $("#spw").hidden = false);
    $("#spsend").addEventListener("click", guard(async () => { await api(`/api/images/${img.id}/spot-check`, { method: "POST", json: { correct: false, reason: $("#spr").value } }); await next("Automatic match undone"); }));
  }
  if (mode === "dispute" && $("#rsend")) $("#rsend").addEventListener("click", guard(async () => {
    await api(`/api/images/${img.id}/resolve`, { method: "POST", json: { decision: $("#rd").value, tiger_id: +$("#rt").value || null, reason: $("#rreason").value } });
    toast("Resolved"); route();
  }));
}

/* ------------------------------------------------------------------ tigers */
async function tigers(m) {
  const list = await api("/api/tigers");
  m.innerHTML = `<h1>Tigers (${list.length})</h1>
  <input id="flt" placeholder="Search ID or name" style="max-width:320px;margin-bottom:12px">
  <div class="thumbs" style="grid-template-columns:repeat(auto-fill,minmax(250px,1fr))">${list.map(t => `<a class="thumb" data-s="${esc((t.code + " " + (t.name || "")).toLowerCase())}" href="#/tiger/${t.id}">
   <div class="pair" style="padding:6px">${["left", "right"].map(s => t.reference_images[s] ? `<img src="${imgUrl(t.reference_images[s], "crop")}" alt="" style="height:90px;object-fit:cover">` : `<div class="muted small" style="height:90px;display:flex;align-items:center;justify-content:center;background:#f1eee8;border-radius:6px">no ${s} flank</div>`).join("")}</div>
   <div><b style="font-size:16px">${tName(t.code, t.name)}</b>${tSub(t.code, t.name)} ${t.status === "provisional" ? pill("provisional", "prov") : ""}<br>
   ${esc(t.sex)} · ${esc(t.age_class)} · ${t.detections} detections (L ${t.left_count} / R ${t.right_count})<br>
   <span class="muted">${fmtD(t.first_seen)} – ${fmtD(t.last_seen)}</span></div></a>`).join("")}</div>`;
  $("#flt").addEventListener("input", e => { const v = e.target.value.toLowerCase(); $$("[data-s]").forEach(x => x.hidden = !x.dataset.s.includes(v)); });
}

async function tigerView(m, id) {
  const t = await api(`/api/tigers/${id}`);
  const side = s => t.images.filter(i => i.viewpoint === s && ["confirmed", "new_tiger"].includes(i.status));
  const gallery = imgs => imgs.length ? `<div class="thumbs">${imgs.map(i => `<a class="thumb" href="#/review/${i.id}"><img src="${imgUrl(i.id, "crop")}" alt="">
     <div>#${i.id} ${i.is_reference ? pill("reference", "good") : ""} ${i.is_night_ir ? pill("IR", "ir") : ""}<br>${fmt(i.captured_at)}<br>${esc(i.camera_id)} · ${esc(i.beat || "")}</div></a>`).join("")}</div>` : `<p class="muted small">None yet.</p>`;
  const pending = t.images.filter(i => !["confirmed", "new_tiger"].includes(i.status));
  m.innerHTML = `<h1>${tName(t.code, t.name)}${tSub(t.code, t.name)} ${t.status !== "active" ? pill(t.status, "prov") : ""}</h1>
  ${t.merged_into_id ? `<div class="notice warn">Merged into <a href="#/tiger/${t.merged_into_id}">another profile</a>.</div>` : ""}
  <div class="grid g2"><div class="card"><div class="kv">
   <div>Tiger name</div><div><b>${esc(t.name || "—")}</b></div><div>System ID (optional)</div><div>${esc(t.code)}</div>
   <div>Sex</div><div>${esc(t.sex)}</div><div>Age class</div><div>${esc(t.age_class)}</div>
   <div>First detection</div><div>${fmt(t.first_seen)}</div><div>Latest detection</div><div>${fmt(t.last_seen)}</div>
   <div>Verified detections</div><div>${t.detections}</div><div>Notes</div><div>${esc(t.notes || "—")}</div>
   ${t.merged_from.length ? `<div>Merged from</div><div>${t.merged_from.map(x => esc(x.code)).join(", ")}</div>` : ""}</div>
   ${can("edit_tiger") ? `<details style="margin-top:10px"><summary>Edit profile</summary><form id="ef" class="grid g2">
     <div><label>Tiger name</label><input name="name" value="${esc(t.name || "")}"></div>
     <div><label>Sex</label><select name="sex">${["unknown", "male", "female"].map(v => `<option ${v === t.sex ? "selected" : ""}>${v}</option>`).join("")}</select></div>
     <div><label>Age class</label><select name="age_class">${["unknown", "cub", "subadult", "adult"].map(v => `<option ${v === t.age_class ? "selected" : ""}>${v}</option>`).join("")}</select></div>
     <div><label>Notes</label><input name="notes" value="${esc(t.notes || "")}"></div><div><button class="primary">Save</button></div></form></details>` : ""}
   ${can("merge_tiger") && t.status !== "merged" ? `<details style="margin-top:10px"><summary>Merge into another tiger (admin)</summary>
     <p class="small muted">Use when two profiles turn out to be one animal, for example its left and right flanks were created separately and are now confirmed together.</p>
     <select id="mt">${(await api("/api/tigers")).filter(x => x.id !== t.id).map(x => `<option value="${x.id}">${tName(x.code, x.name)}${(x.name || "").trim() ? ` (${esc(x.code)})` : ""}</option>`).join("")}</select>
     <label>Reason (required)</label><input id="mr"><p><button class="bad" id="mgo">Merge ${tName(t.code, t.name)} into selected</button></p></details>` : ""}
  </div>
  <div class="card"><h3>Injuries and identifying marks</h3>
   ${t.marks.length ? `<ul>${t.marks.map(k => `<li><b>${esc(k.kind)}</b>: ${esc(k.description)} <span class="muted small">${fmtD(k.observed_on)}${k.image_id ? ` · photo <a href="#/review/${k.image_id}">#${k.image_id}</a>` : ""}</span></li>`).join("")}</ul>` : `<p class="muted">None recorded.</p>`}
   ${can("edit_tiger") ? `<form id="mf" class="grid g3"><div><label>Kind</label><select name="kind"><option>injury</option><option>scar</option><option>ear_notch</option><option>tail</option><option>other</option></select></div>
     <div><label>Seen on</label><input type="date" name="observed_on"></div><div><label>Photo #</label><input name="image_id" inputmode="numeric"></div>
     <div style="grid-column:1/-1"><label>Description</label><input name="description" required></div><div><button>Add mark</button></div></form>` : ""}
  </div></div>
  <div class="grid g2"><div class="card"><h3>Left flank</h3>${gallery(side("left"))}</div><div class="card"><h3>Right flank</h3>${gallery(side("right"))}</div></div>
  ${side("front").length ? `<div class="card"><h3>Front</h3>${gallery(side("front"))}</div>` : ""}
  ${pending.length ? `<div class="card"><h3>Awaiting verification</h3>${gallery(pending)}</div>` : ""}
  <div class="card"><h3>Range, beat and compartment history</h3><table><tr><th>Range</th><th>Beat</th><th>Compartment</th><th>Detections</th><th>First</th><th>Last</th><th>Cameras</th></tr>
   ${t.range_beat_history.map(r => `<tr><td>${esc(r.range)}</td><td>${esc(r.beat)}</td><td>${esc(r.compartment)}</td><td>${r.detections}</td><td>${fmt(r.first)}</td><td>${fmt(r.last)}</td><td>${r.cameras.map(esc).join(", ")}</td></tr>`).join("")}</table></div>
  <div class="card"><h3>Detection history</h3><table><tr><th>Photo</th><th>Date</th><th>Side</th><th>Camera / grid</th><th>Range / beat</th><th>Status</th></tr>
   ${t.images.map(i => `<tr><td><a href="#/review/${i.id}">#${i.id}</a></td><td>${fmt(i.captured_at)}</td><td>${esc(i.viewpoint)} ${i.is_night_ir ? "(IR)" : ""}</td><td>${esc(i.camera_id)} / ${esc(i.grid_id || "")}</td><td>${esc(i.range_name || "")} / ${esc(i.beat || "")}</td><td>${statusPill(i.status)}</td></tr>`).join("")}</table></div>
  <div class="card"><h3>Verification and approval history</h3><table><tr><th>Photo</th><th>Stage</th><th>Decision</th><th>Officer</th><th>When</th><th>Reason</th></tr>
   ${t.approval_history.map(r => `<tr><td><a href="#/review/${r.image_id}">#${r.image_id}</a></td><td>${["", "1st", "2nd", "resolution"][r.stage]}</td><td>${esc(r.decision)} ${r.agrees === false ? pill("disagreed", "poor") : r.agrees ? pill("agreed", "good") : ""}</td><td>${esc(r.reviewer)}</td><td>${fmt(r.at)}</td><td>${esc(r.reason || "")}</td></tr>`).join("")}</table>
   ${t.profile_history.length ? `<h3>Profile changes</h3><table>${t.profile_history.map(a => `<tr><td>${fmt(a.at)}</td><td>${esc(a.user)}</td><td>${esc(a.action)}</td><td class="mono">${esc(JSON.stringify(a.detail))}</td></tr>`).join("")}</table>` : ""}</div>`;
  const ef = $("#ef"); if (ef) ef.addEventListener("submit", guard(async e => { e.preventDefault(); await api(`/api/tigers/${t.id}`, { method: "PATCH", json: Object.fromEntries(new FormData(ef)) }); toast("Saved"); route(); }));
  const mf = $("#mf"); if (mf) mf.addEventListener("submit", guard(async e => {
    e.preventDefault(); const o = Object.fromEntries(new FormData(mf)); o.image_id = o.image_id ? +o.image_id : null; o.observed_on = o.observed_on || null;
    await api(`/api/tigers/${t.id}/marks`, { method: "POST", json: o }); toast("Mark added"); route();
  }));
  const mg = $("#mgo"); if (mg) mg.addEventListener("click", guard(async () => {
    await api(`/api/tigers/${t.id}/merge`, { method: "POST", json: { into_tiger_id: +$("#mt").value, reason: $("#mr").value } }); toast("Merged"); location.hash = `#/tiger/${$("#mt").value}`;
  }));
}

/* ------------------------------------------------------------------ photos browser */
async function images(m) {
  const p = new URLSearchParams(location.hash.split("?")[1] || "");
  m.innerHTML = `<h1>Photos</h1><form id="f" class="card grid g4">
   <div><label>Status</label><select name="status"><option value="">Any</option>${Object.entries(STATUS).map(([k, v]) => `<option value="${k}">${v}</option>`).join("")}</select></div>
   <div><label>Camera ID</label><input name="camera_id"></div><div><label>Range</label><input name="range_name"></div><div><label>Beat</label><input name="beat"></div>
   <div><label>Compartment</label><input name="compartment"></div>
   <div><label>Side</label><select name="viewpoint"><option value="">Any</option><option>left</option><option>right</option><option>front</option><option>unknown</option></select></div>
   <div><label>Day / night</label><select name="night_ir"><option value="">Any</option><option value="false">Day</option><option value="true">Night / IR</option></select></div>
   <div><label>From</label><input type="date" name="date_from"></div><div><label>To</label><input type="date" name="date_to"></div>
   <div><label>Search (file name, SHA-256)</label><input name="q"></div><div><label>&nbsp;</label><button class="primary">Filter</button></div></form><div id="res"></div>`;
  const f = $("#f");
  const load = async () => {
    const qs = new URLSearchParams([...new FormData(f)].filter(([, v]) => v));
    const r = await api(`/api/images?${qs}`);
    $("#res").innerHTML = `<p class="muted">${r.total} photo(s)</p><div class="thumbs">${r.items.map(i => `<a class="thumb" href="#/${i.status === "needs_crop" ? "crop" : "review"}/${i.id}"><img loading="lazy" src="${imgUrl(i.id, "thumb")}" alt="">
     <div><b>#${i.id}</b> ${i.tiger_code ? tName(i.tiger_code, i.tiger_name) : ""} ${statusPill(i.status)}<br>${fmt(i.captured_at)} · ${esc(i.camera_id)} ${i.is_night_ir ? pill("IR", "ir") : ""}</div></a>`).join("")}</div>`;
  };
  f.addEventListener("submit", guard(async e => { e.preventDefault(); await load(); }));
  for (const [k, v] of p) if (f.elements[k]) f.elements[k].value = v;
  await load();
}

/* ------------------------------------------------------------------ admin */
async function auditView(m) {
  const [rows, v] = await Promise.all([api("/api/audit?limit=500"), api("/api/audit/verify")]);
  m.innerHTML = `<h1>Audit log</h1>
  <div class="notice ${v.ok ? "ok" : "bad"}">${v.ok ? `Hash chain intact: ${v.rows_checked} entries checked, none altered or removed.` : `TAMPERING DETECTED at entry ${v.broken_at_id}. Report immediately.`}</div>
  <p><button id="vo">Re-check all original files against their SHA-256</button> <span id="vor"></span></p>
  <div class="card"><table><tr><th>#</th><th>When</th><th>User</th><th>Action</th><th>Record</th><th>Detail</th><th>IP</th></tr>
  ${rows.map(a => `<tr><td>${a.id}</td><td>${fmt(a.at)}</td><td>${esc(a.user)}</td><td>${esc(a.action)}</td><td>${a.entity === "image" && a.entity_id ? `<a href="#/review/${a.entity_id}">photo #${a.entity_id}</a>` : a.entity === "tiger" ? `<a href="#/tiger/${a.entity_id}">tiger ${a.entity_id}</a>` : esc(a.entity + " " + (a.entity_id || ""))}</td><td class="mono">${esc(JSON.stringify(a.detail || ""))}</td><td class="small">${esc(a.ip || "")}</td></tr>`).join("")}</table></div>`;
  $("#vo").addEventListener("click", guard(async () => { $("#vor").textContent = "Checking…"; const r = await api("/api/admin/verify-originals", { method: "POST" }); $("#vor").textContent = r.failed.length ? `${r.failed.length} of ${r.checked} files MISSING OR CHANGED` : `All ${r.checked} originals intact.`; }));
}

async function usersView(m) {
  const list = await api("/api/users");
  m.innerHTML = `<h1>Users</h1><div class="card"><table><tr><th>Username</th><th>Name</th><th>Designation</th><th>Role</th><th>Active</th><th>2-step</th><th></th></tr>
   ${list.map(u => `<tr><td>${esc(u.username)}</td><td>${esc(u.full_name)}</td><td>${esc(u.designation || "")}</td>
   <td><select data-role="${u.id}">${["admin", "operator", "biologist", "viewer"].map(r => `<option ${r === u.role ? "selected" : ""}>${r}</option>`).join("")}</select></td>
   <td><input type="checkbox" data-act="${u.id}" ${u.is_active ? "checked" : ""} style="width:auto"></td>
   <td>${u.two_factor ? `${pill("on", "good")} <button data-tf="${u.id}" class="small">Reset</button>` : pill("off")}${u.locked ? " " + pill("locked", "poor") : ""}</td>
   <td><button data-pw="${u.id}">Reset password</button></td></tr>`).join("")}</table></div>
   <p class="small muted">2-step <b>Reset</b>: use when someone loses or changes their phone. They sign in with their password and set it up again.
   A user who is <b>locked</b> (too many wrong tries) is unlocked after 15 minutes, or at once when you reset their password.</p>
   <form id="nu" class="card grid g3"><h3 style="grid-column:1/-1">Add user</h3>
   <div><label>Username</label><input name="username" required></div><div><label>Full name</label><input name="full_name" required></div>
   <div><label>Designation</label><input name="designation"></div>
   <div><label>Role</label><select name="role"><option>operator</option><option>biologist</option><option>viewer</option><option>admin</option></select></div>
   <div><label>Initial password (min 10)</label><input name="password" type="password" required minlength="10"></div><div><label>&nbsp;</label><button class="primary">Create</button></div></form>
   <div class="card small muted">Roles: <b>admin</b> does the second check of identities, manages users, resolves disputes, merges and archives; <b>biologist</b> verifies identities and sees GPS;
   <b>operator</b> uploads and crops; <b>viewer</b> read-only, no GPS, no originals.</div>`;
  $$("[data-role]").forEach(s => s.addEventListener("change", guard(async () => { await api(`/api/users/${s.dataset.role}`, { method: "PATCH", json: { role: s.value } }); toast("Role changed"); })));
  $$("[data-act]").forEach(c => c.addEventListener("change", guard(async () => { await api(`/api/users/${c.dataset.act}`, { method: "PATCH", json: { is_active: c.checked } }); toast(c.checked ? "Enabled" : "Disabled"); })));
  $$("[data-pw]").forEach(b => b.addEventListener("click", guard(async () => {
    const row = b.closest("tr"); if ($("input[type=password]", row)) return;
    b.insertAdjacentHTML("afterend", ` <input type="password" placeholder="new password" style="width:160px"> <button>Set</button>`);
    const inp = b.nextElementSibling, set = inp.nextElementSibling;
    set.addEventListener("click", guard(async () => { await api(`/api/users/${b.dataset.pw}`, { method: "PATCH", json: { password: inp.value } }); toast("Password reset"); route(); }));
  })));
  $$("[data-tf]").forEach(b => b.addEventListener("click", guard(async () => {
    if (!b.dataset.armed) { b.dataset.armed = 1; b.textContent = "Press again to reset"; b.classList.add("bad"); return; }
    await api(`/api/users/${b.dataset.tf}/reset-2fa`, { method: "POST" }); toast("2-step sign-in reset"); route();
  })));
  $("#nu").addEventListener("submit", guard(async e => { e.preventDefault(); await api("/api/users", { method: "POST", json: Object.fromEntries(new FormData(e.target)) }); toast("User created"); route(); }));
}

/* ------------------------------------------------------------------ settings */
async function settingsView(m) {
  const [c, sec] = await Promise.all([api("/api/settings/auto-accept"), can("manage_users") ? api("/api/settings/security") : null]);
  m.innerHTML = `<h1>Settings</h1>${sec ? securityCard(sec) : ""}
  <div class="card"><h2>Auto-accept very strong matches ${pill(c.enabled ? "ON" : "OFF", c.enabled ? "auto" : "")}</h2>
  <div class="notice bad"><b>Leave this OFF until it has been tested on ATR's own photos.</b> Switch it on only after
  <span class="mono">scripts/evaluate.py</span> has been run on original camera-trap photos verified by biologists (not WhatsApp copies),
  and every match at or above the threshold below was correct. On the first real test (10 Dec 2026) the matcher picked the right tiger only 40% of the time.</div>
  <p>When it is on, a new photo is confirmed automatically only if <b>all</b> of these are true:</p>
  <ul class="small">
   <li>the suggested tiger is already verified by two people (not provisional), and the photo shows the <b>same body side</b> (left or right) as that tiger's person-verified photos;</li>
   <li>the stripe match has at least the number of matching points below (the normal "strong" label starts at ${c.strong_inliers}), and is far ahead of every other tiger;</li>
   <li>photo quality is good${c.allow_fair_quality ? " or fair" : ""}, it is not a near-duplicate, and nobody has reviewed it yet.</li></ul>
  <p class="small">It <b>never</b> creates a new tiger, never links a new body side, and never decides uncertain or rejected photos. Each automatic match is marked "auto-accepted", logged in the audit log, and listed under <a href="#/queue/spotcheck">Spot-check</a> for a biologist to confirm or undo.</p>
  <form id="aa" class="grid g3">
   <div><label>Minimum matching points (lowest allowed ${c.floor_inliers})</label><input name="min_inliers" type="number" min="${c.floor_inliers}" value="${c.min_inliers}"></div>
   <div><label>Times ahead of the next tiger (lowest allowed ${c.floor_ratio})</label><input name="min_ratio" type="number" step="0.5" min="${c.floor_ratio}" value="${c.min_ratio}"></div>
   <div><label>&nbsp;</label><label><input type="checkbox" name="allow_night_ir" style="width:auto" ${c.allow_night_ir ? "checked" : ""}> Include night / infrared photos</label>
   <label><input type="checkbox" name="allow_fair_quality" style="width:auto" ${c.allow_fair_quality ? "checked" : ""}> Include fair-quality photos</label></div>
   <div style="grid-column:1/-1"><label>Reason for this change ${c.enabled ? "" : "(required to switch on: e.g. which evaluation showed it is safe)"}</label><textarea name="reason"></textarea></div>
   <div style="grid-column:1/-1" class="row"><button class="primary" name="save">Save settings</button>
   ${c.enabled ? `<button class="bad" type="button" id="aaoff">Switch auto-accept OFF</button>` : `<button class="warn" type="button" id="aaon">Switch auto-accept ON</button>`}</div>
  </form>
  <p class="small muted">So far: ${c.counts.auto_accepted} auto-accepted, ${c.counts.undone} undone by a biologist, ${c.counts.waiting_spot_check} waiting for a spot-check. Switching off does not undo earlier automatic matches; they stay listed for spot-check.</p></div>`;
  m.insertAdjacentHTML("beforeend", await boundariesCard());
  wireBoundaries();
  if (sec) $("#secsave").addEventListener("click", guard(async () => {
    const v = $("input[name=req2fa]:checked").value;
    await api("/api/settings/security", { method: "PUT", json: { require_2fa: v } }); toast("Saved"); route();
  }));
  const f = $("#aa");
  const body = extra => ({ min_inliers: +f.elements.min_inliers.value, min_ratio: +f.elements.min_ratio.value,
    allow_night_ir: f.elements.allow_night_ir.checked, allow_fair_quality: f.elements.allow_fair_quality.checked, reason: f.elements.reason.value, ...extra });
  f.addEventListener("submit", guard(async e => { e.preventDefault(); await api("/api/settings/auto-accept", { method: "PUT", json: body() }); toast("Saved"); route(); }));
  const on = $("#aaon"), off = $("#aaoff");
  if (on) on.addEventListener("click", guard(async () => { await api("/api/settings/auto-accept", { method: "PUT", json: body({ enabled: true }) }); toast("Auto-accept is ON"); route(); }));
  if (off) off.addEventListener("click", guard(async () => { await api("/api/settings/auto-accept", { method: "PUT", json: body({ enabled: false }) }); toast("Auto-accept is OFF"); route(); }));
}

function securityCard(s) {
  const opt = (v, t) => `<label class="radio"><input type="radio" name="req2fa" value="${v}" ${s.require_2fa === v ? "checked" : ""}> ${t}</label>`;
  return `<div class="card"><h2>2-step sign-in (authenticator app)</h2>
  <p class="small">With 2-step sign-in, a person needs their password <b>and</b> a 6-digit code from a free app on their phone. Strongly advised before the
  system is opened to the internet. Each person sets it up under <a href="#/account">My account</a>.</p>
  <p class="small">Now: <b>${s.counts.with_2fa}</b> of ${s.counts.active_users} active users have it on (admins: ${s.counts.admins_with_2fa} of ${s.counts.admins}).</p>
  ${opt("none", "Optional: each person decides")}${opt("admins", "Compulsory for admins")}${opt("staff", "Compulsory for admins, biologists and operators (viewers do not need it)")}${opt("all", "Compulsory for everyone")}
  <p class="small muted">When compulsory, a person without it can only set it up after signing in, nothing else. Switch it on for your own account first.</p>
  <p><button class="primary" id="secsave">Save</button></p></div>`;
}

async function boundariesCard() {
  const { layers } = await api("/api/areas");
  return `<div class="card" id="bnd"><h2>Forest boundaries (KML / KMZ)</h2>
  <p class="small">Upload the Range, Beat, Compartment or camera-trap Grid map exported from QGIS or Google Earth. Every photo with GPS
  then gets its Range, Beat, Compartment and Grid ID filled in automatically, including photos already in the system.
  One compartment map that has Range and Beat columns is enough.</p>
  <p class="small">With a Grid map loaded, a photo uploaded with a blank Camera ID gets the grid number plus a letter: the first camera site
  in grid 300 is 300A, the next one 300B, and so on. A is the default: a new letter starts only when the latitude or longitude differs by more than ±0.0100 from the grid's earlier cameras.</p>
  ${layers.length ? `<table><tr><th>Map</th><th>Shapes</th><th>Ranges</th><th>Beats</th><th>With compartment</th><th>Grids</th><th>Loaded</th><th></th></tr>
   ${layers.map(l => `<tr><td>${esc(l.layer)}</td><td>${l.polygons}</td><td>${l.ranges}</td><td>${l.beats}</td><td>${l.compartments}</td><td>${l.grids || 0}</td><td>${fmt(l.uploaded_at)}</td>
   <td><button data-rmlayer="${esc(l.layer)}">Remove</button></td></tr>`).join("")}</table>` : `<p class="muted">No boundary maps loaded yet.</p>`}
  <p><label>Choose a .kml or .kmz file</label><input type="file" id="kml" accept=".kml,.kmz" style="width:auto"> <button id="kmlprev">Check file</button></p>
  <div id="kmlres"></div></div>`;
}
function wireBoundaries() {
  const sel = (id, label, fields, pick) => `<div><label>${label} is in column</label><select id="${id}"><option value="">(not in this file)</option>
    ${Object.entries(fields).map(([k, v]) => `<option value="${esc(k)}" ${k === pick ? "selected" : ""}>${esc(k)} - e.g. ${esc(v.examples.slice(0, 3).join(", "))} (${v.distinct} different)</option>`).join("")}</select></div>`;
  $("#kmlprev").addEventListener("click", guard(async () => {
    const file = $("#kml").files[0]; if (!file) throw new Error("Choose a KML or KMZ file first");
    const fd = new FormData(); fd.append("file", file, file.name);
    $("#kmlres").innerHTML = `<p class="muted">Reading ${esc(file.name)}…</p>`;
    const p = await api("/api/areas/preview", { method: "POST", body: fd });
    $("#kmlres").innerHTML = `<div class="notice ok">Found <b>${p.polygons}</b> boundary shapes${p.skipped ? ` (${p.skipped} points/lines ignored)` : ""}. Check that the columns below are right, then press Import.</div>
     <div class="grid g4">${sel("mr", "Range", p.fields, p.suggested.range_name)}${sel("mb", "Beat", p.fields, p.suggested.beat)}${sel("mc", "Compartment", p.fields, p.suggested.compartment)}${sel("mg", "Grid ID", p.fields, p.suggested.grid_id)}</div>
     <label>Name of this map</label><input id="mlayer" value="${esc(p.layer)}">
     <p class="small muted">Importing a map with the same name again replaces the old version (the old one is kept on record).</p>
     <p><button class="primary" id="kmlimp">Import</button></p>`;
    $("#kmlimp").addEventListener("click", guard(async () => {
      const f2 = new FormData(); f2.append("file", file, file.name);
      f2.append("layer", $("#mlayer").value); f2.append("range_field", $("#mr").value); f2.append("beat_field", $("#mb").value); f2.append("compartment_field", $("#mc").value); f2.append("grid_field", $("#mg").value);
      $("#kmlimp").disabled = true; $("#kmlimp").textContent = "Importing…";
      try {
        const r = await api("/api/areas/import", { method: "POST", body: f2 });
        toast(`Imported ${r.polygons} shapes. ${r.photos_updated} photo(s) updated.`); route();
      } finally { const b = $("#kmlimp"); if (b) { b.disabled = false; b.textContent = "Import"; } }
    }));
  }));
  $$("[data-rmlayer]").forEach(b => b.addEventListener("click", guard(async () => {
    if (!b.dataset.armed) { b.dataset.armed = 1; b.textContent = "Click again to remove"; b.classList.add("bad"); return; }
    const reason = "Removed from Settings";
    await api("/api/areas/archive", { method: "POST", json: { layer: b.dataset.rmlayer, reason } }); toast("Map removed (kept on record). Photo names stay as they are."); route();
  })));
}

// A photo whose file cannot be loaded shows a clear grey box instead of a broken-image icon.
document.addEventListener("error", e => {
  const el = e.target;
  if (el && el.tagName === "IMG" && !el.dataset.missing) {
    el.dataset.missing = "1";
    el.alt = "Photo file missing on server";
    el.src = "data:image/svg+xml;utf8," + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="320" height="200"><rect width="100%" height="100%" fill="#e9e5dc"/><text x="50%" y="50%" font-family="sans-serif" font-size="16" fill="#6b6a65" text-anchor="middle">Photo file missing</text></svg>');
  }
}, true);

boot();
