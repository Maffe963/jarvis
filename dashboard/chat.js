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
  const nameOfThread = id => id === "jarvis" ? (T.words?.jarvis || "J.A.R.V.I.S.") : (agents[id]?.info.name || "Agent");
  const chatOpen = () => aside.classList.contains("chat");
  const add = (id, item) => { (threads[id] = threads[id] || []).push(item); return item; };
  const unread = id => (threads[id] || []).filter(i => i.from !== "you" && i.time > (lastSeen[id] || 0)).length;

  // ---------- events into threads ----------
  function take(e, live) {
    const time = e.time || Date.now() / 1000;
    switch (e.type) {
      case "agent": threads[e.agent] = threads[e.agent] || []; break;
      case "jarvis":
        if (e.direction === "in") add("jarvis", { from: "you", text: e.text, time, via: e.via });
        else { add("jarvis", { from: "jarvis", text: e.text, time, image: e.image, file: e.file, label: e.file_label }); typing = false; }
        break;
      case "message": {
        const from = String(e.sender || ""), to = String(e.to || "");
        if (agents[from] && USER_IDS.includes(to)) add(from, { from: "agent", text: e.text, time, ask: to === "user" });
        else if (USER_IDS.includes(from) && agents[to]) add(to, { from: "you", text: e.text, time, via: e.via });
        else if (agents[from] && agents[to]) add(from, { from: "note", text: `→ ${agents[to].info.name}: ${e.text}`, time });
        break;
      }
      case "result": if (agents[e.agent]) add(e.agent, { from: "agent", text: e.text, time, result: true }); break;
      case "status":
        if (agents[e.agent] && ["failed", "needs you"].includes(e.status))
          add(e.agent, { from: "note", text: `${T.statusWord ? T.statusWord(e.status) : e.status}${e.note ? ": " + e.note : ""}`, time });
        break;
      case "approval":
        approvals[e.approval] = add(e.agent && agents[e.agent] ? e.agent : "jarvis",
          { from: "approval", text: e.question, who: e.who, why: e.why, time, approval: e.approval });
        break;
      case "approval_done":
        if (approvals[e.approval]) approvals[e.approval].answer = e.approved ? "✅ Yes" : "❌ No";
        break;
      default: return;
    }
    if (live) { draw(); bar(); }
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
    const via = i.via ? ` · ${esc(VIA[i.via] || i.via)}` : "";
    return `<div class="c-msg ${mine ? "c-mine" : ""}${i.ask ? " c-ask" : ""}${i.result ? " c-result" : ""}">` +
           `<div class="c-meta">${i.ask ? "❓ " : i.result ? "✅ " : ""}${t}${via}</div><div class="c-text">${feedHtml(i.text)}</div>${extra}</div>`;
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
  function drawHead() {
    const a = agents[current];
    head.innerHTML = a ? `<b>${esc(a.info.name)}</b> <span class="meta">${esc(a.info.role || "")}</span>` +
      `<div class="meta">${esc(T.statusWord ? T.statusWord(a.info.status) : a.info.status)}${a.activity ? " · " + esc(a.activity) : ""}</div>`
      : `<b>${esc(nameOfThread("jarvis"))}</b> <span class="meta">type below, or /help for commands</span>`;
  }
  function draw() {
    if (!threads[current]) current = "jarvis";
    if (!chatOpen()) { drawList(); return; }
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

  // ---------- clicks ----------
  list.addEventListener("click", ev => { const b = ev.target.closest("[data-thread]"); if (b) open(b.dataset.thread); });
  log.addEventListener("click", ev => {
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
  for (const e of window.jarvisLog || []) take(e, false);
  window.addEventListener("jarvis-event", ev => take(ev.detail, true));
  window.addEventListener("jarvis-view", () => setTimeout(() => { draw(); bar(); hint(); }));
  setInterval(() => { if (chatOpen()) drawHead(); drawList(); }, 5000);   // agents' status and activity
  draw(); bar(); checkProblems();
})();
