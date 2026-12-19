// Agents that learn (team/lessons.py), on the dashboard: 👍/👎 under each agent answer in the Chat view (a 👎 asks
// what to do differently, and the reply goes to the agent as a correction it learns from), and a 🧠 button in each
// chat's header that shows what that agent (or Jarvis) has learned, with edit, delete and "teach it something".
// It only adds to what chat.js draws (the chat log is redrawn often), so it re-decorates after every redraw.
(() => {
  const log = document.getElementById("chat-log"), head = document.getElementById("chat-head");
  if (!log || !head) return;
  const css = document.createElement("style");
  css.textContent = `
  .c-rate { display: flex; gap: 6px; margin-top: 6px; align-items: center; }
  .c-rate button { border: var(--border); background: transparent; color: var(--item-text); border-radius: 999px;
                   padding: 1px 9px; font-size: 13px; cursor: pointer; opacity: .65; }
  .c-rate button:hover, .c-rate button.on { opacity: 1; background: var(--panel); }
  .c-rate .c-rated { color: var(--muted); font-size: 11px; }
  .c-why-form { display: flex; gap: 6px; margin-top: 6px; }
  .c-why-form input { flex: 1; min-width: 0; padding: 6px 8px; border-radius: 8px; border: var(--border);
                      background: var(--panel); color: var(--text); font: 13px var(--font); }
  .c-why-form button, #lessons .sheet button { padding: 5px 10px; border-radius: 8px; cursor: pointer; font-weight: 700;
                      border: var(--border); background: var(--accent); color: var(--accent-text); }
  #lessons { position: fixed; inset: 0; background: #0009; display: none; align-items: center; justify-content: center;
             z-index: 60; padding: 16px; }
  #lessons.open { display: flex; }
  #lessons .sheet { width: min(560px, 100%); max-height: min(86vh, 100%); overflow-y: auto; background: var(--panel);
                    color: var(--text); border: var(--border); border-radius: 14px; box-shadow: 0 20px 60px #000c;
                    padding: 14px 16px; font-size: 13px; }
  #lessons h3 { margin: 0 0 2px; font-size: 16px; display: flex; align-items: center; gap: 8px; }
  #lessons h3 .x { margin-left: auto; background: transparent; color: var(--muted); border: none; font-size: 20px; }
  #lessons h4 { margin: 14px 0 6px; font-size: 12px; text-transform: uppercase; letter-spacing: .06em; color: var(--muted); }
  #lessons .stats { color: var(--muted); font-size: 12px; }
  #lessons .stats b { color: var(--text); }
  #lessons ul { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 6px; }
  #lessons li { background: var(--item-bg); color: var(--item-text); border-radius: 10px; padding: 7px 9px;
                display: flex; gap: 8px; align-items: flex-start; border-left: 3px solid var(--accent); }
  #lessons li .t { flex: 1; min-width: 0; }
  #lessons li .m { color: var(--muted); font-size: 11px; margin-top: 2px; }
  #lessons li .b { display: flex; gap: 4px; flex: none; }
  #lessons li .b button { background: transparent; color: var(--item-text); padding: 2px 6px; font-weight: 400; }
  #lessons li input { width: 100%; box-sizing: border-box; padding: 5px 7px; border-radius: 7px; border: var(--border);
                      background: var(--panel); color: var(--text); font: 13px var(--font); }
  #lessons .none { color: var(--muted); font-style: italic; }
  #lessons .teach { display: flex; gap: 6px; margin-top: 12px; flex-wrap: wrap; }
  #lessons .teach input[type=text] { flex: 1; min-width: 180px; padding: 6px 8px; border-radius: 8px; border: var(--border);
                      background: var(--item-bg); color: var(--item-text); font: 13px var(--font); }
  #lessons .teach label { color: var(--muted); font-size: 12px; display: flex; gap: 4px; align-items: center; }
  #lessons .note { color: var(--muted); font-size: 11px; margin-top: 10px; }
  #lessons .trend { display: grid; grid-template-columns: repeat(8, 1fr); gap: 4px; align-items: end; height: 64px;
                    margin: 8px 0 2px; }
  #lessons .trend .col { display: flex; flex-direction: column; align-items: center; justify-content: flex-end; height: 100%;
                         font-size: 10px; color: var(--muted); gap: 2px; }
  #lessons .trend .bar { width: 70%; border-radius: 4px 4px 0 0; background: var(--good, #30a46c); min-height: 2px; }
  #lessons .trend .bar.none { background: var(--muted); opacity: .25; }
  #lessons .trend-k { display: grid; grid-template-columns: repeat(8, 1fr); gap: 4px; font-size: 10px; color: var(--muted);
                      text-align: center; }
  #lessons .verdict { margin-top: 6px; padding: 7px 9px; border-radius: 9px; background: var(--item-bg); color: var(--item-text);
                      font-size: 12px; line-height: 1.5; }
  #lessons .verdict b.up { color: var(--good, #30a46c); } #lessons .verdict b.down { color: var(--bad, #e5484d); }
  #lessons .test { font-size: 11px; margin-top: 3px; }
  #lessons .test.ok { color: var(--good, #30a46c); } #lessons .test.no { color: var(--bad, #e5484d); }
  #lessons .log { list-style: none; margin: 0; padding: 0; display: flex; flex-direction: column; gap: 4px; }
  #lessons .log li { background: transparent; border: none; padding: 2px 0; display: block; color: var(--text); font-size: 12px; }
  #lessons .log .when { color: var(--muted); font-size: 11px; margin-right: 6px; }`;
  document.head.appendChild(css);

  let votes = {};
  try { votes = JSON.parse(localStorage.getItem("jarvis-lesson-votes") || "{}"); } catch (e) {}
  const keepVotes = () => { try { localStorage.setItem("jarvis-lesson-votes", JSON.stringify(votes)); } catch (e) {} };
  const drafts = {};   // msg -> what you're typing after a 👎 (the log redraws; this keeps it)
  // `agents` is the page's own list (index.html), shared by every script on it
  const nameOf = id => id === "jarvis" ? "Jarvis" : ((typeof agents !== "undefined" && agents[id]?.info?.name) || "the agent");

  // ---------- 👍 / 👎 under answers ----------
  function decorate() {
    for (const msg of log.querySelectorAll(".c-msg[data-msg]")) {
      if (msg.querySelector(".c-rate")) continue;
      const id = msg.dataset.msg, vote = votes[id];
      const bar = document.createElement("div");
      bar.className = "c-rate";
      bar.innerHTML = `<button data-fb="up" class="${vote === "up" ? "on" : ""}" title="Good answer">👍</button>` +
        `<button data-fb="down" class="${vote === "down" ? "on" : ""}" title="Not what you wanted: say what to change">👎</button>` +
        (vote ? `<span class="c-rated">${vote === "up" ? "Thanks!" : "Noted"}</span>` : "");
      msg.appendChild(bar);
      if (id in drafts) whyForm(msg, id);
    }
  }
  function whyForm(msg, id) {
    if (msg.querySelector(".c-why-form")) return;
    const form = document.createElement("form");
    form.className = "c-why-form";
    form.innerHTML = `<input maxlength="1000" placeholder="What should ${esc(nameOf(msg.dataset.agent))} do differently?"><button>Send</button>`;
    const input = form.querySelector("input");
    input.value = drafts[id] || "";
    input.addEventListener("input", () => { drafts[id] = input.value; });
    form.addEventListener("submit", async ev => {
      ev.preventDefault();
      const text = input.value.trim(); if (!text) return;
      delete drafts[id];
      form.innerHTML = `<span class="c-rated">Sent: ${esc(nameOf(msg.dataset.agent))} will learn from it.</span>`;
      try { await api("/feedback", { msg: id, vote: "down", text }); } catch (e) {}
    });
    msg.appendChild(form);
    setTimeout(() => input.focus(), 0);
  }
  log.addEventListener("click", async ev => {
    const b = ev.target.closest("[data-fb]"); if (!b) return;
    const msg = b.closest(".c-msg[data-msg]"); if (!msg) return;
    const id = msg.dataset.msg, vote = b.dataset.fb;
    votes[id] = vote; keepVotes();
    msg.querySelectorAll("[data-fb]").forEach(x => x.classList.toggle("on", x === b));
    let rated = msg.querySelector(".c-rated");
    if (!rated) { rated = document.createElement("span"); rated.className = "c-rated"; b.parentNode.appendChild(rated); }
    rated.textContent = vote === "up" ? "Thanks!" : "Noted";
    if (vote === "down") { drafts[id] = drafts[id] || ""; whyForm(msg, id); }
    try { await api("/feedback", { msg: id, vote }); } catch (e) {}
  });
  new MutationObserver(decorate).observe(log, { childList: true });

  // ---------- 🧠 what it has learned ----------
  const box = document.createElement("div");
  box.id = "lessons";
  box.innerHTML = `<div class="sheet"></div>`;
  document.body.appendChild(box);
  const sheet = box.querySelector(".sheet");
  let showing = null, editing = null, testing = [], poll = null;
  const thread = () => window.jarvisChatTarget?.() || "jarvis";
  const rate = w => {
    const up = w?.up || 0, down = w?.down || 0;
    return `👍 <b>${up}</b> 👎 <b>${down}</b>${up + down ? ` (${Math.round(100 * up / (up + down))}% good)` : ""}`;
  };
  const when = d => d ? new Date(d + "T12:00").toLocaleDateString([], { month: "short", day: "numeric" }) : "";
  const FROM = { you: "from you", feedback: "from your 👎", reflection: "from a correction" };
  function row(l, shared) {
    const meta = `${esc(l.kind || "")} · ${esc(FROM[l.source] || l.source || "")} · ${esc(when(l.created))}` +
                 `${(l.strength || 1) > 1 ? ` · ×${l.strength}` : ""}` +
                 ` · used in ${l.uses || 0} job${l.uses === 1 ? "" : "s"}` +
                 `${l.ups || l.downs ? ` · answers 👍 ${l.ups || 0} 👎 ${l.downs || 0}` : ""}` +
                 `${l.repeats ? ` · <b style="color:var(--bad,#e5484d)">repeated ${l.repeats}×</b>` : ""}`;
    const t = l.test, busy = testing.includes(l.id);
    const test = busy ? `<div class="test">🧪 Testing… (about half a minute)</div>`
      : t ? `<div class="test ${t.passed ? "ok" : "no"}" title="${esc(t.scenario || "")}">🧪 ${t.passed ? "Followed it" : "Didn't follow it"} in a test on ${esc(when(t.date))}` +
            `${t.passed && !t.without ? " (and wouldn't have without it)" : ""}${t.why ? ": " + esc(t.why) : ""}</div>` : "";
    if (editing === l.id) {
      return `<li data-id="${esc(l.id)}" data-shared="${shared ? 1 : ""}"><div class="t"><input value="${esc(l.text)}" data-edit>` +
             `<div class="m">${meta}</div></div><div class="b"><button data-save>Save</button><button data-cancel>✕</button></div></li>`;
    }
    return `<li data-id="${esc(l.id)}" data-shared="${shared ? 1 : ""}"><div class="t">${esc(l.text)}<div class="m">${meta}</div>${test}</div>` +
           `<div class="b"><button data-test title="Test it: does the agent follow this?">🧪</button><button data-edit-start title="Edit">✏️</button>` +
           `<button data-del title="Forget it">🗑</button></div></li>`;
  }
  // Is it learning? Week by week: the share of 👍 (bars), and the corrections and repeated mistakes under them.
  function learning(rows) {
    if (!rows.length) return "";
    const pct = r => r.up + r.down ? r.up / (r.up + r.down) : null;
    const bars = rows.map(r => {
      const p = pct(r);
      return `<div class="col" title="${esc(r.week)}: 👍 ${r.up} 👎 ${r.down} · ${r.corrections} corrections · ${r.repeats} repeated">` +
             `${p === null ? "" : Math.round(p * 100) + "%"}<div class="bar ${p === null ? "none" : ""}" style="height:${p === null ? 4 : Math.max(4, Math.round(p * 46))}px"></div></div>`;
    }).join("");
    const keys = rows.map((r, i) => `<div>${i === rows.length - 1 ? "now" : `${rows.length - 1 - i}w`}<br>✏️${r.corrections}${r.repeats ? ` 🔁${r.repeats}` : ""}</div>`).join("");
    const [last, now] = rows.slice(-2), p0 = pct(last), p1 = pct(now);
    const better = (a, b, lowerIsBetter) => a === b ? "" : ((b < a) === lowerIsBetter ? "up" : "down");
    const ratePart = p1 === null ? "no ratings yet this week"
      : `<b class="${p0 === null ? "" : better(p0, p1, false)}">${Math.round(p1 * 100)}% 👍</b> this week${p0 === null ? "" : ` (${Math.round(p0 * 100)}% last week)`}`;
    return `<h4>Is it learning?</h4><div class="trend">${bars}</div><div class="trend-k">${keys}</div>` +
      `<div class="verdict">${ratePart} · <b class="${better(last.corrections, now.corrections, true)}">${now.corrections}</b> corrections ` +
      `(last week ${last.corrections}) · <b class="${now.repeats ? "down" : ""}">${now.repeats}</b> repeated mistakes. ` +
      `Getting better looks like more 👍, fewer corrections and no repeats.</div>`;
  }
  const EVENT = { learned: "🧠 Learned", stronger: "💪 Confirmed", repeat: "🔁 Repeated mistake", correction: "✏️ You corrected it",
                  forgot: "🗑 Forgot", edited: "✏️ Edited", tidied: "🧹 Tidied", tested: "🧪 Tested" };
  function recentHtml(log) {
    if (!log.length) return "";
    const ago = t => new Date(t * 1000).toLocaleDateString([], { month: "short", day: "numeric" });
    return `<h4>Recent learning</h4><ul class="log">${log.slice(0, 12).map(e =>
      `<li><span class="when">${esc(ago(e.t))}</span>${esc(EVENT[e.event] || e.event)}${e.agent === "Everyone" ? " (everyone)" : ""}: ${esc(e.text)}</li>`).join("")}</ul>`;
  }
  async function show(id = showing) {
    showing = id;
    let data;
    try { data = await fetch(`/lessons?agent=${encodeURIComponent(id)}&token=${encodeURIComponent(TOKEN)}`).then(r => r.json()); }
    catch (e) { sheet.innerHTML = `<div class="err">Couldn't load what it learned (${esc(e.message)}).</div>`; return; }
    const name = nameOf(id), own = data.lessons || [], shared = data.shared || [];
    testing = data.testing || [];
    clearTimeout(poll);
    if (testing.length && showing === id) poll = setTimeout(() => showing === id && !editing && show(), 4000);
    sheet.innerHTML =
      `<h3>🧠 What ${esc(name)} has learned <button class="x" data-close title="Close">×</button></h3>` +
      `<div class="stats">This week ${rate(data.stats?.this_week)} · last week ${rate(data.stats?.last_week)}</div>` +
      learning(data.trend || []) +
      `<h4>${esc(name)}'s lessons</h4>` +
      (own.length ? `<ul>${own.map(l => row(l, false)).join("")}</ul>`
                  : `<div class="none">Nothing yet. Correct ${esc(name)}, tap 👎 on an answer, or teach it below.</div>`) +
      `<h4>For every agent</h4>` +
      (shared.length ? `<ul>${shared.map(l => row(l, true)).join("")}</ul>` : `<div class="none">Nothing shared yet.</div>`) +
      recentHtml(data.log || []) +
      `<form class="teach"><input type="text" maxlength="240" placeholder="Teach ${esc(name)} something (how you like it done)…">` +
      `<label><input type="checkbox" data-everyone> every agent</label><button>Teach</button></form>` +
      `<div class="note">Lessons go into every job. Your rules always win: lessons can't let an agent book, pay, apply, ` +
      `send without your OK, relax an allergy or give trading signals.</div>`;
  }
  async function change(body) {
    const r = await api("/lessons", { agent: showing, ...body }).catch(e => ({ ok: false, result: e.message }));
    if (!r.ok && r.result) alert(r.result);
    editing = null; show();
  }
  box.addEventListener("click", ev => {
    if (ev.target === box || ev.target.closest("[data-close]")) { box.classList.remove("open"); showing = null; clearTimeout(poll); return; }
    const li = ev.target.closest("li[data-id]");
    const shared = !!li?.dataset.shared;
    if (ev.target.closest("[data-edit-start]")) { editing = li.dataset.id; show(); setTimeout(() => sheet.querySelector("[data-edit]")?.focus(), 50); }
    else if (ev.target.closest("[data-cancel]")) { editing = null; show(); }
    else if (ev.target.closest("[data-save]")) change({ action: "edit", id: li.dataset.id, text: li.querySelector("[data-edit]").value, shared });
    else if (ev.target.closest("[data-del]") && confirm("Forget this lesson?")) change({ action: "delete", id: li.dataset.id, shared });
    else if (ev.target.closest("[data-test]")) change({ action: "test", id: li.dataset.id, shared });
  });
  box.addEventListener("submit", ev => {
    ev.preventDefault();
    const form = ev.target.closest(".teach"); if (!form) return;
    const text = form.querySelector("input[type=text]").value.trim(); if (!text) return;
    change({ action: "add", text, shared: form.querySelector("[data-everyone]").checked });
  });
  box.addEventListener("keydown", ev => {
    if (ev.key === "Escape") { box.classList.remove("open"); showing = null; }
    if (ev.key === "Enter" && ev.target.matches("[data-edit]")) { ev.preventDefault(); sheet.querySelector("[data-save]")?.click(); }
  });
  function addButton() {
    const tools = head.querySelector(".c-tools");
    if (!tools || tools.querySelector("[data-brain]")) return;
    const b = document.createElement("button");
    b.dataset.brain = "1"; b.title = "What it has learned from you"; b.textContent = "🧠";
    tools.appendChild(b);
  }
  head.addEventListener("click", ev => {
    if (!ev.target.closest("[data-brain]")) return;
    box.classList.add("open"); editing = null; show(thread());
  });
  new MutationObserver(addButton).observe(head, { childList: true });
  addButton(); decorate();
})();
