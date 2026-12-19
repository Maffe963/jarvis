// The Chat view: your conversations, one thread each with Jarvis and with every agent, as chat bubbles, with
// screenshots, files and approvals right in the thread; and the "needs you" bar at the top of the side panel.
// It's drawn from the same events as the activity feed (window.jarvisLog / "jarvis-event"); the footer's box sends
// to whichever conversation is open here.
(() => {
  const USER_IDS = ["user", "jarvis", "the user"];
  const list = document.getElementById("chat-threads"), head = document.getElementById("chat-head");
  const log = document.getElementById("chat-log"), inbox = document.getElementById("inbox");
  const aside = document.querySelector("aside");
  const threads = { jarvis: [] };           // thread id ("jarvis" or an agent's id) -> items
  const approvals = {};                     // approval id -> item, to mark it answered
  let current = "jarvis", typing = false, problems = [];
  let lastSeen = {};
  try { lastSeen = JSON.parse(localStorage.getItem("jarvis-chat-seen") || "{}"); } catch (e) {}
  try { current = localStorage.getItem("jarvis-chat-thread") || "jarvis"; } catch (e) {}

  const shotUrl = n => `/shot?name=${encodeURIComponent(n)}&token=${encodeURIComponent(TOKEN)}`;
  const fileUrl = n => `/sent?name=${encodeURIComponent(n)}&token=${encodeURIComponent(TOKEN)}`;
  const nameOfThread = id => id === "jarvis" ? (T.words?.jarvis || "J.A.R.V.I.S.") : (agents[id]?.info.name || names[id] || "Agent");
  const chatOpen = () => aside.classList.contains("chat");
  const add = (id, item) => { (threads[id] = threads[id] || []).push(item); return item; };
  const unread = id => (threads[id] || []).filter(i => i.from !== "you" && i.time > (lastSeen[id] || 0)).length;

  // ---------- events into threads ----------
  const taken = new Set();   // event ids already in a thread (the saved history and the live feed overlap)
  const known = id => agents[id] || names[id];
  const names = {};          // agent id -> name, for agents no longer on the team
  function take(e, live) {
    if (e.id !== undefined) { if (taken.has(String(e.id))) return; taken.add(String(e.id)); }
    const time = e.time || Date.now() / 1000;
    const who = String(e.agent || e.sender || "");
    if (e.agent_name && who) names[who] = e.agent_name;
    if (e.type === "agent" && e.name) names[e.agent] = e.name;
    switch (e.type) {
      case "agent": threads[e.agent] = threads[e.agent] || []; break;
      case "jarvis":
        if (e.direction === "in") add("jarvis", { from: "you", text: e.text, time, via: e.via });
        else { add("jarvis", { from: "jarvis", text: e.text, time, image: e.image, file: e.file, label: e.file_label }); typing = false; }
        break;
      case "message": {
        const from = String(e.sender || ""), to = String(e.to || "");
        if (known(from) && USER_IDS.includes(to)) {
          add(from, { from: "agent", text: e.text, time, ask: to === "user" });
          // what's for you (an answer, a specialist's report, a question) also lands in Jarvis's chat, so it's all in
          // one place; a task agent's step-by-step updates stay in its own chat
          if (to === "user" || e.kind !== "update" || e.asked || agents[from]?.info.kind === "standing" || !agents[from])
            add("jarvis", { from: "agent", agent: from, text: e.text, time, ask: to === "user" });
        }
        else if (USER_IDS.includes(from) && known(to)) add(to, { from: "you", text: e.text, time, via: e.via });
        else if (agents[from] && agents[to]) add(from, { from: "note", text: `→ ${agents[to].info.name}: ${e.text}`, time });
        break;
      }
      case "result":
        if (known(e.agent)) {
          add(e.agent, { from: "agent", text: e.text, time, result: true });
          add("jarvis", { from: "agent", agent: e.agent, text: e.text, time, result: true });
        }
        break;
      case "chart":   // an agent showed a chart (an equity curve, spending by category): in its chat and Jarvis's
        if (known(e.agent)) {
          const text = (e.kind === "bar" ? "📊 " : "📈 ") + (e.title || "Chart");
          add(e.agent, { from: "agent", text, chart: e, time });
          add("jarvis", { from: "agent", agent: e.agent, text, chart: e, time });
        }
        break;
      case "status":
        if (agents[e.agent] && ["failed", "needs you"].includes(e.status))
          add(e.agent, { from: "note", text: `${T.statusWord ? T.statusWord(e.status) : e.status}${e.note ? ": " + e.note : ""}`, time });
        break;
      case "approval":
        approvals[e.approval] = add(e.agent && agents[e.agent] ? e.agent : "jarvis",
          { from: "approval", text: e.question, who: e.who, why: e.why, time, approval: e.approval,
            // from the saved history and long unanswered: it has timed out by now
            answer: !live && Date.now() / 1000 - time > 3 * 3600 ? "⌛ No answer (timed out)" : undefined });
        break;
      case "approval_done":
        if (approvals[e.approval]) approvals[e.approval].answer = e.approved ? "✅ Yes" : "❌ No";
        break;
      default: return;
    }
    if (live) { draw(); bar(); alertFor(e); }
  }

  // ---------- notifications and reading aloud ----------
  function alertFor(e) {
    let title = "", body = "", thread = "jarvis";
    if (e.type === "jarvis" && e.direction === "out") {
      title = nameOfThread("jarvis"); body = e.text;
      if ((prefs.speak || speakNext) && !document.hidden) say(e.text);
      speakNext = false;
    } else if (e.type === "message" && agents[e.sender] && USER_IDS.includes(e.to)) {
      title = agents[e.sender].info.name + (e.to === "user" ? " asks" : ""); body = e.text; thread = e.sender;
    } else if (e.type === "result" && agents[e.agent]) {
      title = `${agents[e.agent].info.name} finished`; body = e.text; thread = e.agent;
    } else if (e.type === "approval") {
      title = `🔐 ${e.who} wants your OK`; body = e.question; thread = e.agent && agents[e.agent] ? e.agent : "jarvis";
    } else return;
    if (!prefs.notify || !("Notification" in window) || Notification.permission !== "granted") return;
    if (!document.hidden && chatOpen() && current === thread) return;   // you're looking at it
    const text = String(body || "").replace(/\s+/g, " ").slice(0, 180);
    const show = reg => reg ? reg.showNotification(title, { body: text, tag: thread, icon: `/icon.png?token=${encodeURIComponent(TOKEN)}&size=192` })
      : new Notification(title, { body: text, tag: thread });
    navigator.serviceWorker?.getRegistration().then(show, () => show(null)) ?? show(null);
  }
  function say(text) {
    if (!("speechSynthesis" in window)) return;
    const plain = String(text).replace(/https?:\/\/\S+/g, "").replace(/[\u{1F000}-\u{1FFFF}\u{2600}-\u{27BF}\uFE0F\u20E3]/gu, "").slice(0, 600);
    speechSynthesis.cancel(); speechSynthesis.speak(new SpeechSynthesisUtterance(plain));
  }

  // ---------- drawing ----------
  function bubble(i) {
    const t = new Date(i.time * 1000).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    if (i.from === "note") return `<div class="c-note">${feedHtml(i.text)}</div>`;
    if (i.from === "approval") {
      const buttons = i.answer ? `<div class="c-answer">${i.answer}</div>`
        : `<div class="c-buttons"><button class="good" data-yes="${esc(i.approval)}">Yes</button><button class="danger" data-no="${esc(i.approval)}">No</button></div>`;
      return `<div class="c-msg c-approval"><div class="c-meta">🔐 ${esc(i.who || "")} asks · ${t}</div>${feedHtml(i.text)}` +
             `${i.why ? `<div class="c-why">${esc(i.why)}</div>` : ""}${buttons}</div>`;
    }
    const mine = i.from === "you";
    let extra = "";
    if (i.image) extra += `<a href="${shotUrl(i.image)}" target="_blank" rel="noopener"><img class="shot" loading="lazy" alt="Screenshot" src="${shotUrl(i.image)}"></a>`;
    if (i.file) extra += `<a class="sent-file" href="${fileUrl(i.file)}">⬇ Download ${esc(i.label || "file")}</a>`;
    if (i.chart) extra += `<div class="chart-box">${chartSvg(i.chart)}</div>`;
    const via = i.via ? ` · ${esc(VIA[i.via] || i.via)}` : "";
    const who = i.agent && current !== i.agent   // an agent's message shown in Jarvis's chat: whose it is, a tap opens its chat
      ? `<a href="#" class="c-who" data-open="${esc(i.agent)}">🤖 ${esc(agents[i.agent]?.info.name || names[i.agent] || "Agent")}${i.result ? " finished" : i.ask ? " asks" : ""}</a> · ` : "";
    return `<div class="c-msg ${mine ? "c-mine" : ""}${i.ask ? " c-ask" : ""}${i.result ? " c-result" : ""}${who ? " c-agent" : ""}">` +
           `<div class="c-meta">${who}${!who && i.ask ? "❓ " : !who && i.result ? "✅ " : ""}${t}${via}</div>` +
           `<div class="c-text">${feedHtml(i.text, { agent: i.from === "agent" && !i.chart ? (i.agent || current) : "" })}</div>${extra}</div>`;
  }
  function drawList() {
    const ids = ["jarvis", ...Object.keys(threads).filter(id => id !== "jarvis" && agents[id])
      .sort((a, b) => (last(b) - last(a)))];
    list.innerHTML = ids.map(id => {
      const n = id === current ? 0 : unread(id), a = agents[id];
      const dot = a ? `<span class="who-dot" style="--c:${T.status[a.info.status] || "#888"}"></span>` : "";
      return `<button data-thread="${esc(id)}" class="${id === current ? "on" : ""}">${dot}${esc(nameOfThread(id))}${n ? `<span class="n">${n}</span>` : ""}</button>`;
    }).join("");
  }
  const last = id => { const t = threads[id] || []; return t.length ? t[t.length - 1].time : 0; };
  const prefs = { notify: false, speak: false };
  let speakNext = false;
  try { Object.assign(prefs, JSON.parse(localStorage.getItem("jarvis-chat-prefs") || "{}")); } catch (e) {}
  const savePrefs = () => { try { localStorage.setItem("jarvis-chat-prefs", JSON.stringify(prefs)); } catch (e) {} };
  function tools() {
    const on = (k) => prefs[k] ? "on" : "";
    return `<span class="c-tools"><button data-tool="search" title="Search everything">🔍</button>` +
      `<button data-tool="notify" class="${on("notify") && "Notification" in window && Notification.permission === "granted" ? "on" : ""}" title="Pop-up notifications when something needs you or an answer arrives">🔔</button>` +
      `<button data-tool="speak" class="${on("speak")}" title="Read Jarvis's replies aloud here">🔊</button></span>`;
  }
  function drawHead() {
    const a = agents[current];
    head.innerHTML = tools() + (a ? `<b>${esc(a.info.name)}</b> <span class="meta">${esc(a.info.role || "")}</span>` +
      `<div class="meta">${esc(T.statusWord ? T.statusWord(a.info.status) : a.info.status)}${a.activity ? " · " + esc(a.activity) : ""}</div>`
      : `<b>${esc(nameOfThread("jarvis"))}</b> <span class="meta">type or talk below, or /help for commands</span>`);
  }
  function draw() {
    if (!threads[current]) current = "jarvis";
    if (!chatOpen()) { drawList(); return; }
    if (searching) { drawList(); drawHead(); return; }   // search results stay until you go back
    const near = log.scrollHeight - log.scrollTop - log.clientHeight < 80;
    const items = threads[current] || [];
    log.innerHTML = (items.length ? items.slice(-200).map(bubble).join("") : `<div class="none">No messages yet.</div>`) +
      (current === "jarvis" && typing ? `<div class="c-msg c-typing"><span></span><span></span><span></span></div>` : "") +
      (agents[current] && ["working", "starting"].includes(agents[current].info.status)
        ? `<div class="c-note">⚙️ ${esc(agents[current].activity || "working")}…</div>` : "");
    if (near || log.dataset.thread !== current) log.scrollTop = log.scrollHeight;
    log.dataset.thread = current;
    lastSeen[current] = Date.now() / 1000;
    try { localStorage.setItem("jarvis-chat-seen", JSON.stringify(lastSeen)); } catch (e) {}
    drawList(); drawHead(); hint();
  }
  function hint() {   // the box at the bottom says who it's going to
    const box = document.getElementById("cmd"), agent = window.jarvisChatTarget();
    if (!box) return;
    if (!agent) { if (box.dataset.ph) { box.placeholder = box.dataset.ph; delete box.dataset.ph; } return; }
    if (!box.dataset.ph) box.dataset.ph = box.placeholder;
    box.placeholder = `Message ${agents[agent].info.name}…`;
  }
  function open(id) {
    searching = null;
    current = threads[id] || agents[id] ? id : "jarvis";
    threads[current] = threads[current] || [];
    try { localStorage.setItem("jarvis-chat-thread", current); } catch (e) {}
    if (!chatOpen()) window.jarvisShowView?.("chat");
    draw(); bar();
    document.getElementById("cmd")?.focus();
  }

  // ---------- the "needs you" bar ----------
  function bar() {
    const chips = [];
    const pending = Object.values(approvals).filter(i => !i.answer);
    if (pending.length) chips.push(`<button data-go="${esc(threadOf(pending[0]))}">🔐 ${pending.length} to approve</button>`);
    for (const a of Object.values(agents).filter(a => a.info.status === "needs you"))
      chips.push(`<button data-go="${esc(a.info.id)}">❓ ${esc(a.info.name)} needs you</button>`);
    for (const p of problems) chips.push(`<button data-problem="${esc(p.key)}" title="${esc(p.fix)}">⚠️ ${esc(p.what)}</button>`);
    const waiting = Object.keys(threads).filter(id => id !== current || !chatOpen()).map(id => [id, unread(id)]).filter(([, n]) => n);
    const total = waiting.reduce((s, [, n]) => s + n, 0);
    if (total) chips.push(`<button data-go="${esc(waiting.sort((a, b) => b[1] - a[1])[0][0])}">💬 ${total} new</button>`);
    inbox.hidden = !chips.length;
    inbox.innerHTML = chips.join("");
  }
  const threadOf = item => Object.keys(threads).find(id => threads[id].includes(item)) || "jarvis";
  async function checkProblems() {
    try {
      const r = await fetch(`/inbox?token=${encodeURIComponent(TOKEN)}`);
      problems = (await r.json()).problems || [];
      bar();
    } catch (e) {}
    setTimeout(checkProblems, 60e3);
  }

  // ---------- search ----------
  const searchForm = document.getElementById("chat-search"), searchBox = document.getElementById("chat-q");
  let searching = null;
  searchForm.addEventListener("submit", async ev => {
    ev.preventDefault();
    const q = searchBox.value.trim();
    if (q.length < 2) return;
    log.innerHTML = '<div class="none">Searching…</div>';
    try {
      const r = await fetch(`/search?q=${encodeURIComponent(q)}&token=${encodeURIComponent(TOKEN)}`);
      searching = { q, results: (await r.json()).results || [] };
    } catch (e) { searching = { q, results: [] }; }
    drawSearch();
  });
  function drawSearch() {
    const r = searching.results;
    log.innerHTML = `<div class="c-note">${r.length} result${r.length === 1 ? "" : "s"} for “${esc(searching.q)}” · <a href="#" data-close-search>back to the chat</a></div>` +
      r.map(x => `<div class="c-result-row"><div class="c-meta">${esc(x.kind)} · ${esc(x.title || "")}${x.when ? " · " + esc(String(x.when).slice(0, 16).replace("T", " ")) : ""}</div>` +
        `${esc(x.text).replace(/«/g, "<b>").replace(/»/g, "</b>")}</div>`).join("");
    log.scrollTop = 0;
  }

  // ---------- talking: record in the browser, transcribed on the PC ----------
  const mic = document.getElementById("mic");
  let recorder = null, chunks = [];
  mic?.addEventListener("click", async () => {
    if (recorder) { recorder.stop(); return; }
    if (!navigator.mediaDevices?.getUserMedia) { alert("This browser can't record here (it needs https or localhost)."); return; }
    let stream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch (e) { alert("The microphone isn't allowed for this page: allow it in the browser's site settings."); return; }
    chunks = [];
    recorder = new MediaRecorder(stream);
    recorder.ondataavailable = ev => ev.data.size && chunks.push(ev.data);
    recorder.onstop = async () => {
      stream.getTracks().forEach(t => t.stop());
      mic.classList.remove("rec"); recorder = null;
      const agent = window.jarvisChatTarget();
      const blob = new Blob(chunks, { type: chunks[0]?.type || "audio/webm" });
      if (!agent) { typing = true; draw(); }
      try {
        const r = await fetch(`/voice${agent ? `?agent=${encodeURIComponent(agent)}` : ""}`, {
          method: "POST", headers: { "Content-Type": blob.type, "X-Jarvis-Token": TOKEN }, body: blob });
        const d = await r.json();
        if (d.error) { typing = false; add(agent || "jarvis", { from: "note", text: "🎙 " + d.error, time: Date.now() / 1000 }); draw(); }
        else if (!agent) speakNext = true;   // you talked to him: his answer is read out loud
      } catch (e) { typing = false; draw(); }
    };
    recorder.start(); mic.classList.add("rec");
  });

  // ---------- clicks ----------
  head.addEventListener("click", async ev => {
    const b = ev.target.closest("[data-tool]"); if (!b) return;
    if (b.dataset.tool === "search") {
      searchForm.classList.toggle("open");
      if (searchForm.classList.contains("open")) searchBox.focus(); else { searching = null; draw(); }
    } else if (b.dataset.tool === "notify") {
      if (!("Notification" in window)) { alert("This browser doesn't do notifications."); return; }
      if (!prefs.notify && Notification.permission !== "granted") {
        if (await Notification.requestPermission() !== "granted") { alert("Notifications are blocked for this page in the browser's settings."); return; }
      }
      prefs.notify = !prefs.notify; savePrefs(); drawHead();
    } else if (b.dataset.tool === "speak") {
      prefs.speak = !prefs.speak; savePrefs(); if (!prefs.speak) speechSynthesis?.cancel(); drawHead();
    }
  });
  list.addEventListener("click", ev => { const b = ev.target.closest("[data-thread]"); if (b) open(b.dataset.thread); });
  log.addEventListener("click", ev => {
    if (ev.target.closest("[data-close-search]")) { ev.preventDefault(); searching = null; draw(); return; }
    const who = ev.target.closest("[data-open]");
    if (who) { ev.preventDefault(); open(who.dataset.open); return; }
    const yes = ev.target.closest("[data-yes]"), no = ev.target.closest("[data-no]");
    if (yes || no) {
      const id = (yes || no).dataset.yes || (yes || no).dataset.no;
      api("/approve", { approval: id, yes: !!yes });
      if (approvals[id]) approvals[id].answer = yes ? "✅ Yes" : "❌ No";
      draw(); bar();
    }
  });
  inbox.addEventListener("click", ev => {
    const go = ev.target.closest("[data-go]"), problem = ev.target.closest("[data-problem]");
    if (go) open(go.dataset.go);
    if (problem) {
      const p = problems.find(x => x.key === problem.dataset.problem);
      if (p) add("jarvis", { from: "jarvis", text: `⚠️ ${p.what}\n\nTo fix it: ${p.fix}`, time: Date.now() / 1000 });
      open("jarvis");
    }
  });

  // ---------- wiring ----------
  window.jarvisChatTarget = () => (chatOpen() && current !== "jarvis" && agents[current]) ? current : null;
  window.jarvisChatSent = (id) => { if (id === "jarvis") { typing = true; draw(); } };
  window.jarvisOpenChat = open;
  const history = () => { for (const e of window.jarvisChatHistory || []) take(e, false); draw(); bar(); };
  history();
  window.addEventListener("jarvis-history", history);
  for (const e of window.jarvisLog || []) take(e, false);
  window.addEventListener("jarvis-event", ev => take(ev.detail, true));
  window.addEventListener("jarvis-view", () => setTimeout(() => { draw(); bar(); hint(); }));
  setInterval(() => { if (chatOpen()) drawHead(); drawList(); }, 5000);   // agents' status and activity
  draw(); bar(); checkProblems();
})();
