// AI Video Flow - dashboard logic

(() => {
  // ------------------------------------------------------------------
  // Session token: the launcher puts it in the URL fragment (#t=...)
  // ------------------------------------------------------------------
  const TOKEN_KEY = "avf.session";
  const START_TAB = (location.hash.match(/tab=(\w+)/) || [])[1];
  const START_MODE = (location.hash.match(/mode=(\w+)/) || [])[1];
  function readToken() {
    const m = location.hash.match(/t=([\w-]+)/);
    if (m) {
      try { sessionStorage.setItem(TOKEN_KEY, m[1]); } catch (e) { /* ignore */ }
      history.replaceState(null, "", location.pathname);
      return m[1];
    }
    try { return sessionStorage.getItem(TOKEN_KEY) || ""; } catch (e) { return ""; }
  }
  const TOKEN = readToken();

  async function api(path, body) {
    const opts = { headers: { "X-AVF-Token": TOKEN } };
    if (body !== undefined) {
      opts.method = "POST";
      opts.headers["Content-Type"] = "application/json";
      opts.body = JSON.stringify(body);
    }
    const res = await fetch(path, opts);
    if (res.status === 403) throw new Error("This window is not authorised. Close it and open AI Video Flow again.");
    return res.json();
  }

  const $ = (id) => document.getElementById(id);
  const store = {
    get(k) { try { return localStorage.getItem(k) || ""; } catch (e) { return ""; } },
    set(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* ignore */ } },
  };
  const fmtDate = (ts) => ts ? new Date(ts * 1000).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "—";

  // Hinglish hints in India, English everywhere else. Nothing to choose.
  const INDIA = (() => {
    try { if (/Kolkata|Calcutta/.test(Intl.DateTimeFormat().resolvedOptions().timeZone)) return true; } catch (e) { /* old webview */ }
    return /^(hi|mr|gu|pa|bn|ta|te|kn|ml)\b|-IN$/i.test(navigator.language || "");
  })();
  const say = (hinglish, english) => (INDIA ? hinglish : english);
  if (!INDIA) document.querySelectorAll("[data-en]").forEach((el) => {
    if (el.matches("textarea, input")) el.placeholder = el.dataset.en; else el.textContent = el.dataset.en;
  });

  // ------------------------------------------------------------------
  // Navigation
  // ------------------------------------------------------------------
  const PAGES = { studio: "Edit", assistant: "AI Chat", plan: "Plan", profile: "My Profile", settings: "Settings", tools: "All tools" };
  const OLD_TABS = { home: "studio", pricing: "plan" };

  function go(tab) {
    tab = OLD_TABS[tab] || tab;
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === (tab === "tools" ? "settings" : tab)));
    document.querySelectorAll(".pane").forEach((p) => p.classList.toggle("active", p.id === `pane-${tab}`));
    $("page-title").textContent = PAGES[tab];
    if (tab === "settings") { loadDiagnostics(); loadAi(true); }
    if (tab === "tools") loadTools();
    if (tab === "plan") loadPlans();
    if (tab === "profile") { fetchLicense(); loadWork(); }
    document.querySelector(".content").scrollTop = 0;
  }
  document.querySelectorAll(".nav-item").forEach((b) => b.addEventListener("click", () => go(b.dataset.tab)));
  document.addEventListener("click", (e) => {
    const g = e.target.closest("[data-goto]");
    if (g) go(g.dataset.goto);
    const u = e.target.closest("[data-url]");
    if (u) openUrl(u.dataset.url);
  });

  async function openUrl(url) {
    try { if ((await api("/api/open-url", { url })).success) return; } catch (e) { /* fall through */ }
    window.open(url, "_blank");
  }

  // ------------------------------------------------------------------
  // Logging helpers
  // ------------------------------------------------------------------
  function log(box, msg, level = "normal", time = null) {
    const line = document.createElement("div");
    line.className = `line ${level}`;
    const t = document.createElement("span");
    t.className = "t";
    t.textContent = time || new Date().toLocaleTimeString("en-IN", { hour12: false });
    line.append(t, document.createTextNode(msg));
    box.appendChild(line);
    box.scrollTop = box.scrollHeight;
  }

  function pollJob(jobId, onLog, onProgress) {
    let shown = 0;
    return new Promise((resolve) => {
      const tick = async () => {
        try {
          const job = await api(`/api/job/${jobId}`);
          (job.logs || []).slice(shown).forEach((l) => onLog(l));
          shown = (job.logs || []).length;
          const lastMsg = (job.logs && job.logs.length) ? job.logs[job.logs.length - 1].msg : "";
          if (onProgress) onProgress(job.progress || 0, lastMsg);
          if (job.status !== "running") return resolve(job);
        } catch (e) { /* retry */ }
        setTimeout(tick, 700);
      };
      tick();
    });
  }

  function updateLiveProgress(percent, msg) {
    const prog = $("progress");
    if (!prog) return;
    const bar = prog.querySelector(".bar");
    const percentEl = $("prog-percent");
    const statusEl = $("prog-status");
    const p = Math.max(0, Math.min(100, Math.round(percent)));
    if (bar) bar.style.width = `${p}%`;
    if (percentEl) percentEl.textContent = `${p}%`;
    if (statusEl && msg) {
      statusEl.textContent = msg;
    }
    const steps = [
      { id: "pstep-scan", min: 1, max: 25 },
      { id: "pstep-audio", min: 26, max: 55 },
      { id: "pstep-ai", min: 56, max: 80 },
      { id: "pstep-nle", min: 81, max: 100 },
    ];
    steps.forEach((s) => {
      const el = $(s.id);
      if (!el) return;
      if (p >= s.max || p === 100) {
        el.className = "done";
      } else if (p >= s.min) {
        el.className = "active";
      } else {
        el.className = "";
      }
    });
  }

  function resetLiveProgress() {
    const prog = $("progress");
    if (!prog) return;
    const bar = prog.querySelector(".bar");
    const percentEl = $("prog-percent");
    const statusEl = $("prog-status");
    if (bar) bar.style.width = "0%";
    if (percentEl) percentEl.textContent = "0%";
    if (statusEl) statusEl.textContent = "Starting…";
    ["pstep-scan", "pstep-audio", "pstep-ai", "pstep-nle"].forEach((id) => {
      const el = $(id);
      if (el) el.className = "";
    });
  }

  // ------------------------------------------------------------------
  // Status (top bar, home cards, settings)
  // ------------------------------------------------------------------
  function setStatus(id, state, title) {
    const el = $(id);
    el.className = `status ${state}`;
    el.title = title;
    el.hidden = !state;   // only the editing programs of this computer are shown
  }

  function renderStatus(data) {
    if (window.avfAutoNle) window.avfAutoNle(data);
    if (data.resolve) {
      const r = data.resolve;
      // needs_menu_click = the App Store version, which lets no other app in. The others take timelines while they are open.
      const text = r.resolve_running ? `Connected${r.version ? " · " + r.version : ""}` : r.needs_menu_click ? "App Store version, cannot connect"
        : r.app_running ? "Open, ready" : r.installed ? "Installed" : "Not installed";
      setStatus("st-resolve", r.resolve_running || (r.app_running && !r.needs_menu_click) ? "ok" : r.installed || r.app_running ? "warn" : "", `DaVinci Resolve: ${text}`);
      $("btn-get-resolve").hidden = !r.needs_menu_click;
      $("set-resolve").textContent = text;
      $("set-resolve-help").textContent = r.resolve_running || !(r.installed || r.app_running) ? "" : (r.help || "");
    }
    if (data.premiere) {
      const p = data.premiere;
      const text = p.installed ? `${p.app_name || p.version || "Installed"}${p.running ? " · open" : ""}` : "Not installed";
      setStatus("st-premiere", p.running ? "ok" : (p.installed ? "warn" : ""), `Premiere Pro: ${text}`);
      $("set-premiere").textContent = text;
    }
    if (data.edius) {
      const ed = data.edius;
      const dongle = ed.dongle_vendor || (ed.dongle_detected ? "dongle" : "");
      const project = ed.active_project_name || "";
      const text = (ed.running ? "Open" : ed.installed ? "Installed" : (ed.system_os && ed.system_os !== "Windows" ? "Files ready for a Windows PC" : "Not installed"))
        + (ed.installed || ed.running ? [ed.app_name || ed.version, dongle, project].filter(Boolean).map((x) => " · " + x).join("") : "");
      const tip = ed.running && ed.uipi_blocked ? say("EDIUS Admin mode me hai. Send karte waqt Windows ke popup par Yes dabayein.", "EDIUS runs as administrator. Press Yes in the Windows window when sending.") : `EDIUS: ${text}`;
      setStatus("st-edius", ed.running ? "ok" : (ed.installed ? "warn" : ""), tip);
      $("set-edius").textContent = text;
    }
    if (data.fcp) {
      const f = data.fcp;
      const text = f.installed ? `${f.app_name || "Installed"}${f.version ? " " + f.version : ""}${f.running ? " · open" : ""}` : "Not installed";
      setStatus("st-fcp", f.running ? "ok" : (f.installed ? "warn" : ""), `Final Cut Pro: ${text}`);
      $("dest-fcp").hidden = $("row-fcp").hidden = !f.supported;   // Final Cut Pro exists only on a Mac
      $("set-fcp").textContent = text;
    }
    if (data.claude) {
      const c = data.claude.claude_desktop || {};
      $("set-claude").textContent = c.configured ? "Connected" : "Not connected";
    }
  }

  async function fetchStatus() {
    try { renderStatus(await api("/api/status")); } catch (e) { /* backend restarting */ }
  }

  async function connectAll() {
    const btns = [$("btn-connect-2")];
    btns.forEach((b) => b.disabled = true);
    try {
      const r = await api("/api/connect", {});
      await fetchStatus();
      const lines = [r.success ? "Claude Desktop is connected to AI Video Flow." : "Could not update the Claude Desktop settings."];
      (r.guidance || []).forEach((g) => lines.push("• " + g));
      alert(lines.join("\n"));
    } catch (e) {
      alert(e.message);
    } finally {
      btns.forEach((b) => b.disabled = false);
    }
  }
  $("btn-connect-2").addEventListener("click", connectAll);
  $("btn-test-resolve").addEventListener("click", async () => {
    const r = await api("/api/test-resolve", {});
    renderStatus({ resolve: r });
    alert(r.resolve_running ? `DaVinci Resolve is connected. Project: ${r.current_project || "none"}` :
      (r.help || "Open DaVinci Resolve first, then test again."));
  });

  // ------------------------------------------------------------------
  // License
  // ------------------------------------------------------------------
  let license = { is_premium: false };

  const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
  function flash(btn, text) {
    const was = btn.dataset.was || (btn.dataset.was = btn.textContent);
    btn.textContent = text;
    setTimeout(() => { btn.textContent = was; }, 1600);
  }
  async function copyText(text, btn) {
    let ok = false;
    try { await navigator.clipboard.writeText(text); ok = true; } catch (e) {   // some windows refuse this; the older way still works there
      const t = document.createElement("textarea");
      t.value = text;
      t.style.cssText = "position:fixed;opacity:0";
      document.body.append(t);
      t.select();
      try { ok = document.execCommand("copy"); } catch (e2) { /* told on the button */ }
      t.remove();
    }
    flash(btn, ok ? "Copied" : "Not copied");
  }
  const maskKey = (k) => k.split("-").map((x, i, a) => (i === 0 || i === a.length - 1 ? x : "•".repeat(x.length))).join("-");
  let keyShown = false, keyEdit = false;
  let me = { name: "", studio: "", email: "", phone: "", city: "", photo: "" };
  const face = (el, photo, name) => {
    el.textContent = photo ? "" : (name.trim()[0] || "A").toUpperCase();
    el.style.backgroundImage = photo ? `url("${photo}")` : "";
  };

  function renderLicense(l) {
    license = l;
    const inr = (n) => "₹" + Number(n).toLocaleString("en-IN");
    const limit = l.free_limit ?? 1;
    const limitText = limit ? `${plural(limit, "project")} per day` : "paused";
    const days = l.expires_at ? Math.max(0, Math.ceil((l.expires_at * 1000 - Date.now()) / 86400000)) : null;
    const ended = !l.is_premium && !!l.license_key;
    const over = ended && (days === 0 || /expired/i.test(l.error || ""));
    const name = me.name || me.studio ? me.name || me.studio : (l.is_premium || ended) && l.client_name ? l.client_name : l.is_premium ? l.plan_name : "Free plan";
    const leftText = days === null ? "No end date" : days === 0 ? "Ends today" : `${plural(days, "day")} left`;
    $("chip-name").textContent = name;
    face($("chip-avatar"), me.photo, name);
    face($("me-avatar"), me.photo, name);
    $("chip-credits").textContent = l.is_premium ? leftText : over ? "Plan ended" : ended ? "Check your license" : (l.free_left_today === 0 ? "Used for today" : limitText);
    $("pf-plan").textContent = l.is_premium ? l.plan_name : "Free plan";
    $("pf-line").textContent = l.is_premium ? (days === null ? "Your plan is active." : `${leftText}, valid until ${fmtDate(l.expires_at)}.`)
      : `Every feature works, ${limitText}.`;

    // My Profile
    $("me-name").textContent = name;
    $("me-mail").textContent = [me.name ? me.studio : "", me.city, me.email || l.client_email].filter(Boolean).join(" · ")
      || (l.is_premium || ended ? "" : "Every feature is open to try.");
    $("row-lic-mail").hidden = !l.client_email;
    $("lic-mail").textContent = l.client_email || "";
    const soon = l.is_premium && days !== null && days <= 7;
    const tag = $("me-tag");
    tag.textContent = l.is_premium ? (soon ? "Ending soon" : "Active") : over ? "Ended" : ended ? "Not confirmed" : "Free";
    tag.className = `tag ${l.is_premium ? (soon ? "warn" : "ok") : ended ? "bad" : ""}`;
    const today = l.free_left_today;
    $("me-days").textContent = l.is_premium ? (days === null ? "∞" : String(days)) : ended && !over ? "—" : over ? "0" : today == null ? String(limit) : String(today);
    $("me-days-label").textContent = l.is_premium ? (days === null ? "no end date" : `day${days === 1 ? "" : "s"} left`) : over ? "days left"
      : ended ? "days not known" : today == null ? "free projects a day" : `of ${limit} free projects left today`;
    const part = l.is_premium && days !== null && l.plan_days ? Math.min(1, days / l.plan_days) : 0;
    $("me-track").hidden = !part;
    $("me-bar").style.width = `${part * 100}%`;
    $("me-bar").classList.toggle("warn", soon);
    $("me-until").textContent = l.is_premium ? (days === null ? "Unlimited projects" : `Unlimited projects until ${fmtDate(l.expires_at)}`)
      : over ? `${l.expires_at ? `Ended on ${fmtDate(l.expires_at)}. ` : ""}Renew to go on without a daily limit.` : ended ? l.error || "Press Check again when you are online." : "A plan removes the daily limit.";
    $("btn-me-plan").hidden = l.is_premium && days === null;
    $("btn-me-plan").textContent = l.is_premium || ended ? "Renew plan" : "Get a plan";
    $("me-plan").textContent = l.is_premium ? l.plan_name : ended ? "Not active" : "Free plan";
    $("me-version").textContent = $("app-version").textContent;
    const has = !!l.license_key;
    if (!has) keyEdit = false;
    $("key-row").hidden = $("key-tools").hidden = !has;
    $("key-form").hidden = has && !keyEdit;
    $("row-phone").hidden = !l.is_premium;
    $("btn-refresh-lic").hidden = !has;
    if (has) $("key-text").textContent = keyShown ? l.license_key : maskKey(l.license_key);
    $("btn-key-show").textContent = keyShown ? "Hide" : "Show";

    // The last week, and once after the end
    const bar = soon ? (days === 0 ? "Your plan ends today." : `Your plan ends in ${plural(days, "day")}.`) : over ? "Your plan has ended." : "";
    $("plan-bar").hidden = !bar || store.get("avf.planBar") === `${l.expires_at}:${days}`;
    $("plan-bar-text").textContent = bar;
    // Smart AI packs are no longer sold; customers who still have one see what is left and keep AI music and voiceover
    $("row-credits").hidden = !l.ai_enabled;
    $("lic-credits").textContent = l.unlimited ? "Unlimited" : String(l.credits_remaining);
    $("lic-expiry").textContent = l.is_premium || ended ? (l.expires_at ? fmtDate(l.expires_at) : l.is_premium ? "No end date" : "—") : "—";
    $("lic-machine").textContent = l.machine_id || "…";
    const err = $("lic-error");
    err.hidden = !l.error;
    err.textContent = l.error || "";
    if (!l.has_credits) { $("chk-ai-music").checked = false; $("chk-ai-voice").checked = false; }
    syncAi();
    const from = l.price_from || { local: 399 };

    const quota = $("quota");
    if (l.is_premium) {
      quota.hidden = true;
    } else {
      quota.hidden = false;
      quota.innerHTML = "";
      const left = l.free_left_today;
      const txt = document.createElement("span");
      txt.textContent = l.free_offline ? "The free plan needs an internet connection to start a project."
        : left == null || left > 0 ? (left == null ? `Free plan: ${limitText}.` : `Free plan: ${left} of ${limit} left today.`)
        : (limit ? "Today's free projects are used. They reset at midnight." : "The free plan is paused.");
      const go = document.createElement("button");
      go.className = "link";
      go.dataset.goto = "plan";
      go.textContent = `Unlimited from ${inr(from.local)}/month`;
      quota.append(txt, " ", go);
    }
  }

  async function fetchLicense() {
    try { renderLicense(await api("/api/license/status")); } catch (e) { /* ignore */ }
  }

  $("btn-activate").addEventListener("click", async () => {
    const key = $("lic-key").value.trim();
    if (!key) return alert("Paste your license key first.");
    $("btn-activate").disabled = true;
    try {
      const r = await api("/api/license/activate", { license_key: key });
      if (r.success) {
        keyEdit = false;
        $("lic-key").value = "";
        await fetchLicense();
        alert(`License activated on this computer: ${r.status.plan_name}.`);
      } else {
        alert(r.error || "Activation failed.");
      }
    } finally {
      $("btn-activate").disabled = false;
    }
  });
  $("btn-refresh-lic").addEventListener("click", async () => {
    const btn = $("btn-refresh-lic");
    btn.disabled = true;
    try {
      const r = await api("/api/license/refresh", {});
      await fetchLicense();
      if (r.success) flash(btn, "Up to date"); else if (r.error) alert(r.error);
    } catch (e) { alert("The app did not answer. Please try again."); } finally { btn.disabled = false; }
  });
  $("btn-remove-lic").addEventListener("click", async () => {
    if (!confirm("Remove the license from this computer?")) return;
    const r = await api("/api/license/deactivate", {});
    $("lic-key").value = "";
    await fetchLicense();
    alert(r.message);
  });
  $("btn-copy-machine").addEventListener("click", () => {
    copyText($("lic-machine").textContent, $("btn-copy-machine"));
  });
  $("btn-key-show").addEventListener("click", () => { keyShown = !keyShown; renderLicense(license); });
  $("btn-key-copy").addEventListener("click", () => {
    copyText(license.license_key, $("btn-key-copy"));
  });
  $("btn-key-change").addEventListener("click", () => { keyEdit = !keyEdit; renderLicense(license); if (keyEdit) $("lic-key").focus(); });
  $("lic-key").addEventListener("keydown", (e) => { if (e.key === "Enter") $("btn-activate").click(); });
  $("plan-bar-close").addEventListener("click", () => {
    const d = Math.max(0, Math.ceil((license.expires_at * 1000 - Date.now()) / 86400000));
    store.set("avf.planBar", `${license.expires_at}:${d}`);
    $("plan-bar").hidden = true;
  });
  $("btn-me-output").addEventListener("click", () => api("/api/open-folder", {}));

  // Edit profile: name, studio, email, mobile, city, photo. Saved on this computer.
  const meForm = $("me-form");
  let mePhoto = "";
  function editMe(open) {
    meForm.hidden = !open;
    $("btn-me-edit").setAttribute("aria-expanded", open);
    $("me-form-error").hidden = true;
    if (!open) { renderLicense(license); return; }
    const l = license || {};
    const first = { name: l.client_name, email: l.client_email };   // what the license knows is filled in already
    meForm.querySelectorAll("input[name]").forEach((i) => { i.value = me[i.name] || first[i.name] || ""; i.removeAttribute("aria-invalid"); });
    mePhoto = me.photo;
    $("btn-me-photo-x").hidden = !mePhoto;
    $("me-form-note").textContent = l.client_email ? "Kept on this computer only. The license and the phone app stay with the email it was bought with."
      : "Kept on this computer only.";
    meForm.elements.name.focus();
  }
  $("btn-me-edit").addEventListener("click", () => editMe(meForm.hidden));
  $("btn-me-cancel").addEventListener("click", () => editMe(false));
  const meError = (text, field) => {
    $("me-form-error").textContent = text;
    $("me-form-error").hidden = !text;
    meForm.querySelectorAll("input[name]").forEach((i) => (i.name === field ? i.setAttribute("aria-invalid", "true") : i.removeAttribute("aria-invalid")));
    if (field && meForm.elements[field]) meForm.elements[field].focus();
  };
  $("btn-me-photo").addEventListener("click", () => $("in-me-photo").click());
  $("btn-me-photo-x").addEventListener("click", () => {
    mePhoto = "";
    $("btn-me-photo-x").hidden = true;
    face($("me-avatar"), "", $("me-name").textContent);
  });
  $("in-me-photo").addEventListener("change", (e) => {
    const file = e.target.files[0];
    e.target.value = "";
    if (!file) return;
    const img = new Image(), url = URL.createObjectURL(file);
    img.onload = () => {
      const c = document.createElement("canvas"), side = Math.min(img.width, img.height);
      c.width = c.height = 192;
      c.getContext("2d").drawImage(img, (img.width - side) / 2, (img.height - side) / 2, side, side, 0, 0, 192, 192);
      URL.revokeObjectURL(url);
      mePhoto = c.toDataURL("image/png");
      $("btn-me-photo-x").hidden = false;
      meError("");
      face($("me-avatar"), mePhoto, "");
    };
    img.onerror = () => { URL.revokeObjectURL(url); meError("This picture cannot be opened. Please choose a JPG or PNG."); };
    img.src = url;
  });
  meForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const body = { photo: mePhoto };
    meForm.querySelectorAll("input[name]").forEach((i) => { body[i.name] = i.value; });
    let r;
    try { r = await api("/api/profile", body); } catch (err) { r = { error: err.message, ...(err.data || {}) }; }
    if (!r.success) { meError(r.error || "Your profile could not be saved.", r.field); return; }
    me = r.me;
    editMe(false);
  });

  const MODE_NAMES = {};
  document.querySelectorAll(".mode").forEach((b) => { MODE_NAMES[b.dataset.mode] = b.querySelector("b").textContent; });
  async function loadWork() {
    let w;
    try { w = await api("/api/profile"); } catch (e) { return; }
    me = w.me || me;
    if (license && meForm.hidden) renderLicense(license);
    $("me-edits").textContent = w.edits;
    $("me-month").textContent = w.this_month;
    $("me-videos").textContent = w.videos;
    const box = $("me-recent");
    box.innerHTML = "";
    if (!w.recent.length) {
      const p = document.createElement("p");
      p.className = "hint";
      p.textContent = "Your edits are listed here after the first one.";
      box.append(p);
    }
    w.recent.forEach((e) => {
      const row = document.createElement("div");
      row.className = "kv";
      const a = document.createElement("span"), b = document.createElement("b"), c = document.createElement("span");
      b.textContent = e.name;
      a.textContent = `${MODE_NAMES[e.mode] || "Edit"}, ${plural(e.timelines, "timeline")}`;
      c.textContent = fmtDate(e.at);
      row.append(b, a, c);
      box.append(row);
    });
  }

  // ------------------------------------------------------------------
  // Pricing
  // ------------------------------------------------------------------
  let buyLink = "";

  async function loadPlans() {
    const box = $("plans-local"), note = $("plans-note"), buy = $("btn-buy");
    let data;
    try { data = await api("/api/plans"); } catch (e) { data = { success: false, plans: [] }; }
    const buyUrl = data.buy_url || license.buy_url || "https://license.aivideoflow.in/index.php/buy";
    const plans = (data.plans || []).filter((p) => p.kind === "local");
    if (!plans.length) {
      box.innerHTML = '<div class="hint">Prices could not be loaded. Check your internet connection.</div>';
      return;
    }
    box.innerHTML = "";
    const pick = (p, el) => {
      box.querySelectorAll(".plan-opt").forEach((b) => b.classList.toggle("active", b === el));
      buyLink = `${buyUrl}?plan=${p.id}`;
      buy.disabled = false;
      buy.textContent = license.is_premium ? "Renew" : "Buy now";
    };
    const inr = (n) => "₹" + Number(n).toLocaleString("en-IN");
    let best = null;
    plans.forEach((p) => {
      const price = Number(p.price_inr), yearly = Number(p.validity_days) >= 300;
      const months = Math.max(1, Math.round(Number(p.validity_days) / 30.4));
      const el = document.createElement("button");
      el.type = "button";
      el.className = "plan-opt";
      const b = document.createElement("b"), a = document.createElement("span"), sm = document.createElement("small");
      b.textContent = yearly ? "Yearly" : months === 1 ? "Monthly" : p.name;
      a.className = "amount";
      a.textContent = inr(price);
      const tax = document.createElement("i");
      tax.textContent = Number(data.gst_percent) ? "+ GST" : "";   // only when the server really adds it
      a.append(tax);
      sm.textContent = months > 1 ? `${inr(Math.round(price / months))} per month` : `${p.validity_days} days`;
      el.append(b, a, sm);
      el.addEventListener("click", () => pick(p, el));
      box.appendChild(el);
      if (!best || Number(p.validity_days) > best.days) best = { days: Number(p.validity_days), p, el };
    });
    pick(best.p, best.el);
    note.textContent = data.payments_enabled ? "UPI, card or net banking. Your license key comes right after payment and by email. Enter it in My Profile."
      : "Online payment is opening soon. Contact us on WhatsApp to buy.";
  }
  $("btn-buy").addEventListener("click", () => buyLink && openUrl(buyLink));

  // ------------------------------------------------------------------
  // Your AI: the editor's own Claude / ChatGPT / Antigravity account
  // ------------------------------------------------------------------
  let ai = { connected: false, route: "", providers: [] };
  let aiWait = null;

  async function loadAi(fresh = false) {
    try { ai = await api("/api/own-ai" + (fresh ? "?fresh=1" : "")); } catch (e) { return; }
    renderAi();
  }

  function renderAi() {
    const on = !!ai.route;
    const name = ai.connected ? ai.name : "Smart AI pack";
    $("ai-pill").classList.toggle("ok", on);
    $("ai-pill-text").textContent = on ? name : "Connect your AI";
    $("set-ai-line").textContent = ai.connected ? `${ai.name} is connected. Smart AI edits with your account.`
      : on ? "Your Smart AI pack is in use. You can also connect your own AI." : "Not connected. The built-in AI makes your edits.";
    $("btn-set-ai").textContent = $("me-ai-btn").textContent = ai.connected ? "Change" : "Connect";
    $("me-ai").textContent = on ? name : "Not connected";
    $("chat-lock").hidden = on;
    $("ai-switch-text").textContent = `Smart AI · ${name}`;
    $("row-model").hidden = !ai.connected;
    if (ai.connected && $("ai-model").dataset.provider !== ai.provider) loadModels();
    syncAi();
    renderAiList();
  }

  async function loadModels() {
    const sel = $("ai-model"), provider = ai.provider;
    sel.dataset.provider = provider;
    try {
      const r = await api(`/api/own-ai/models?provider=${provider}`);
      sel.innerHTML = "";
      (r.models || []).forEach((m) => sel.add(new Option(m.name, m.id)));
      sel.value = ai.model || "";
      if (sel.selectedIndex < 0) sel.selectedIndex = 0;
    } catch (e) { sel.dataset.provider = ""; }
  }
  $("ai-model").addEventListener("change", async () => {
    const r = await api("/api/own-ai/model", { model: $("ai-model").value });
    if (!r.success) alert(r.error);
    ai.model = $("ai-model").value;
  });

  function aiMsg(text, error = false) {
    const m = $("ai-msg");
    m.hidden = !text;
    m.textContent = text || "";
    m.classList.toggle("error", error);
  }

  function renderAiList(busy = "") {
    const list = $("ai-list");
    const typed = (list.querySelector("input") || {}).value || "";
    list.innerHTML = "";
    ai.providers.forEach((p) => {
      const row = document.createElement("div");
      row.className = "ai-row";
      const info = document.createElement("div");
      const b = document.createElement("b"), by = document.createElement("small"), needs = document.createElement("p");
      b.textContent = p.name;
      by.textContent = p.by;
      b.appendChild(by);
      needs.textContent = p.needs + (p.plan ? ` · ${p.plan} plan found` : p.signed_in && p.kind === "cli" ? " · signed in on this computer" : "");
      info.append(b, needs);
      const act = document.createElement("div");
      act.className = "row-actions";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-sm";
      if (p.connected) {
        const ok = document.createElement("span");
        ok.className = "on";
        ok.textContent = "Connected";
        btn.className = "link";
        btn.textContent = "Disconnect";
        btn.addEventListener("click", async () => { await api("/api/own-ai/disconnect", {}); aiMsg(""); await loadAi(); });
        act.append(ok, btn);
      } else {
        btn.textContent = busy === p.id ? "Connecting…" : "Connect";
        btn.disabled = !!busy;
        btn.addEventListener("click", () => (p.kind === "key" ? showKeyForm(row, p) : connectAi(p)));
        act.append(btn);
      }
      row.append(info, act);
      list.appendChild(row);
      if (typed && p.kind === "key" && !p.connected) { showKeyForm(row, p); row.querySelector("input").value = typed; }
    });
  }

  function showKeyForm(row, p) {
    if (row.querySelector(".keyform")) return;
    const f = document.createElement("form");
    f.className = "keyform pick";
    f.innerHTML = '<input type="password" autocomplete="off" placeholder="sk-ant-…" aria-label="Claude API key"><button type="button" class="link">Get a key</button><button class="btn btn-primary btn-sm" type="submit">Connect</button>';
    f.querySelector(".link").addEventListener("click", () => openUrl(p.get_url));
    f.addEventListener("submit", (e) => { e.preventDefault(); connectAi(p, f.querySelector("input").value.trim()); });
    row.appendChild(f);
    f.querySelector("input").focus();
  }

  async function connectAi(p, key = "") {
    clearInterval(aiWait);
    renderAiList(p.id);
    aiMsg(`Checking ${p.name}. This takes a few seconds…`);
    let r;
    try { r = await api("/api/own-ai/connect", { provider: p.id, key }); } catch (e) { r = { success: false, error: e.message }; }
    if (r.success) {
      store.set("avf.smartAi", "1");
      await loadAi();
      aiMsg(`${p.name} is connected. Smart AI is on for your next edit.`);
      return;
    }
    if (!r.needs_setup) { renderAiList(); aiMsg(r.error || "Could not connect.", true); return; }
    // Not installed or not signed in: one window does both with the vendor's own program
    const st = await api("/api/own-ai/setup", { provider: p.id });
    if (!st.success) { renderAiList(); aiMsg(st.error || "Could not open the sign-in window.", true); return; }
    aiMsg(st.installing
      ? `A window has opened. It installs the official ${p.name} program first, then your browser opens: sign in there. This page continues by itself.`
      : `A window has opened. Sign in to ${p.name} in your browser. This page continues by itself.`);
    const until = Date.now() + 15 * 60000;
    aiWait = setInterval(async () => {
      if ($("ai-dialog").hidden || Date.now() > until) { clearInterval(aiWait); renderAiList(); return; }
      const s = await api("/api/own-ai?fresh=1").catch(() => null);
      const now = s && (s.providers || []).find((x) => x.id === p.id);
      if (now && now.signed_in) { clearInterval(aiWait); connectAi(p); }
    }, 6000);
  }

  function openAiDialog() {
    aiMsg("");
    $("ai-dialog").hidden = false;
    renderAiList();
    loadAi(true);
  }
  function closeAiDialog() { $("ai-dialog").hidden = true; clearInterval(aiWait); }
  $("ai-pill").addEventListener("click", openAiDialog);
  document.addEventListener("click", (e) => { if (e.target.closest("[data-open-ai]")) openAiDialog(); });
  $("ai-dialog-close").addEventListener("click", closeAiDialog);
  $("ai-dialog").addEventListener("click", (e) => { if (e.target === $("ai-dialog")) closeAiDialog(); });
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !$("ai-dialog").hidden) closeAiDialog(); });

  // The Smart AI switch: there when an AI is connected, on unless the editor switched it off
  function syncAi() {
    const can = !!ai.route, long = LONG_MODES.includes(mode);
    const sw = $("chk-ai-review");
    $("ai-block").hidden = long;
    $("ai-switch").hidden = !can;
    $("ai-offer").hidden = can;
    sw.checked = can && store.get("avf.smartAi") !== "0";
    $("ai-audio").hidden = !(sw.checked && license.has_credits);
    $("in-voice").hidden = !$("chk-ai-voice").checked;
  }

  // ------------------------------------------------------------------
  // AI Studio
  // ------------------------------------------------------------------
  // key, name, detail, made by default
  const OUTPUTS = {
    wedding: [["teaser", "Teaser", "60 sec"], ["highlight", "Highlight", "4 min"], ["full_film", "Full film", "every camera"], ["reel", "Reel", "30 sec, vertical", false]],
    event: [["highlight", "Highlight", "3 min"], ["reel", "Reel", "30 sec, vertical"], ["full_film", "Full film", "in order", false]],
    reels: [["teaser", "Reel", "45 sec"], ["highlight", "Short reel", "30 sec"]],
    youtube: [["highlight", "Main video", "6 min"], ["full_film", "Shorts", "60 sec, vertical"]],
    music_video: [["highlight", "Music video", "3 min"], ["full_film", "Mood montage", "60 sec"]],
    podcast: [["clean", "Clean edit", "no silences"], ["shorts", "3 shorts", "liveliest moments"]],
    tutorial: [["clean", "Clean edit", "no pauses"], ["chapters", "Chapters", "for YouTube"]],
    custom: [["highlight", "Photo ad", "length of the voice"], ["teaser", "Short ad", "30 sec"]],
  };
  const LONG_MODES = ["podcast", "tutorial"];
  let cutLevel = store.get("avf.cut") || "normal";
  let mode = START_MODE || store.get("avf.mode") || "wedding";
  let nle = "resolve";
  let song = null, songFor = "";
  let loadedFolder = null;
  const consoleBox = $("console");

  function renderOutputs() {
    $("outputs").innerHTML = "";
    OUTPUTS[mode].forEach(([key, label, detail, on = true]) => {
      const l = document.createElement("label");
      l.className = "out";
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = on;
      cb.value = key;
      const t = document.createElement("span"), d = document.createElement("small");
      t.textContent = label;
      d.textContent = detail;
      t.append(d);
      l.append(cb, t);
      $("outputs").appendChild(l);
    });
  }

  function setMode(m) {
    mode = OUTPUTS[m] ? m : "wedding";
    store.set("avf.mode", mode);
    document.body.dataset.mode = mode;
    document.querySelectorAll(".mode").forEach((b) => {
      b.classList.toggle("active", b.dataset.mode === mode);
      b.setAttribute("aria-pressed", b.dataset.mode === mode);
    });
    const long = LONG_MODES.includes(mode);
    document.querySelectorAll(".short-only").forEach((el) => el.hidden = long);
    document.querySelectorAll(".long-only").forEach((el) => el.hidden = !long);
    $("lbl-folder").textContent = long ? "Recording" : mode === "custom" ? "Photos and voiceover" : "Footage";
    $("in-audio").placeholder = mode === "custom" ? "Voiceover (optional)" : "Song or songs folder (optional)";
    songUse();
    if (!loadedFolder) $("folder-info").textContent = "";
    $("mode-hint").textContent = {
      wedding: "Two or three cameras are lined up by themselves.",
      event: "Birthday, engagement, company or school event. Strong opening, then the day in order. Several cameras are lined up by themselves.",
      reels: "Vertical, fast cuts on the beat of your song.",
      youtube: "Main edit and vertical shorts, cut on the beat. Cameras are synced by their sound.",
      music_video: "Cut on the beat. Takes shot to playback are placed by their sound.",
      podcast: "Silences removed, vertical shorts made. Cameras are synced by their sound.",
      tutorial: "Pauses removed, YouTube chapters made.",
      custom: "Your photos, logos and PSD layers move with the voiceover.",
    }[mode] || "";
    renderOutputs();
    $("same-day-row").hidden = mode !== "wedding";
    syncAi();
    syncMore();
  }
  document.querySelectorAll(".mode").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
  function setCut(v) {
    cutLevel = v === "tight" ? "tight" : "normal";
    store.set("avf.cut", cutLevel);
    document.querySelectorAll("#cut-level button").forEach((b) => b.classList.toggle("active", b.dataset.cut === cutLevel));
  }
  document.querySelectorAll("#cut-level button").forEach((b) => b.addEventListener("click", () => setCut(b.dataset.cut)));
  // Where the edit goes: one choice, plus two rare extras under More options
  let dest = ["resolve", "premiere", "edius", "fcp", "video"].includes(store.get("avf.dest")) ? store.get("avf.dest") : "";
  let deliver = "editor";
  $("chk-also-video").checked = store.get("avf.alsoVideo") === "1";
  $("chk-all-editors").checked = store.get("avf.allEditors") === "1";
  function setDest(v, chosen = true) {
    dest = v;
    if (chosen) store.set("avf.dest", v);
    document.querySelectorAll("#dests button").forEach((b) => b.classList.toggle("active", b.dataset.dest === v));
    applyDest();
  }
  function applyDest() {
    const video = dest === "video";
    $("row-also-video").hidden = $("row-all-editors").hidden = video;
    deliver = video ? "video" : $("chk-also-video").checked ? "both" : "editor";
    nle = video ? "resolve" : $("chk-all-editors").checked ? "both" : dest;
    $("pstep-nle").textContent = video ? "Make the finished video" : "Open it in your editor";
    syncMore();
  }
  function syncMore() {
    const parts = [];
    if (mode === "wedding" && $("chk-same-day").checked) parts.push("same-day");
    if (deliver === "both") parts.push("finished MP4");
    if (nle === "both" && dest !== "video") parts.push("all editors");
    if (LONG_MODES.includes(mode) && cutLevel === "tight") parts.push("tight cut");
    $("more-sum").textContent = parts.join(", ");
    $("more").hidden = mode !== "wedding" && !LONG_MODES.includes(mode) && dest === "video";   // nothing left to choose
  }
  document.querySelectorAll("#dests button").forEach((b) => b.addEventListener("click", () => setDest(b.dataset.dest)));
  [["chk-also-video", "avf.alsoVideo"], ["chk-all-editors", "avf.allEditors"]].forEach(([id, key]) => $(id).addEventListener("change", () => {
    store.set(key, $(id).checked ? "1" : "0");
    applyDest();
  }));
  $("chk-same-day").checked = store.get("avf.sameDay") === "1";
  $("chk-same-day").addEventListener("change", () => store.set("avf.sameDay", $("chk-same-day").checked ? "1" : "0"));
  $("more").addEventListener("change", syncMore);
  $("cut-level").addEventListener("click", syncMore);
  const destChosen = !!dest;
  setDest(dest || "resolve", false);
  // Until the editor picks one, follow what is on this computer: the editing program that is open, else installed.
  window.avfAutoNle = (data) => {
    if (destChosen || store.get("avf.dest")) return;
    const r = data.resolve || {}, p = data.premiere || {}, e = data.edius || {}, f = data.fcp || {};
    const pick = r.resolve_running ? "resolve" : p.running ? "premiere" : e.running ? "edius" : f.running ? "fcp"
      : r.installed && !r.needs_menu_click ? "resolve" : p.installed ? "premiere" : e.installed ? "edius" : f.installed ? "fcp" : r.installed ? "resolve" : "";
    if (pick && pick !== dest) setDest(pick, false);
  };
  $("chk-ai-review").addEventListener("change", () => { store.set("avf.smartAi", $("chk-ai-review").checked ? "1" : "0"); syncAi(); });
  $("chk-ai-voice").addEventListener("change", syncAi);

  async function browseInto(input, kind, prompt) {
    const r = await api("/api/browse", { kind, prompt });
    if (r.path) { input.value = r.path; return r.path; }
    if (r.error) alert(r.error);
    return null;
  }

  // One song (for every film, or for the one film chosen) or a folder of songs
  async function loadSong() {
    const path = $("in-audio").value.trim();
    songFor = "";
    song = null;
    if (path) {
      try { song = await api("/api/songs", { path }); } catch (e) { song = null; }
      if (path !== $("in-audio").value.trim()) return;
    }
    songUse();
  }

  async function loadFolder() {
    const path = $("in-folder").value.trim();
    const info = $("folder-info");
    loadedFolder = null;
    if (!path) { info.className = "hint error"; info.textContent = "Choose your footage folder first."; return false; }
    info.className = "hint";
    info.textContent = "Scanning…";
    const r = await api("/api/scan-folder", { path });
    if (!r.success) { info.className = "hint error"; info.textContent = r.error; return false; }
    const totalMedia = (r.video_count || 0) + (r.image_count || 0);
    if (!totalMedia) { info.className = "hint error"; info.textContent = "No video, PSD, or image files found in this folder."; return false; }
    $("in-folder").value = r.folder;
    store.set("avf.folder", r.folder);
    info.className = "hint ok";
    const plural = (n, w) => `${n} ${w}${n === 1 ? "" : "s"}`;
    const desc = [r.video_count && plural(r.video_count, "clip"), r.image_count && plural(r.image_count, "photo"),
      r.audio_count && plural(r.audio_count, "audio file"), `${r.total_gb} GB`].filter(Boolean).join(", ");
    info.textContent = desc;
    loadedFolder = r.folder;
    return true;
  }

  function songUse() {
    const films = [...$("outputs").querySelectorAll("input:checked")].filter((c) => !(c.value === "full_film" && (mode === "wedding" || mode === "event")));
    const one = !!song && song.success && !song.folder && mode !== "custom" && films.length > 1;
    if (songFor && !films.some((c) => c.value === songFor)) songFor = "";
    const sel = $("song-for");
    sel.innerHTML = "";
    sel.append(new Option("every film", ""), ...films.map((c) => new Option(`only the ${c.nextSibling.firstChild.textContent.toLowerCase()}`, c.value)));
    sel.value = songFor;
    $("song-for-row").hidden = !one;
    const info = $("song-info");
    const bad = !!song && (!song.success || !song.count);
    info.textContent = !song ? "" : !song.success ? "This song was not found." : !song.folder ? song.path.split(/[\\/]/).pop() : !song.count ? "There is no song in this folder."
      : mode === "custom" ? "Please choose one voice file." : `${song.count} song${song.count === 1 ? "" : "s"}. The right one goes on each film.`;
    info.className = `hint${bad ? " error" : song && song.folder ? " ok" : ""}`;
    info.hidden = !info.textContent;
    $("song-use").hidden = LONG_MODES.includes(mode) || info.hidden;
  }

  setMode(mode);
  setCut(cutLevel);
  applyDest();

  $("in-folder").value = store.get("avf.folder");
  $("in-audio").value = store.get("avf.audio");
  $("in-ref").value = store.get("avf.ref");
  if ($("in-folder").value) loadFolder();

  $("btn-browse-folder").addEventListener("click", async () => {
    if (await browseInto($("in-folder"), "folder", "Select your raw footage folder")) loadFolder();
  });
  $("in-folder").addEventListener("change", loadFolder);
  $("btn-clear-folder").addEventListener("click", () => {
    $("in-folder").value = "";
    store.set("avf.folder", "");
    loadedFolder = null;
    const info = $("folder-info");
    info.className = "hint";
    info.textContent = "";
  });
  $("in-folder").addEventListener("keydown", (e) => { if (e.key === "Enter") loadFolder(); });
  const songMenu = $("song-menu");
  const openSongMenu = (open) => {
    songMenu.hidden = !open;
    $("btn-browse-audio").setAttribute("aria-expanded", open);
    if (open) $("btn-song-one").focus();
  };
  const pickSong = async (kind, prompt) => {
    openSongMenu(false);
    if (await browseInto($("in-audio"), kind, prompt)) loadSong();
  };
  $("btn-browse-audio").addEventListener("click", () => (mode === "custom" ? pickSong("audio", "Select the voiceover") : openSongMenu(songMenu.hidden)));
  $("btn-song-one").addEventListener("click", () => pickSong("audio", "Select the song"));
  $("btn-song-folder").addEventListener("click", () => pickSong("folder", "Select the folder with your songs"));
  document.addEventListener("click", (e) => { if (!songMenu.hidden && !e.target.closest(".menu-wrap")) openSongMenu(false); });
  songMenu.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { openSongMenu(false); $("btn-browse-audio").focus(); }
    if (e.key === "ArrowDown" || e.key === "ArrowUp") { e.preventDefault(); $(document.activeElement.id === "btn-song-one" ? "btn-song-folder" : "btn-song-one").focus(); }
  });
  $("in-audio").addEventListener("change", loadSong);
  $("song-for").addEventListener("change", () => { songFor = $("song-for").value; });
  $("outputs").addEventListener("change", songUse);
  $("btn-clear-audio").addEventListener("click", () => {
    $("in-audio").value = "";
    store.set("avf.audio", "");
    loadSong();
  });
  loadSong();
  $("btn-browse-ref").addEventListener("click", () => browseInto($("in-ref"), "video", "Select a reference video"));
  $("btn-clear-ref").addEventListener("click", () => {
    $("in-ref").value = "";
    store.set("avf.ref", "");
  });

  let editJob = "";
  function editBusy(id) {
    editJob = id;
    $("btn-stop").hidden = !id;
    $("btn-stop").disabled = false;
    $("btn-stop").textContent = "Stop";
  }
  $("btn-stop").addEventListener("click", () => stopJob(editJob, $("btn-stop")));

  $("btn-run").addEventListener("click", async () => {
    if (!loadedFolder || loadedFolder !== $("in-folder").value.trim()) {
      if (!(await loadFolder())) return;
    }
    const formats = [...$("outputs").querySelectorAll("input:checked")].map((c) => c.value);
    if (!formats.length) return alert("Choose at least one thing to make under You get.");
    const audio = $("in-audio").value.trim();
    const ref = $("in-ref").value.trim();
    store.set("avf.audio", audio);
    store.set("avf.ref", ref);

    const btn = $("btn-run");
    const prog = $("progress");
    btn.disabled = true;
    btn.textContent = "Working…";
    prog.classList.add("active");
    resetLiveProgress();
    updateLiveProgress(5, "Scanning media clips…");
    consoleBox.innerHTML = "";
    try {
      const started = await api("/api/run-wedding", {
        folder: loadedFolder, audio, audio_for: songFor, formats, target_nle: nle, mode, ref_video: ref, deliver,
        instructions: $("in-notes").value.trim(),
        tier: $("chk-ai-review").checked && !LONG_MODES.includes(mode) ? "premium" : "free",
        ai_music: !$("ai-audio").hidden && $("chk-ai-music").checked,
        voiceover: !$("ai-audio").hidden && $("chk-ai-voice").checked ? ($("in-voice").value.trim() || "auto") : "",
        cut_level: cutLevel,
        same_day: mode === "wedding" && $("chk-same-day") ? $("chk-same-day").checked : false,
      });
      if (!started.success) {
        log(consoleBox, started.error, "warning");
        updateLiveProgress(0, "Stopped: " + started.error);
        if (started.limit && confirm(started.error + "\n\nOpen the plans now?")) go("plan");
        return;
      }
      const job_id = started.job_id;
      editBusy(job_id);
      const job = await pollJob(
        job_id,
        (l) => log(consoleBox, l.msg, l.level, l.t),
        (p, msg) => updateLiveProgress(p, msg)
      );
      if (job.status === "error") {
        const stopped = job.error === "Stopped.";
        log(consoleBox, stopped ? "Stopped." : "Stopped: " + (job.error || "unknown error"), stopped ? "info" : "error");
        updateLiveProgress(job.progress || 0, stopped ? "Stopped." : "Error: " + (job.error || "Stopped"));
      } else {
        const vids = (job.result && job.result.final_videos) || [];
        const where = { resolve: "DaVinci Resolve", premiere: "Premiere Pro", edius: "EDIUS", fcp: "Final Cut Pro", both: "all editors" }[nle];
        updateLiveProgress(100, deliver === "video"
          ? (vids.length ? `Done. ${vids.length} finished video${vids.length === 1 ? "" : "s"} in the output folder.` : "The video could not be made. Open Details to see why.")
          : ((job.result || {}).next_step ? `Your timelines are ready. ${job.result.next_step}` : `Done. Your timelines are in ${where}.`) + (vids.length ? ` ${vids.length} finished video${vids.length === 1 ? "" : "s"} too.` : ""));
        if (vids.length && job.result.final_video_dir) api("/api/open-folder", { path: job.result.final_video_dir });
      }
      fetchStatus();
      fetchLicense();
      loadLastPlan();
    } catch (e) {
      log(consoleBox, e.message, "error");
      updateLiveProgress(0, "Error: " + e.message);
    } finally {
      editBusy("");
      btn.disabled = false;
      btn.textContent = "Make my edit";
    }
  });

  $("btn-open-output").addEventListener("click", () => api("/api/open-folder", {}));

  $("btn-send-again").addEventListener("click", async () => {
    const btn = $("btn-send-again");
    btn.disabled = true;
    try {
      if (nle === "resolve" || nle === "both") {
        log(consoleBox, "Sending the last edit plan to DaVinci Resolve…", "info");
        const r = await api("/api/resolve/send", {});
        log(consoleBox, r.success ? r.message : r.error, r.success ? "info" : "warning");
      }
      if (nle === "edius" || nle === "both") {
        log(consoleBox, "Sending timelines directly to open EDIUS (Standard / Dongle safe)…", "info");
        const r = await api("/api/edius/send", {});
        log(consoleBox, r.success ? r.message : r.error, r.success ? (r.needs_admin ? "warning" : "info") : "warning");
        if (r.success && !r.sent && r.edius_dir) api("/api/open-folder", { path: r.edius_dir });
      }
      if (nle === "fcp") {
        log(consoleBox, "Opening the last timelines in Final Cut Pro…", "info");
        const r = await api("/api/fcp/send", {});
        log(consoleBox, r.success ? r.message : r.error, r.success ? "info" : "warning");
      }
      if (nle === "premiere" || nle === "both") {
        log(consoleBox, "Sending the last timelines to Premiere Pro as a new project (it opens if it is closed)…", "info");
        const r = await api("/api/premiere/send", {});
        log(consoleBox, r.success ? r.message : r.error, r.success ? "info" : "warning");
      }
    } catch (e) {
      log(consoleBox, e.message, "error");
    } finally {
      btn.disabled = false;
    }
  });

  // ------------------------------------------------------------------
  // Smart AI Prompt Chips & Timeline Re-Edit System
  // ------------------------------------------------------------------
  async function loadLastPlan() {
    try {
      const res = await api("/api/last-plan");
      const card = $("reedit-card");
      if (!card) return;
      if (!res.has_plan) {
        card.hidden = true;
        return;
      }
      card.hidden = false;
      loadPeople();
      const pName = $("reedit-project-name");
      if (pName) pName.textContent = res.project_name || "Active Project";

      if (res.ref_video && $("in-reedit-ref") && !$("in-reedit-ref").value) {
        $("in-reedit-ref").value = res.ref_video;
      }

      const sel = $("reedit-timeline-select");
      if (sel && res.timelines && res.timelines.length) {
        const curVal = sel.value;
        sel.innerHTML = '<option value="all">All timelines</option>';
        res.timelines.forEach((tl) => {
          const opt = document.createElement("option");
          opt.value = tl.key;
          const durStr = tl.duration ? ` · ${Math.round(tl.duration)}s` : "";
          opt.textContent = `${tl.name}${durStr}`;
          sel.appendChild(opt);
        });
        if (curVal && [...sel.options].some((o) => o.value === curVal)) {
          sel.value = curVal;
        }
      }
    } catch (e) {
      /* offline or no plan */
    }
  }

  // ------------------------------------------------------------------
  // People: Bride, Groom & family (STEP 2) — face data stays on this computer
  // ------------------------------------------------------------------
  const ROLE_LABEL = {
    bride: "Bride (Dulhan)", groom: "Groom (Dulha)", bride_mother: "Bride's mother", bride_father: "Bride's father",
    groom_mother: "Groom's mother", groom_father: "Groom's father", sibling: "Brother / Sister",
    relative: "Relative", friend: "Friend", guest: "Guest",
  };
  const peopleCard = $("people-card");

  function renderPeople(r) {
    if (!peopleCard) return;
    peopleCard.hidden = !r.has_project && r.has_project !== undefined;
    const consent = $("people-consent");
    if (r.consent !== undefined) consent.checked = !!r.consent;
    const persons = r.persons || [];
    const auto = new Set(r.auto_couple || []);
    $("people-status").textContent = persons.length ? `${persons.length} people` : "";
    const refs = $("people-ref-thumbs");
    refs.innerHTML = "";
    (r.references || []).forEach((ref) => {
      const span = document.createElement("span");
      span.className = "ref";
      span.innerHTML = `<img alt=""><span></span><button type="button" title="Remove this photo">✕</button>`;
      span.querySelector("img").src = ref.thumb;
      span.querySelector("span").textContent = ROLE_LABEL[ref.role] || ref.role;
      span.querySelector("button").addEventListener("click", () => peopleAction("/api/people/reference/remove", { role: ref.role }));
      refs.appendChild(span);
    });
    const grid = $("people-grid");
    grid.innerHTML = "";
    persons.slice(0, 30).forEach((p) => {
      const el = document.createElement("div");
      const couple = p.role === "bride" || p.role === "groom" || (!p.role && auto.has(p.id));
      el.className = "person" + (couple ? " is-couple" : "");
      el.innerHTML = `<img alt=""><div class="meta"></div><select></select>`;
      el.querySelector("img").src = p.thumb;
      el.querySelector(".meta").textContent = `${p.clips} clip${p.clips === 1 ? "" : "s"}` +
        (p.role_from === "photo" ? " · photo match" : (!p.role && auto.has(p.id) ? " · couple (auto)" : ""));
      const sel = el.querySelector("select");
      sel.add(new Option("— Not named —", ""));
      Object.entries(ROLE_LABEL).forEach(([k, v]) => sel.add(new Option(v, k)));
      sel.value = p.role || "";
      sel.addEventListener("change", () => peopleAction("/api/people/role", { id: p.id, role: sel.value || null }));
      grid.appendChild(el);
    });
    $("people-tools").hidden = !consent.checked;
    $("btn-people-delete").hidden = !persons.length && !(r.references || []).length;
  }

  async function loadPeople() {
    if (!peopleCard) return;
    try { renderPeople(await api("/api/people")); } catch (e) { /* offline */ }
  }

  async function peopleAction(path, body) {
    try {
      const r = await api(path, body);
      if (!r.success) throw new Error(r.error || "Could not update people.");
      renderPeople(r);
    } catch (e) {
      log(consoleBox, e.message, "error");
    }
  }

  async function peopleJob(path, body, label) {
    peopleCard.setAttribute("aria-busy", "true");
    log(consoleBox, label, "info");
    try {
      const r = await api(path, body);
      if (!r.success) throw new Error(r.error || "Could not start.");
      const job = await pollJob(r.job_id, (l) => log(consoleBox, l.msg, l.level, l.t));
      if (job.status === "error") throw new Error(job.error || "People recognition stopped.");
      renderPeople(job.result || {});
    } catch (e) {
      log(consoleBox, e.message, "error");
    } finally {
      peopleCard.removeAttribute("aria-busy");
      loadPeople();
    }
  }

  if (peopleCard) {
    $("people-consent").addEventListener("change", async (e) => {
      const hasData = $("people-grid").children.length || $("people-ref-thumbs").children.length;
      if (!e.target.checked && hasData) {
        if (!confirm(say("Anumati hatane par is project ka saara face data delete ho jayega. Continue?", "This deletes all face data of this project. Continue?"))) { e.target.checked = true; return; }
        await peopleAction("/api/people/delete", {});
        e.target.checked = false;
      }
      $("people-tools").hidden = !e.target.checked;
    });
    $("btn-people-scan").addEventListener("click", () => peopleJob("/api/people/scan", {}, "👥 Finding the bride, groom and family in this project…"));
    ["btn-people-ref-bride", "btn-people-ref-groom"].forEach((id) => $(id).addEventListener("click", async () => {
      const role = $(id).dataset.role;
      const pick = await api("/api/browse", { kind: "image", prompt: `Select a clear photo of the ${role}` });
      if (!pick || !pick.path) return;
      peopleJob("/api/people/reference", { role, path: pick.path }, `📷 Matching the ${role}'s photo with the footage…`);
    }));
    $("btn-people-delete").addEventListener("click", async () => {
      if (!confirm(say("Is project ke saare chehre, photos aur naam delete kar dein?", "Delete all faces, photos and names of this project?"))) return;
      await peopleAction("/api/people/delete", {});
      $("people-consent").checked = false;
      renderPeople({ consent: false, persons: [], references: [] });
    });
  }

  if ($("btn-browse-reedit-ref")) {
    $("btn-browse-reedit-ref").addEventListener("click", () => browseInto($("in-reedit-ref"), "video", "Select reference video for re-edit"));
  }
  if ($("btn-clear-reedit-ref")) {
    $("btn-clear-reedit-ref").addEventListener("click", () => {
      $("in-reedit-ref").value = "";
    });
  }

  const btnReedit = $("btn-run-reedit");
  if (btnReedit) {
    btnReedit.addEventListener("click", async () => {
      const prompt = $("in-reedit-prompt").value.trim();
      const refVideo = $("in-reedit-ref") ? $("in-reedit-ref").value.trim() : "";
      if (!prompt && !refVideo) return alert("Write what should change, or choose a reference video.");
      const timeline = $("reedit-timeline-select").value;
      const prog = $("progress");
      btnReedit.disabled = true;
      btnReedit.textContent = "Working…";
      prog.classList.add("active");
      resetLiveProgress();
      updateLiveProgress(10, "Analyzing timeline clips for re-edit…");
      consoleBox.innerHTML = "";
      log(consoleBox, `Changing the edit: ${prompt || "match the reference"}`, "info");

      try {
        const res = await api("/api/re-edit-timeline", { prompt, timeline, target_nle: nle, ref_video: refVideo, deliver });
        if (!res.success) {
          log(consoleBox, res.error || "Re-Edit could not be started.", "error");
          updateLiveProgress(0, "Error: " + (res.error || "Failed"));
          return;
        }
        editBusy(res.job_id);
        const job = await pollJob(
          res.job_id,
          (l) => log(consoleBox, l.msg, l.level, l.t),
          (p, msg) => updateLiveProgress(p, msg)
        );
        if (job.status === "error") {
          const stopped = job.error === "Stopped.";
          log(consoleBox, stopped ? "Stopped." : "Re-Edit stopped: " + (job.error || "unknown error"), stopped ? "info" : "error");
          updateLiveProgress(job.progress || 0, stopped ? "Stopped." : "Error: " + (job.error || "Stopped"));
        } else {
          log(consoleBox, "The new edit is ready.", "info");
          const vids = (job.result && job.result.final_videos) || [];
          updateLiveProgress(100, deliver === "video"
            ? (vids.length ? "Done. The new video is in the output folder." : "The video could not be made. Open Details to see why.")
            : ((job.result || {}).next_step ? `The new edit is ready. ${job.result.next_step}` : "Done. The new edit is in your editor.") + (vids.length ? " The new video too." : ""));
          if (vids.length && job.result.final_video_dir) api("/api/open-folder", { path: job.result.final_video_dir });
        }
        loadLastPlan();
        fetchStatus();
      } catch (e) {
        log(consoleBox, e.message, "error");
        updateLiveProgress(0, "Error: " + e.message);
      } finally {
        editBusy("");
        btnReedit.disabled = false;
        btnReedit.textContent = "Change the edit";
      }
    });
  }

  // ------------------------------------------------------------------
  // AI Chat: works like Claude Code. Shows what the AI thinks, looks at and makes, and can be stopped.
  // ------------------------------------------------------------------
  const chatLog = $("chat-log");
  let chatJob = "";
  const make = (tag, cls = "", text = "") => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    return el;
  };
  const mediaUrl = (path) => `/api/media?t=${encodeURIComponent(TOKEN)}&p=${encodeURIComponent(path)}`;

  // The newest line stays in view, also when a picture or video grows in later. Scrolling up to read stops that.
  let follow = true, chatTop = 0;
  const chatEnd = () => { if (follow) chatLog.scrollTop = chatLog.scrollHeight; };
  chatLog.addEventListener("scroll", () => {
    if (chatLog.scrollTop < chatTop - 4) follow = false;
    if (chatLog.scrollHeight - chatLog.scrollTop - chatLog.clientHeight < 60) follow = true;
    chatTop = chatLog.scrollTop;
  });
  ["load", "loadedmetadata"].forEach((ev) => chatLog.addEventListener(ev, chatEnd, true));
  function chatAdd(el) {
    chatLog.appendChild(el);
    chatEnd();
    return el;
  }
  function addMsg(text, cls) {
    const d = make("div", `msg ${cls}`);
    if (cls === "bot" || cls === "note") markdown(d, text); else d.textContent = text;
    return chatAdd(d);
  }

  // The few Markdown marks an answer uses. Built from text nodes only, so an answer can never run anything here.
  function inline(el, text) {
    text.split(/(\*\*[^*]+\*\*|`[^`]+`)/).forEach((part) => {
      if (/^\*\*[^*]+\*\*$/.test(part)) el.append(inline(make("b"), part.slice(2, -2)));
      else if (/^`[^`]+`$/.test(part)) el.append(make("code", "", part.slice(1, -1)));
      else if (part) el.append(part);
    });
    return el;
  }
  function markdown(box, text) {
    const lines = String(text).replace(/\r/g, "").split("\n");
    let list = null, para = null;
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i], item = line.match(/^\s*(?:[-*•]|(\d+)[.)])\s+(.*)$/), head = line.match(/^#{1,6}\s+(.*)$/);
      if (/^\s*```/.test(line)) {
        const code = [];
        while (++i < lines.length && !/^\s*```/.test(lines[i])) code.push(lines[i]);
        box.append(make("pre", "", code.join("\n")));
        list = para = null;
      } else if (/^\s*\|.*\|\s*$/.test(line)) {
        const table = make("table");
        for (; i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i]); i++) {
          if (/^[\s|:-]+$/.test(lines[i])) continue;
          const tr = make("tr");
          lines[i].trim().slice(1, -1).split("|").forEach((c) => tr.append(inline(make(table.children.length ? "td" : "th"), c.trim())));
          table.append(tr);
        }
        i--;
        box.append(table);
        list = para = null;
      } else if (item) {
        const kind = item[1] ? "OL" : "UL";
        if (!list || list.tagName !== kind) { list = make(kind.toLowerCase()); if (item[1]) list.start = Number(item[1]); box.append(list); }
        list.append(inline(make("li"), item[2]));
        para = null;
      } else if (head) {
        box.append(inline(make("h3"), head[1]));
        list = para = null;
      } else if (!line.trim() || /^\s*(-{3,}|\*{3,})\s*$/.test(line)) {
        list = para = null;
      } else {
        if (para) para.append(make("br")); else { para = make("p"); box.append(para); }
        inline(para, line);
        list = null;
      }
    }
  }

  // One answer in the making: the current step with a clock, the frames it looks at, and every detail on demand
  function chatWork() {
    const box = make("div", "work"), top = make("div", "work-now"), what = make("span", "", "Soch raha hoon"), clock = make("small", "", "0:00");
    const more = make("details", "work-more"), sum = make("summary", "", "Details"), list = make("div", "work-log");
    let steps = 0, strip = null, last = "";
    const began = Date.now();
    const passed = () => { const s = Math.round((Date.now() - began) / 1000); return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`; };
    const timer = setInterval(() => { clock.textContent = passed(); }, 1000);
    top.append(make("i", "dot"), what, clock);
    more.append(sum, list);
    more.hidden = true;
    box.append(top, more);
    chatAdd(box);
    const under = (el) => { chatAdd(el); chatAdd(box); };     // the current step always stays last
    return {
      log(l) {
        if (l.level === "say") { strip = null; return under(noteOf(l.msg)); }
        if (l.level === "video") { strip = null; return under(videoOf(l)); }
        if (l.level === "pictures") {
          if (!strip || strip.children.length > 40) { strip = make("div", "strip"); under(strip); }
          l.paths.forEach((p) => {
            const img = make("img");
            img.src = mediaUrl(p);
            img.alt = "Frame the AI looked at";
            strip.append(img);
          });
          strip.scrollLeft = strip.scrollWidth;
          return undefined;
        }
        more.hidden = false;
        if (l.level === "step") {
          steps += 1;
          sum.textContent = `${steps} step${steps === 1 ? "" : "s"}`;
          if (l.msg !== last) strip = null;
          last = l.msg;
          what.textContent = l.msg;
        } else if (l.level !== "error") what.textContent = l.msg.trim().slice(0, 110);
        log(list, l.msg, l.level, l.t);
        return undefined;
      },
      end(text) {
        clearInterval(timer);
        box.classList.add("over");
        what.textContent = text;
        clock.textContent = passed();
        if (more.hidden) box.remove();
      },
    };
  }
  function noteOf(text) { const d = make("div", "msg note"); markdown(d, text); return d; }
  function videoOf(l) {
    const box = make("figure", "chat-video"), v = make("video"), cap = make("figcaption"), open = make("button", "link", "Show in folder");
    v.src = mediaUrl(l.path);
    v.controls = true;
    v.preload = "metadata";
    v.playsInline = true;
    v.addEventListener("loadedmetadata", () => { v.currentTime = Math.min(2, v.duration / 4); }, { once: true });   // a picture instead of the black start
    v.addEventListener("play", () => { v.currentTime = 0; }, { once: true });
    open.type = "button";
    open.addEventListener("click", () => api("/api/open-folder", { path: l.path }));
    cap.append(make("span", "", l.msg), open);
    box.append(v, cap);
    return box;
  }

  function chatBusy(on) {
    $("chat-send").hidden = on;
    $("chat-stop").hidden = !on;
    $("chat-stop").disabled = false;
    $("chat-stop").textContent = "Stop";
    $("chat-reset").disabled = on;
    $("chips").hidden = on || chatLog.querySelectorAll(".msg.user").length > 0;
  }

  async function sendChat(text) {
    text = text.trim();
    if (!text || chatJob) return;
    $("chat-text").value = "";
    follow = true;
    addMsg(text, "user");
    chatJob = "starting";
    chatBusy(true);
    const work = chatWork();
    try {
      const r = await api("/api/assistant/send", {
        text, nle, deliver, mode, folder: $("in-folder").value.trim(), song: $("in-audio").value.trim(), reference: $("in-ref").value.trim(),
      });
      if (!r.success) throw new Error(r.error);
      chatJob = r.job_id;
      const job = await pollJob(r.job_id, work.log);
      if (job.status === "error") {
        const stopped = job.error === "Stopped.";
        work.end(stopped ? "Stopped" : "Ruk gaya");
        addMsg(stopped ? say("Rok diya. Jo ban chuka hai wo safe hai. Aage kya karna hai, likhiye.", "Stopped. What is finished is safe. Write what to do next.") : job.error || "Something went wrong.", stopped ? "bot" : "err");
      } else {
        work.end("Ho gaya");
        addMsg(job.result.reply, "bot");
      }
      fetchStatus();
      fetchLicense();
      loadLastPlan();
    } catch (e) {
      work.end("Ruk gaya");
      addMsg(e.message, "err");
    } finally {
      chatJob = "";
      chatBusy(false);
      $("chat-text").focus();
    }
  }
  async function stopJob(id, btn) {
    if (!id || id === "starting") return;
    btn.disabled = true;
    btn.textContent = "Stopping…";
    await api("/api/job/stop", { job_id: id }).catch(() => {});
  }
  $("chat-stop").addEventListener("click", () => stopJob(chatJob, $("chat-stop")));

  // Attach a footage folder, or a song / image / reference video: the path goes into the message, the AI opens it with its tools
  async function attach(kind, prompt) {
    const r = await api("/api/browse", { kind, prompt });
    if (!r || !r.path) return;
    const box = $("chat-text");
    box.value = (box.value.trim() ? box.value.trim() + " " : "") + `"${r.path}" `;
    box.focus();
  }
  $("chat-folder").addEventListener("click", () => attach("folder", say("Footage ka folder chuniye", "Choose the footage folder")));
  $("chat-attach").addEventListener("click", () => attach("file", "Gaana, image ya reference video chuniye"));

  $("chat-form").addEventListener("submit", (e) => { e.preventDefault(); sendChat($("chat-text").value); });
  $("chat-text").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); sendChat($("chat-text").value); }
    if (e.key === "Escape" && chatJob) stopJob(chatJob, $("chat-stop"));
  });
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => {
    $("chat-text").value = c.textContent + " ";     // the editor adds a folder or a wish before it starts
    $("chat-text").focus();
  }));
  $("chat-reset").addEventListener("click", async () => {
    await api("/api/assistant/reset", {});
    chatLog.innerHTML = "";
    addMsg(say("New conversation. Kya karna hai?", "New conversation. What shall we make?"), "bot");
    chatBusy(false);
  });

  // ------------------------------------------------------------------
  // Tools (forms generated from the tool schemas)
  // ------------------------------------------------------------------
  let tools = null;
  let currentTool = null;
  const GROUPS = [["resolve_", "DaVinci Resolve"], ["premiere_", "Premiere Pro"], ["edius_", "EDIUS"], ["ai_", "AI engine"], ["hyperframes_", "Titles & motion"]];

  function browseKindFor(key) {
    if (/folder|_dir$/.test(key)) return "folder";
    if (/audio|music/.test(key)) return "audio";
    if (/image|reference/.test(key)) return "image";
    if (/drx|lut|cube|xml/.test(key)) return "file";
    if (/path|clip|video/.test(key)) return "video";
    return null;
  }

  function renderToolList() {
    const q = $("tool-search").value.toLowerCase();
    const list = $("tool-list");
    list.innerHTML = "";
    const groups = GROUPS.map(([prefix, label]) => [label, tools.filter((t) => t.name.startsWith(prefix))]);
    const other = tools.filter((t) => !GROUPS.some(([p]) => t.name.startsWith(p)));
    if (other.length) groups.push(["Other", other]);
    groups.forEach(([label, items]) => {
      items = items.filter((t) => !q || t.name.includes(q) || (t.description || "").toLowerCase().includes(q));
      if (!items.length) return;
      const h = document.createElement("div");
      h.className = "tool-group";
      h.textContent = `${label} · ${items.length}`;
      list.appendChild(h);
      items.forEach((t) => {
        const b = document.createElement("button");
        b.className = "tool-item" + (currentTool === t ? " active" : "");
        b.textContent = t.name;
        b.title = t.description || "";
        b.addEventListener("click", () => selectTool(t));
        list.appendChild(b);
      });
    });
  }

  function selectTool(t) {
    currentTool = t;
    renderToolList();
    $("tool-title").textContent = t.name;
    $("tool-desc").textContent = t.description || "";
    const form = $("tool-form");
    form.innerHTML = "";
    const schema = t.inputSchema || {};
    const props = schema.properties || {};
    const required = schema.required || [];

    Object.entries(props).forEach(([key, spec]) => {
      const label = document.createElement("label");
      label.className = "lbl";
      label.textContent = key + (required.includes(key) ? " *" : "") + (spec.description ? ` — ${spec.description}` : "");
      form.appendChild(label);

      let input;
      if (spec.enum) {
        input = document.createElement("select");
        spec.enum.forEach((v) => { const o = document.createElement("option"); o.value = v; o.textContent = v; input.appendChild(o); });
        if (spec.default !== undefined) input.value = spec.default;
      } else if (spec.type === "boolean") {
        input = document.createElement("input");
        input.type = "checkbox";
        input.checked = !!spec.default;
      } else if (spec.type === "array" || spec.type === "object") {
        input = document.createElement("textarea");
        input.rows = 3;
        input.placeholder = spec.type === "array" ? "One value per line" : "JSON";
      } else {
        input = document.createElement("input");
        input.type = "text";
        if (spec.default !== undefined) input.value = spec.default;
      }
      input.name = key;
      input.dataset.type = spec.enum ? "string" : (spec.type || "string");

      const kind = browseKindFor(key);
      if (kind && input.tagName !== "SELECT" && input.type !== "checkbox" && !["number", "integer"].includes(spec.type)) {
        const row = document.createElement("div");
        row.className = "input-row";
        const b = document.createElement("button");
        b.type = "button";
        b.className = "btn";
        b.textContent = "Browse";
        b.addEventListener("click", async () => {
          const r = await api("/api/browse", { kind, prompt: `Select ${key}` });
          if (!r.path) return;
          input.value = spec.type === "array" && input.value.trim() ? `${input.value.trim()}\n${r.path}` : r.path;
        });
        row.append(input, b);
        form.appendChild(row);
      } else {
        form.appendChild(input);
      }
    });
    if (!Object.keys(props).length) {
      const p = document.createElement("p");
      p.className = "muted";
      p.textContent = "This tool needs no inputs.";
      form.appendChild(p);
    }
    $("btn-run-tool").disabled = false;
    $("tool-output").innerHTML = "";
  }

  function collectArgs() {
    const args = {};
    for (const el of $("tool-form").elements) {
      if (!el.name) continue;
      const type = el.dataset.type;
      if (type === "boolean") { args[el.name] = el.checked; continue; }
      const raw = el.value.trim();
      if (raw === "") continue;
      if (type === "number" || type === "integer") args[el.name] = Number(raw);
      else if (type === "array") {
        try { args[el.name] = JSON.parse(raw); } catch (e) { args[el.name] = raw.split("\n").map((s) => s.trim()).filter(Boolean); }
      } else if (type === "object") {
        try { args[el.name] = JSON.parse(raw); } catch (e) { throw new Error(`${el.name} must be valid JSON`); }
      } else args[el.name] = raw;
    }
    const missing = ((currentTool.inputSchema || {}).required || []).filter((k) => args[k] === undefined);
    if (missing.length) throw new Error(`Please fill: ${missing.join(", ")}`);
    return args;
  }

  async function loadTools() {
    if (tools) return;
    try {
      const r = await api("/api/tools");
      if (!r.success) { $("tool-list").innerHTML = ""; $("tool-list").textContent = r.error; return; }
      const seen = new Set();
      tools = r.tools.filter((t) => !seen.has(t.name) && seen.add(t.name));
            renderToolList();
    } catch (e) {
      $("tool-list").textContent = e.message;
    }
  }
  $("tool-search").addEventListener("input", () => tools && renderToolList());

  $("btn-run-tool").addEventListener("click", async () => {
    if (!currentTool) return;
    let args;
    try { args = collectArgs(); } catch (e) { return alert(e.message); }
    const out = $("tool-output");
    out.innerHTML = "";
    $("btn-run-tool").disabled = true;
    try {
      const { job_id } = await api("/api/tool", { name: currentTool.name, arguments: args });
      const job = await pollJob(job_id, (l) => log(out, l.msg, l.level, l.t));
      log(out, JSON.stringify(job.result ?? job.error, null, 2), job.status === "error" ? "error" : "normal");
      fetchStatus();
    } catch (e) {
      log(out, e.message, "error");
    } finally {
      $("btn-run-tool").disabled = false;
    }
  });

  // ------------------------------------------------------------------
  // Diagnostics
  // ------------------------------------------------------------------
  async function loadDiagnostics() {
    const box = $("diag");
    try {
      const d = await api("/api/diagnostics");
      renderStatus(d);
      box.innerHTML = "";
      const env = d.environment;
      const items = [["App", `${$("app-version").textContent} · ${env.os}`], ["Python", env.python], ["Output folder", env.output_dir]];
      Object.entries(env.dependencies).forEach(([k, v]) => items.push([k, v || "missing"]));
      items.forEach(([k, v]) => {
        const it = document.createElement("div");
        it.className = "item";
        const a = document.createElement("span"); a.className = "muted"; a.textContent = k;
        const b = document.createElement("span"); b.textContent = v;
        if (v === "missing") b.style.color = "var(--red)";
        it.append(a, b);
        box.appendChild(it);
      });
    } catch (e) {
      box.textContent = e.message;
    }
  }
  $("btn-diag").addEventListener("click", loadDiagnostics);

  // ------------------------------------------------------------------
  // Start
  // ------------------------------------------------------------------
  // "New version available" banner (version set in the admin portal, else the latest GitHub release).
  // Standalone builds download the installer in the background and offer "Restart & Update".
  let updatePoll = null;
  async function checkUpdate() {
    const line = $("set-update");
    try {
      const u = await api("/api/update");
      if (!u.available) {
        line.textContent = u.error ? "Could not check for updates. Is the internet on?" : `You have the newest version, v${u.current}.`;
        return;
      }
      line.textContent = u.auto ? `v${u.latest} is downloading. It installs when you close the app.` : `v${u.latest} is available.`;
      if (u.auto) await api("/api/update/download", {});
      let hidden = "";
      try { hidden = localStorage.getItem("avf-update-hidden") || ""; } catch (e) { /* storage off */ }
      if (hidden === u.latest) return;
      const btn = $("update-get");
      $("update-text").textContent = `v${u.latest} (you have v${u.current})` + (u.notes ? ` · ${u.notes}` : "") + ".";
      btn.textContent = "Download";
      btn.disabled = false;
      btn.onclick = () => openUrl(u.url);
      $("update-close").onclick = () => {
        $("update-bar").hidden = true;
        try { localStorage.setItem("avf-update-hidden", u.latest); } catch (e) { /* storage off */ }
      };
      $("update-bar").hidden = false;
      if (u.auto && !updatePoll) {
        updatePoll = setInterval(() => showUpdateProgress(u), 1500);
        showUpdateProgress(u);
      }
    } catch (e) { /* offline */ }
  }

  async function showUpdateProgress(u) {
    const btn = $("update-get");
    let s;
    try { s = await api("/api/update/status"); } catch (e) { return; }
    if (s.state === "downloading") {
      btn.textContent = `Downloading ${s.progress}%…`;
      btn.disabled = true;
      return;
    }
    clearInterval(updatePoll);
    updatePoll = null;
    btn.disabled = false;
    if (s.state === "ready") {
      btn.textContent = "Restart & Update";
      btn.onclick = async () => {
        btn.disabled = true;
        btn.textContent = "Updating…";
        const r = await api("/api/update/install", {}).catch((e) => ({ error: e.message }));
        if (r.success) {
          $("update-text").textContent = `Installing v${u.latest}. AI Video Flow will open again in a moment.`;
        } else {
          alert(r.error || "Could not start the update.");
          btn.disabled = false;
          btn.textContent = "Restart & Update";
        }
      };
    } else if (s.state === "error") {
      // Automatic download failed: fall back to the manual link
      btn.textContent = "Download";
      btn.onclick = () => openUrl(u.url);
    }
  }

  if (START_TAB && PAGES[START_TAB]) go(START_TAB);
  loadAi(true);
  checkUpdate();
  $("btn-check-update").addEventListener("click", () => { $("set-update").textContent = "Checking…"; checkUpdate(); });
  setInterval(checkUpdate, 6 * 3600 * 1000);
  fetchStatus();
  fetchLicense();
  loadWork();
  loadTools();
  loadLastPlan();
  setInterval(fetchStatus, 6000);
  setInterval(fetchLicense, 60000);
})();

// Smart AI · Advanced: whether the agent may write and run its own code
(function () {
  const cb = document.getElementById("chk-allow-code");
  const note = document.getElementById("allow-code-note");
  if (!cb) return;
  const token = () => { try { return sessionStorage.getItem("avf.session") || ""; } catch (e) { return ""; } };
  const call = (body) => fetch("/api/smart-ai/settings", body ? { method: "POST", headers: { "Content-Type": "application/json", "X-AVF-Token": token() }, body: JSON.stringify(body) } : { headers: { "X-AVF-Token": token() } }).then((r) => r.json());
  const show = (st) => {
    cb.checked = !!st.allow_code;
    note.textContent = st.sandboxed
      ? "Scripts ek surakshit sandbox me chalte hain: sirf Smart AI ke work folder aur output folder me likh sakte hain, footage ko chhu nahi sakte, internet par kuch nahi bhejte."
      : "Dhyan dein: Windows par sandbox nahi hai — Smart AI ka code aapke account ki permission se chalega. Footage ka backup rakhiye aur sirf zaroorat ho tab on kijiye.";
  };
  call().then(show).catch(() => {});
  cb.addEventListener("change", () => {
    if (cb.checked && !confirm("Smart AI ko is computer par code chalane ki anumati dein?")) { cb.checked = false; return; }
    call({ allow_code: cb.checked }).then(show).catch(() => {});
  });
})();
