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
  const fmtDate = (ts) => ts ? new Date(ts * 1000).toLocaleDateString("en-IN", { day: "2-digit", month: "short", year: "numeric" }) : "—";

  // ------------------------------------------------------------------
  // Navigation
  // ------------------------------------------------------------------
  const PAGES = {
    home: ["Home", "Your editors, footage and AI in one place"],
    studio: ["AI Studio", "Turn a folder of raw clips into ready timelines"],
    assistant: ["AI Assistant", "Tell Smart AI what to do in your editor — Hindi, Hinglish or English"],
    tools: ["Tools", "Run any editing function by hand"],
    profile: ["My Profile", "Your account, plan and license"],
    pricing: ["Pricing", "AI Editing and Smart AI Editing plans"],
    settings: ["Settings", "Claude Desktop connection and diagnostics"],
  };

  function go(tab) {
    document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    document.querySelectorAll(".pane").forEach((p) => p.classList.toggle("active", p.id === `pane-${tab}`));
    $("page-title").textContent = PAGES[tab][0];
    $("page-sub").textContent = PAGES[tab][1];
    if (tab === "settings") loadDiagnostics();
    if (tab === "tools") loadTools();
    if (tab === "pricing") loadPlans();
  }
  document.querySelectorAll(".nav-item").forEach((b) => b.addEventListener("click", () => go(b.dataset.tab)));
  document.addEventListener("click", (e) => {
    const g = e.target.closest("[data-goto]");
    if (g) go(g.dataset.goto);
  });

  // Ads and external links open in the normal browser
  document.querySelectorAll(".qa-ad").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault();
    openUrl(a.getAttribute("href"));
  }));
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
        el.className = "prog-step-item done";
      } else if (p >= s.min) {
        el.className = "prog-step-item active";
      } else {
        el.className = "prog-step-item";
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
    if (statusEl) statusEl.textContent = "Initializing AI Engine…";
    ["pstep-scan", "pstep-audio", "pstep-ai", "pstep-nle"].forEach((id) => {
      const el = $(id);
      if (el) el.className = "prog-step-item";
    });
  }

  // ------------------------------------------------------------------
  // Status (top bar, home cards, settings)
  // ------------------------------------------------------------------
  function setStatus(id, state, title) {
    const el = $(id);
    el.className = `status ${state}`;
    el.title = title;
  }
  function setBadge(id, text, state) {
    const el = $(id);
    el.textContent = text;
    el.className = `badge ${state || ""}`;
  }

  function renderStatus(data) {
    if (window.avfAutoNle) window.avfAutoNle(data);
    const r = data.resolve || {};
    const p = data.premiere || {};
    const c = (data.claude || {}).claude_desktop || {};

    setStatus("st-resolve", r.resolve_running ? "ok" : "warn", r.resolve_running ? `DaVinci Resolve ${r.version || ""} connected` : "DaVinci Resolve is not running");
    setBadge("home-resolve-badge", r.resolve_running ? "Connected" : "Not running", r.resolve_running ? "ok" : "warn");
    $("home-resolve-project").textContent = r.resolve_running ? (r.current_project || "No project open") : "Open DaVinci Resolve";
    $("home-resolve-timelines").textContent = r.resolve_running ? String(r.timeline_count ?? 0) : "—";
    $("set-resolve").textContent = r.resolve_running ? `Connected ${r.version || ""}` : "Not running";

    const pText = p.installed ? (p.running ? "Running" : "Installed") : "Not installed";
    setStatus("st-premiere", p.running ? "ok" : (p.installed ? "warn" : ""), `Premiere Pro: ${pText}`);
    setBadge("home-premiere-badge", pText, p.running ? "ok" : "warn");
    $("home-premiere-version").textContent = p.installed ? (p.app_name || p.version || "Installed") : "—";
    $("set-premiere").textContent = pText;

    const ed = data.edius || {};
    const edDongle = ed.dongle_vendor || (ed.dongle_detected ? "Dongle" : "");
    const edProj = ed.active_project_name || "";
    const edText = ed.running
      ? (edDongle ? `Running (${edDongle})` : "Running")
      : (ed.installed ? (edDongle ? `Installed · ${edDongle}` : "Installed") : (ed.system_os && ed.system_os !== "Windows" ? "Windows only" : "Not installed"));
    const edTip = ed.running
      ? (ed.uipi_blocked
        ? `EDIUS (${edProj || ed.window_title || edDongle || "Dongle"}) Admin mode me hai — send karte waqt UAC popup par Yes dabayein`
        : `EDIUS connected${edDongle ? ` (${edDongle})` : ""}${edProj ? ` · Project: ${edProj}` : ""}`)
      : `EDIUS: ${edText}`;
    setStatus("st-edius", ed.running ? "ok" : (ed.installed ? "warn" : ""), edTip);
    setBadge("home-edius-badge", edText, ed.running ? "ok" : "warn");
    $("home-edius-version").textContent = ed.running
      ? (edProj ? `Project: ${edProj}` : (ed.window_title || ed.app_name || ed.version || "Running"))
      : (ed.installed ? (ed.app_name || ed.version || "Installed") : (edText === "Windows only" ? "Use the XML export" : "—"));

    setStatus("st-claude", c.configured ? "ok" : "warn", c.configured ? "Claude Desktop is connected" : "Press Connect to link Claude Desktop");
    setBadge("home-claude-badge", c.configured ? "Connected" : "Not connected", c.configured ? "ok" : "warn");
    $("set-claude").textContent = c.configured ? "Connected" : "Not connected";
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
    alert(r.resolve_running ? `DaVinci Resolve connected · Project: ${r.current_project || "none"}` :
      "DaVinci Resolve is not reachable. Open it and set Preferences → System → General → External scripting using: Local.");
  });

  // ------------------------------------------------------------------
  // License
  // ------------------------------------------------------------------
  let license = { is_premium: false };

  function renderLicense(l) {
    license = l;
    const name = l.is_premium && l.client_name ? l.client_name : "Guest";
    const initial = (name.trim()[0] || "?").toUpperCase();
    $("chip-name").textContent = name;
    $("plan-chip").textContent = "My Profile";
    const creditsText = !l.is_premium ? "" : (l.plan_type === "local" ? "Unlimited editing" : (l.unlimited ? "Unlimited Smart AI" : `${l.credits_remaining} Smart AI weddings left`));
    $("chip-credits").textContent = l.is_premium ? creditsText : (l.free_left_today === 0 ? "Free · used for today" : `Free · ${l.free_limit ?? 1} per day`);
    $("chip-avatar").textContent = initial;
    document.querySelector(".side-profile").classList.toggle("premium", !!l.is_premium);
    $("pf-avatar").textContent = initial;
    $("pf-name").textContent = name;
    $("pf-email").textContent = l.is_premium ? (l.client_email || "—") : "Activate a license to see your account";
    $("pf-plan").textContent = l.is_premium ? l.plan_name : "Free Edition";
    $("pf-plan").classList.toggle("premium", !!l.is_premium);
    $("lic-credits").textContent = !l.ai_enabled ? "—" : (l.unlimited ? "Unlimited" : String(l.credits_remaining));
    $("lic-expiry").textContent = l.is_premium ? fmtDate(l.expires_at) : "—";
    $("lic-machine").textContent = l.machine_id || "…";
    if (l.license_key && !$("lic-key").value) $("lic-key").value = l.license_key;
    const err = $("lic-error");
    err.hidden = !l.error;
    err.textContent = l.error || "";

    $("chat-lock").hidden = !!l.has_credits;
    const review = $("chk-ai-review");
    review.disabled = false;
    const banner = $("smart-ai-locked-banner");
    if (banner) banner.hidden = !review.checked || l.has_credits;
    ["chk-ai-music", "chk-ai-voice"].forEach((id) => { $(id).disabled = !l.has_credits; if (!l.has_credits) $(id).checked = false; });
    syncAiAudio();
    const from = l.price_from || { local: 399, ai: 999 };
    const inr = (n) => "₹" + Number(n).toLocaleString("en-IN");
    const limit = l.free_limit ?? 1;
    const limitText = limit ? `${limit} project${limit === 1 ? "" : "s"} per day` : "paused";
    document.querySelectorAll(".free-limit-text").forEach((el) => (el.textContent = limitText));
    document.querySelectorAll(".price-local").forEach((el) => (el.textContent = inr(from.local)));
    document.querySelectorAll(".price-ai").forEach((el) => (el.textContent = inr(from.ai)));
    $("ai-review-note").textContent = l.has_credits
      ? `Smart AI looks at every candidate shot and picks the most emotional moments. Uses 1 wedding credit (${l.unlimited ? "unlimited plan" : l.credits_remaining + " left"}).`
      : (l.ai_enabled ? "No Smart AI weddings left — add a Smart AI pack to continue."
        : `Needs a Smart AI pack (from ${inr(from.ai)}). See Pricing.`);

    const quota = $("quota");
    if (l.is_premium) {
      quota.hidden = true;
    } else {
      quota.hidden = false;
      quota.innerHTML = "";
      const left = l.free_left_today;
      const txt = document.createElement("span");
      txt.textContent = l.free_offline ? `Free plan · ${limitText} · needs an internet connection to start a project.`
        : left == null || left > 0 ? `Free plan · ${limitText}` + (left == null ? "." : ` (${left} left today).`)
        : (limit ? "Today's free projects are used. They reset at midnight." : "The free plan is paused.");
      const go = document.createElement("button");
      go.className = "link";
      go.dataset.goto = "pricing";
      go.textContent = `Go unlimited from ${inr(from.local)}/month →`;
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
    const r = await api("/api/license/refresh", {});
    await fetchLicense();
    if (!r.success && r.error) alert(r.error);
  });
  $("btn-remove-lic").addEventListener("click", async () => {
    if (!confirm("Remove the license from this computer?")) return;
    const r = await api("/api/license/deactivate", {});
    $("lic-key").value = "";
    await fetchLicense();
    alert(r.message);
  });
  $("btn-copy-machine").addEventListener("click", () => {
    navigator.clipboard.writeText($("lic-machine").textContent);
    $("btn-copy-machine").textContent = "Copied";
    setTimeout(() => $("btn-copy-machine").textContent = "Copy", 1500);
  });
  // ------------------------------------------------------------------
  // Pricing
  // ------------------------------------------------------------------
  function planCard(p, buyUrl) {
    const price = Number(p.price_inr), mrp = Number(p.mrp_inr || 0);
    const save = mrp > price ? Math.round(100 - (price * 100) / mrp) : 0;
    const local = p.kind === "local";
    let unit, perks;
    if (local) {
      unit = p.validity_days >= 300 ? `₹${Math.round(price / 12)}/month, billed yearly` : "per month";
      perks = ["No daily limit — unlimited projects", "All workflows & editors", `${p.validity_days} days · 1 computer`];
    } else if (+p.unlimited) {
      unit = "Unlimited Smart AI weddings";
      perks = ["Unlimited Smart AI shot review", "AI music & voiceover", "Smart AI Assistant", "Unlimited editing · 1 year"];
    } else {
      unit = `₹${Math.round(price / Math.max(1, p.credits))} per wedding`;
      perks = [`${p.credits} Smart AI weddings`, "AI music & voiceover", "Smart AI Assistant", `Unlimited editing · ${p.validity_days} days`];
    }
    const card = document.createElement("div");
    card.className = "plan card" + (p.badge ? " popular" : "");
    const tag = p.badge || (save ? `Save ${save}%` : "");
    if (tag) { const t = document.createElement("span"); t.className = "plan-tag"; t.textContent = tag; card.appendChild(t); }
    const h = document.createElement("h3"); h.textContent = p.name; card.appendChild(h);
    const pr = document.createElement("div"); pr.className = "price"; pr.textContent = `₹${price.toLocaleString("en-IN")}`;
    if (save) { const st = document.createElement("s"); st.textContent = `₹${mrp.toLocaleString("en-IN")}`; pr.appendChild(st); }
    card.appendChild(pr);
    const per = document.createElement("div"); per.className = "per"; per.textContent = unit + (save && p.badge ? ` · save ${save}%` : ""); card.appendChild(per);
    const ul = document.createElement("ul"); ul.className = "perks";
    perks.forEach((x) => { const li = document.createElement("li"); li.textContent = x; ul.appendChild(li); });
    card.appendChild(ul);
    const current = license.is_premium && license.plan_name === p.name;
    const b = document.createElement("button");
    b.className = "btn btn-block " + (p.badge ? "btn-gold" : "btn-primary");
    b.textContent = current ? "Renew" : "Buy now";
    b.addEventListener("click", () => openUrl(`${buyUrl}?plan=${p.id}`));
    card.appendChild(b);
    return card;
  }

  function showPriceGroup(g) {
    document.querySelectorAll("#price-switch button").forEach((b) => b.classList.toggle("active", b.dataset.group === g));
    $("group-local").hidden = g !== "local";
    $("group-ai").hidden = g !== "ai";
  }
  document.querySelectorAll("#price-switch button").forEach((b) => b.addEventListener("click", () => showPriceGroup(b.dataset.group)));

  async function loadPlans() {
    const localBox = $("plans-local"), aiBox = $("plans-ai"), note = $("plans-note");
    let data;
    try { data = await api("/api/plans"); } catch (e) { data = { success: false, plans: [] }; }
    const buyUrl = data.buy_url || license.buy_url || "https://license.aivideoflow.in/index.php/buy";
    localBox.querySelectorAll(".plan:not(.free-plan)").forEach((c) => c.remove());
    aiBox.innerHTML = "";
    const freeBtn = localBox.querySelector(".free-plan button");
    freeBtn.textContent = license.is_premium ? "Free plan" : "Your current plan";
    if (!data.success || !data.plans.length) {
      aiBox.innerHTML = '<div class="muted">Plans could not be loaded. Check your internet connection.</div>';
      note.textContent = "";
      return;
    }
    data.plans.forEach((p) => (p.kind === "local" ? localBox : aiBox).appendChild(planCard(p, buyUrl)));
    note.textContent = data.payments_enabled ? "After paying, paste the license key in My Profile → License and press Activate."
      : "Online payment is opening soon — contact us on WhatsApp to buy a plan.";
  }

  // ------------------------------------------------------------------
  // AI Studio
  // ------------------------------------------------------------------
  const OUTPUTS = {
    wedding: [["teaser", "01 Teaser — 60 s"], ["highlight", "02 Cinematic Highlight — about 4 min"], ["full_film", "03 Full Wedding Film — real-time order · 2-3 cameras: one track per camera, synced"],
      ["reel", "04 Instagram Reel — 30 s, 9:16 · faces kept in frame", false]],
    reels: [["teaser", "Instagram Reel — 45 s, 9:16"], ["highlight", "Shorts Teaser — 30 s, 9:16"]],
    youtube: [["highlight", "Main edit — about 6 min"], ["full_film", "Shorts highlights — 60 s, 9:16"]],
    music_video: [["highlight", "Music video cut — about 3 min, on the beat"], ["full_film", "Mood montage — 60 s"]],
    podcast: [["clean", "01 Clean edit — silences and dead air removed"], ["shorts", "3 vertical shorts — the liveliest 45 s moments, 9:16"]],
    tutorial: [["clean", "01 Clean edit — pauses and dead air removed"], ["chapters", "YouTube chapters file + chapter markers"]],
    custom: [["highlight", "01 Voiceover Motion Graphics (Full Audio Sync)"], ["teaser", "02 Snappy Short Ad (30s)"]],
  };
  const LONG_MODES = ["podcast", "tutorial"];
  let cutLevel = store.get("avf.cut") || "normal";
  let mode = START_MODE || store.get("avf.mode") || "wedding";
  let nle = store.get("avf.nle") || "resolve";
  let loadedFolder = null;
  const consoleBox = $("console");

  function renderOutputs() {
    $("outputs").innerHTML = "";
    OUTPUTS[mode].forEach(([key, label, on = true]) => {
      const l = document.createElement("label");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = on;
      cb.value = key;
      l.append(cb, document.createTextNode(label));
      $("outputs").appendChild(l);
    });
  }

  function setMode(m) {
    mode = OUTPUTS[m] ? m : "wedding";
    store.set("avf.mode", mode);
    document.querySelectorAll(".mode").forEach((b) => b.classList.toggle("active", b.dataset.mode === mode));
    const long = LONG_MODES.includes(mode);
    document.querySelectorAll(".short-only").forEach((el) => el.hidden = long);
    document.querySelectorAll(".long-only").forEach((el) => el.hidden = !long);
    $("lbl-folder").textContent = long ? "Folder with the long recording(s)" : "Raw footage folder";
    $("step2-title").textContent = long ? "Recording" : "Footage & music";
    $("in-folder").placeholder = long ? "/Volumes/Drive/Podcast_Episode_12" : "/Volumes/Drive/Wedding_Rohit_Priya";
    if (!loadedFolder) $("folder-info").textContent = long
      ? "Put the full podcast / class recording here. Several files are joined in name order."
      : "Choose the folder with your raw clips (subfolders are included).";
    $("mode-hint").textContent = {
      wedding: "2-3 cameras are lined up by shoot time (timecode, camera clock, flashes) — one track per camera.",
      reels: "Cuts follow the beat of your song.",
      youtube: "Cuts follow the beat of your song. 2-3 cameras are synced by their audio (03_YouTube_Multicam_Synced).",
      music_video: "Cuts follow the beat. Takes shot to playback are placed in the song by their audio (03_Music_Video_Synced_Takes).",
      podcast: "2-3 cameras are synced by their audio and cut at the same moments, one track per camera.",
      tutorial: "2-3 cameras are synced by their audio and cut at the same moments, one track per camera.",
      custom: "Photos, PSD layers & graphics are cut and animated directly to your voiceover speech, pauses and audio rhythm.",
    }[mode] || "";
    renderOutputs();
    if ($("same-day-row")) $("same-day-row").hidden = mode !== "wedding";
  }
  document.querySelectorAll(".mode").forEach((b) => b.addEventListener("click", () => setMode(b.dataset.mode)));
  setMode(mode);

  function setCut(v) {
    cutLevel = v === "tight" ? "tight" : "normal";
    store.set("avf.cut", cutLevel);
    document.querySelectorAll("#cut-level button").forEach((b) => b.classList.toggle("active", b.dataset.cut === cutLevel));
  }
  document.querySelectorAll("#cut-level button").forEach((b) => b.addEventListener("click", () => setCut(b.dataset.cut)));
  setCut(cutLevel);

  function setNle(v) {
    nle = v;
    store.set("avf.nle", v);
    document.querySelectorAll("#nle button").forEach((b) => b.classList.toggle("active", b.dataset.nle === v));
  }
  document.querySelectorAll("#nle button").forEach((b) => b.addEventListener("click", () => setNle(b.dataset.nle)));
  let deliver = ["editor", "video", "both"].includes(store.get("avf.deliver")) ? store.get("avf.deliver") : "editor";
  function setDeliver(v) {
    deliver = v;
    store.set("avf.deliver", v);
    document.querySelectorAll("#deliver button").forEach((b) => b.classList.toggle("active", b.dataset.deliver === v));
    $("nle").hidden = $("nle-label").hidden = v === "video";
    $("deliver-hint").textContent = v === "editor" ? ""
      : "Cuts, transitions, colour aur music ke saath taiyaar MP4 'Final Videos' folder me milega (Full Film ko chhod kar).";
  }
  document.querySelectorAll("#deliver button").forEach((b) => b.addEventListener("click", () => setDeliver(b.dataset.deliver)));
  setDeliver(deliver);
  const nleChosen = !!store.get("avf.nle");
  setNle(nle);
  if (!nleChosen) store.set("avf.nle", "");
  // Until the editor picks one, follow what is on this computer: the editing program that is open, else installed.
  window.avfAutoNle = (data) => {
    if (store.get("avf.nle")) return;
    const r = data.resolve || {}, p = data.premiere || {}, e = data.edius || {};
    const pick = r.resolve_running ? "resolve" : p.running ? "premiere" : e.running ? "edius"
      : p.installed && !e.installed ? "premiere" : e.installed && !p.installed ? "edius" : "";
    if (pick && pick !== nle) { setNle(pick); store.set("avf.nle", ""); }
  };

  async function browseInto(input, kind, prompt) {
    const r = await api("/api/browse", { kind, prompt });
    if (r.path) { input.value = r.path; return r.path; }
    if (r.error) alert(r.error);
    return null;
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
    let desc = `✓ ${totalMedia} media files (${r.video_count || 0} videos`;
    if (r.image_count) desc += `, ${r.image_count} graphics/images${r.psd_count ? ` inc. ${r.psd_count} PSD` : ""}`;
    desc += `) · ${r.total_gb} GB${r.audio_count ? ` · ${r.audio_count} audios` : ""}`;
    info.textContent = desc;
    loadedFolder = r.folder;
    return true;
  }

  $("in-folder").value = store.get("avf.folder");
  $("in-audio").value = store.get("avf.audio");
  $("in-ref").value = store.get("avf.ref");
  if ($("in-folder").value) loadFolder();

  $("btn-browse-folder").addEventListener("click", async () => {
    if (await browseInto($("in-folder"), "folder", "Select your raw footage folder")) loadFolder();
  });
  $("btn-load-folder").addEventListener("click", loadFolder);
  $("btn-clear-folder").addEventListener("click", () => {
    $("in-folder").value = "";
    store.set("avf.folder", "");
    loadedFolder = null;
    const info = $("folder-info");
    info.className = "hint";
    info.textContent = LONG_MODES.includes(mode)
      ? "Put the full podcast / class recording here. Several files are joined in name order."
      : "Choose the folder with your raw clips (subfolders are included).";
  });
  $("in-folder").addEventListener("keydown", (e) => { if (e.key === "Enter") loadFolder(); });
  $("btn-browse-audio").addEventListener("click", () => browseInto($("in-audio"), "audio", "Select the song"));
  $("btn-clear-audio").addEventListener("click", () => {
    $("in-audio").value = "";
    store.set("avf.audio", "");
  });
  $("btn-browse-ref").addEventListener("click", () => browseInto($("in-ref"), "video", "Select a reference video"));
  $("btn-clear-ref").addEventListener("click", () => {
    $("in-ref").value = "";
    store.set("avf.ref", "");
  });

  $("btn-run").addEventListener("click", async () => {
    if (!loadedFolder || loadedFolder !== $("in-folder").value.trim()) {
      if (!(await loadFolder())) return;
    }
    const formats = [...$("outputs").querySelectorAll("input:checked")].map((c) => c.value);
    if (!formats.length) return alert("Tick at least one timeline.");
    const audio = $("in-audio").value.trim();
    const ref = $("in-ref").value.trim();
    store.set("avf.audio", audio);
    store.set("avf.ref", ref);

    const btn = $("btn-run");
    const prog = $("progress");
    btn.disabled = true;
    btn.innerHTML = `<span class="btn-icon">⚡</span><span class="btn-text">Working…</span>`;
    prog.classList.add("active");
    resetLiveProgress();
    updateLiveProgress(5, "Scanning media clips…");
    consoleBox.innerHTML = "";
    try {
      const started = await api("/api/run-wedding", {
        folder: loadedFolder, audio, formats, target_nle: nle, mode, ref_video: ref, deliver,
        instructions: $("in-notes").value.trim(),
        tier: $("chk-ai-review").checked && !LONG_MODES.includes(mode) ? "premium" : "free",
        ai_music: $("chk-ai-review").checked && $("chk-ai-music").checked,
        voiceover: $("chk-ai-review").checked && $("chk-ai-voice").checked ? ($("in-voice").value.trim() || "auto") : "",
        cut_level: cutLevel,
        same_day: mode === "wedding" && $("chk-same-day") ? $("chk-same-day").checked : false,
      });
      if (!started.success) {
        log(consoleBox, started.error, "warning");
        updateLiveProgress(0, "Stopped: " + started.error);
        if (started.limit && confirm(started.error + "\n\nOpen the plans now?")) go("pricing");
        return;
      }
      const job_id = started.job_id;
      const job = await pollJob(
        job_id,
        (l) => log(consoleBox, l.msg, l.level, l.t),
        (p, msg) => updateLiveProgress(p, msg)
      );
      if (job.status === "error") {
        log(consoleBox, "Stopped: " + (job.error || "unknown error"), "error");
        updateLiveProgress(job.progress || 0, "Error: " + (job.error || "Stopped"));
      } else {
        const vids = (job.result && job.result.final_videos) || [];
        const where = nle === "resolve" ? "DaVinci Resolve" : nle === "both" ? "all editors" : nle === "premiere" ? "Premiere Pro" : "EDIUS";
        updateLiveProgress(100, deliver === "video"
          ? (vids.length ? `✨ ${vids.length} final video taiyaar!` : "Video nahi ban saka — log dekhiye")
          : "✨ Timelines Ready! Loaded in " + where + (vids.length ? ` · ${vids.length} final video bhi taiyaar` : ""));
        if (vids.length && job.result.final_video_dir) api("/api/open-folder", { path: job.result.final_video_dir });
      }
      fetchStatus();
      fetchLicense();
      loadLastPlan();
    } catch (e) {
      log(consoleBox, e.message, "error");
      updateLiveProgress(0, "Error: " + e.message);
    } finally {
      btn.disabled = false;
      btn.innerHTML = `<span class="btn-icon">⚡</span><span class="btn-text">Build timelines</span>`;
    }
  });

  if ($("btn-clear-log")) {
    $("btn-clear-log").addEventListener("click", () => {
      consoleBox.innerHTML = '<div class="line muted">Ready. Load a footage folder to begin.</div>';
    });
  }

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
  document.querySelectorAll(".prompt-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.dataset.prompt;
      const notes = $("in-notes");
      if (!notes.value.trim()) {
        notes.value = p;
      } else {
        notes.value = notes.value.trim() + " | " + p;
      }
      $("chk-ai-review").checked = true;
      syncAiAudio();
    });
  });

  document.querySelectorAll(".reedit-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const p = btn.dataset.prompt;
      const rNotes = $("in-reedit-prompt");
      if (!rNotes.value.trim()) {
        rNotes.value = p;
      } else {
        rNotes.value = rNotes.value.trim() + " | " + p;
      }
    });
  });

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
        sel.innerHTML = '<option value="all">All Timelines (Teaser + Highlight + Full Film)</option>';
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
        if (!confirm("Anumati hatane par is project ka saara face data delete ho jayega. Continue?")) { e.target.checked = true; return; }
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
      if (!confirm("Is project ke saare chehre, photos aur naam delete kar dein?")) return;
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
      if (!prompt && !refVideo) return alert("Re-edit prompt ya reference video provide kijiye (jaise: 'Teaser ko 30s me tighter cut karo, Bride entry ko pehle lao' ya reference video choose karein)");
      const timeline = $("reedit-timeline-select").value;
      const prog = $("progress");
      btnReedit.disabled = true;
      btnReedit.textContent = "Re-Editing Timeline…";
      prog.classList.add("active");
      resetLiveProgress();
      updateLiveProgress(10, "Analyzing timeline clips for re-edit…");
      consoleBox.innerHTML = "";
      log(consoleBox, `Starting Smart AI Re-Edit: "${prompt || 'Match Reference Look & Pace'}"...`, "info");

      try {
        const res = await api("/api/re-edit-timeline", { prompt, timeline, target_nle: nle, ref_video: refVideo });
        if (!res.success) {
          log(consoleBox, res.error || "Re-Edit could not be started.", "error");
          updateLiveProgress(0, "Error: " + (res.error || "Failed"));
          return;
        }
        const job = await pollJob(
          res.job_id,
          (l) => log(consoleBox, l.msg, l.level, l.t),
          (p, msg) => updateLiveProgress(p, msg)
        );
        if (job.status === "error") {
          log(consoleBox, "Re-Edit stopped: " + (job.error || "unknown error"), "error");
          updateLiveProgress(job.progress || 0, "Error: " + (job.error || "Stopped"));
        } else {
          log(consoleBox, "✨ Smart AI Re-Edit applied successfully!", "info");
          updateLiveProgress(100, "✨ Re-Edit Applied in Timeline!");
        }
        loadLastPlan();
        fetchStatus();
      } catch (e) {
        log(consoleBox, e.message, "error");
        updateLiveProgress(0, "Error: " + e.message);
      } finally {
        btnReedit.disabled = false;
        btnReedit.textContent = "🪄 Apply Smart AI Re-Edit";
      }
    });
  }

  // ------------------------------------------------------------------
  // AI Assistant
  // ------------------------------------------------------------------
  const chatLog = $("chat-log");
  function addMsg(text, cls) {
    const d = document.createElement("div");
    d.className = `msg ${cls}`;
    d.textContent = text;
    chatLog.appendChild(d);
    chatLog.scrollTop = chatLog.scrollHeight;
    return d;
  }

  async function sendChat(text) {
    text = text.trim();
    if (!text) return;
    $("chat-text").value = "";
    addMsg(text, "user");
    $("chat-send").disabled = true;
    const thinking = addMsg("Thinking…", "tool");
    try {
      const r = await api("/api/assistant/send", { text });
      if (!r.success) throw new Error(r.error);
      const job = await pollJob(r.job_id, (l) => addMsg("⚙ " + l.msg, "tool"));
      thinking.remove();
      if (job.status === "error") addMsg(job.error || "Something went wrong.", "err");
      else addMsg(job.result.reply, "bot");
      fetchStatus();
    } catch (e) {
      thinking.remove();
      addMsg(e.message, "err");
    } finally {
      $("chat-send").disabled = false;
      $("chat-text").focus();
    }
  }

  // Attach a song / image / reference video: its path goes into the message, Smart AI opens it with its tools
  $("chat-attach").addEventListener("click", async () => {
    const r = await api("/api/browse", { kind: "file", prompt: "Gaana, image ya reference video chuniye" });
    if (!r || !r.path) return;
    const box = $("chat-text");
    box.value = (box.value.trim() ? box.value.trim() + " " : "") + `"${r.path}" `;
    box.focus();
  });

  $("chat-form").addEventListener("submit", (e) => { e.preventDefault(); sendChat($("chat-text").value); });
  $("chat-text").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendChat($("chat-text").value); }
  });
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", () => sendChat(c.textContent)));
  $("chat-reset").addEventListener("click", async () => {
    await api("/api/assistant/reset", {});
    chatLog.innerHTML = "";
    addMsg("New conversation. Kya karna hai?", "bot");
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
      $("home-tool-count").textContent = `${tools.length} tools`;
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
      const items = [["App", `v1.1.27 · ${env.os}`], ["Python", env.python], ["Output folder", env.output_dir]];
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
  // AI music / voiceover ride on Smart AI: shown when Smart AI is switched on
  function syncAiAudio() {
    $("ai-audio").hidden = !$("chk-ai-review").checked;
    $("in-voice").hidden = !$("chk-ai-voice").checked;
  }
  $("chk-ai-voice").addEventListener("change", syncAiAudio);

  // Smart AI Premium Modal & Upsell handling
  function showSmartAiModal() {
    const modal = $("smart-ai-modal");
    if (modal) modal.hidden = false;
  }
  function hideSmartAiModal() {
    const modal = $("smart-ai-modal");
    if (modal) modal.hidden = true;
  }

  const reviewEl = $("chk-ai-review");
  reviewEl.addEventListener("change", () => {
    syncAiAudio();
    const banner = $("smart-ai-locked-banner");
    if (reviewEl.checked && (!license || !license.has_credits)) {
      if (banner) banner.hidden = false;
    } else {
      if (banner) banner.hidden = true;
    }
  });

  const btnCloseModal = $("btn-close-smart-ai-modal");
  if (btnCloseModal) btnCloseModal.addEventListener("click", hideSmartAiModal);

  const btnModalFree = $("btn-modal-free");
  if (btnModalFree) btnModalFree.addEventListener("click", hideSmartAiModal);

  const btnModalUpgrade = $("btn-modal-upgrade");
  if (btnModalUpgrade) {
    btnModalUpgrade.addEventListener("click", () => {
      hideSmartAiModal();
      go("pricing");
    });
  }

  const btnInlineUpgrade = $("btn-inline-upgrade");
  if (btnInlineUpgrade) {
    btnInlineUpgrade.addEventListener("click", () => {
      go("pricing");
    });
  }

  const modalOverlay = $("smart-ai-modal");
  if (modalOverlay) {
    modalOverlay.addEventListener("click", (e) => {
      if (e.target === modalOverlay) hideSmartAiModal();
    });
  }

  // "New version available" banner (version set in the admin portal, else the latest GitHub release).
  // Standalone builds download the installer in the background and offer "Restart & Update".
  let updatePoll = null;
  async function checkUpdate() {
    try {
      const u = await api("/api/update");
      if (!u.available) return;
      let hidden = "";
      try { hidden = localStorage.getItem("avf-update-hidden") || ""; } catch (e) { /* storage off */ }
      if (hidden === u.latest) return;
      const btn = $("update-get");
      $("update-text").textContent = `v${u.latest} is ready (you have v${u.current})` + (u.notes ? ` · ${u.notes}` : "") + ".";
      btn.textContent = "Download";
      btn.disabled = false;
      btn.onclick = () => openUrl(u.url);
      $("update-close").onclick = () => {
        $("update-bar").hidden = true;
        try { localStorage.setItem("avf-update-hidden", u.latest); } catch (e) { /* storage off */ }
      };
      $("update-bar").hidden = false;
      if (u.auto && !updatePoll) {
        await api("/api/update/download", {});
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
  syncAiAudio();
  checkUpdate();
  setInterval(checkUpdate, 6 * 3600 * 1000);
  fetchStatus();
  fetchLicense();
  loadTools();
  loadLastPlan();
  setInterval(fetchStatus, 6000);
  setInterval(fetchLicense, 60000);
})();

// Same-Day mode (wedding): remembered per computer
(function () {
  const cb = document.getElementById("chk-same-day");
  if (!cb) return;
  try { cb.checked = localStorage.getItem("avf.sameDay") === "1"; } catch (e) { /* ignore */ }
  cb.addEventListener("change", () => { try { localStorage.setItem("avf.sameDay", cb.checked ? "1" : "0"); } catch (e) { /* ignore */ } });
})();

// Smart AI · Advanced: allow the agent to write and run its own code (off by default)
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

// AI Studio: the 4 steps open and close; a closed step shows a one-line summary of its choices
(function () {
  const steps = [...document.querySelectorAll("#pane-studio .step")];
  if (!steps.length) return;
  const KEY = "avf.steps";
  let open = { 1: false, 2: true, 3: false, 4: false };
  try { open = Object.assign(open, JSON.parse(localStorage.getItem(KEY) || "{}")); } catch (e) { /* ignore */ }
  const val = (id) => ((document.getElementById(id) || {}).value || "").trim();
  const base = (p) => p.replace(/[\\/]+$/, "").split(/[\\/]/).pop();
  const summaries = {
    1: () => { const m = document.querySelector(".mode.active b"); return m ? m.textContent.trim() : ""; },
    2: () => {
      const f = val("in-folder");
      return (f ? "📁 " + base(f) : "No footage yet") + (val("in-audio") ? " · 🎵 song" : "") + (val("in-ref") ? " · 🎯 reference" : "");
    },
    3: () => {
      const n = document.querySelectorAll("#outputs input:checked").length;
      const ed = document.querySelector("#nle button.active span");
      const sd = document.getElementById("chk-same-day");
      const dv = (document.querySelector("#deliver button.active") || { dataset: {} }).dataset.deliver;
      const to = dv === "video" ? "final video (MP4)" : (ed ? ed.textContent : "") + (dv === "both" ? " + final video" : "");
      return `${n} timeline${n === 1 ? "" : "s"} → ${to}` + (sd && sd.checked && !sd.closest("[hidden]") ? " · ⚡ Same-Day" : "");
    },
    4: () => {
      const on = (document.getElementById("chk-ai-review") || {}).checked;
      return (on ? "✨ Smart AI on" : "Smart AI off") + (val("in-notes") ? " · prompt" : "");
    },
  };
  steps.forEach((step, i) => {
    const n = i + 1;
    const title = step.querySelector(".step-title");
    if (!title) return;
    const body = document.createElement("div");
    body.className = "step-body";
    while (title.nextSibling) body.appendChild(title.nextSibling);
    step.appendChild(body);
    const sum = document.createElement("span");
    sum.className = "step-sum";
    const pill = title.querySelector(".step-pill");
    title.insertBefore(sum, pill || null);
    const chev = document.createElement("span");
    chev.className = "step-chev";
    chev.textContent = "▾";
    title.appendChild(chev);
    title.classList.add("collapsible");
    title.setAttribute("role", "button");
    title.tabIndex = 0;
    const set = (on) => {
      step.classList.toggle("open", on);
      title.setAttribute("aria-expanded", on ? "true" : "false");
      open[n] = on;
      try { localStorage.setItem(KEY, JSON.stringify(open)); } catch (e) { /* ignore */ }
    };
    title.addEventListener("click", () => set(!step.classList.contains("open")));
    title.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); set(!step.classList.contains("open")); } });
    step.dataset.n = n;
    set(!!open[n]);
  });
  const refresh = () => steps.forEach((step) => {
    const f = summaries[step.dataset.n];
    const el = step.querySelector(".step-sum");
    if (f && el) el.textContent = f();
  });
  const pane = document.getElementById("pane-studio");
  ["input", "change", "click"].forEach((ev) => pane.addEventListener(ev, () => setTimeout(refresh, 0)));
  setTimeout(refresh, 300);
  setInterval(refresh, 2000);   // folder / song filled in by Browse or a restored session
})();

// Smart AI Re-Edit card: closed by default (one-line header), opens on click; state remembered
(function () {
  const card = document.getElementById("reedit-card");
  const head = document.getElementById("reedit-toggle");
  if (!card || !head) return;
  let on = false;
  try { on = localStorage.getItem("avf.reedit.open") === "1"; } catch (e) { /* ignore */ }
  const set = (v) => {
    on = v;
    card.classList.toggle("open", v);
    head.setAttribute("aria-expanded", v ? "true" : "false");
    try { localStorage.setItem("avf.reedit.open", v ? "1" : "0"); } catch (e) { /* ignore */ }
  };
  head.addEventListener("click", () => set(!on));
  head.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); set(!on); } });
  set(on);
})();
