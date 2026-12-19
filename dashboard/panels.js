// The side panel's views besides the activity feed: what's being worked on, Claude Code sessions, Claude usage,
// projects, the PC, and what Jarvis remembers. Loaded after the main script; uses its TOKEN, T, PLAIN, agents,
// esc() and openDrawer(). Four tabs; each shows one or more parts, and each part is fetched from /insights when
// shown and refreshed at its own pace while it stays open.
(() => {
  const VIEWS = [["today", "Today"], ["chat", "Chat"], ["feed", "Now"], ["agents", "Agents"], ["usage", "Usage"], ["system", "System"], ["setup", "Setup"]];
  const OWN = ["feed", "chat"];   // views that draw themselves (the feed here, the chat in chat.js), not from PARTS
  const PARTS = { today: ["today"], agents: ["board", "tasks", "projects", "sessions"], usage: ["usage"], system: ["system", "memory", "changes"],
                  setup: ["setup"] };
  const TITLES = { today: "Today", board: "What everyone's doing", tasks: "Tasks", projects: "Projects", sessions: "Claude Code sessions",
                   system: "PC", memory: "Memory", changes: "Changes", setup: "Setup" };
  const OLD = { tasks: "agents", sessions: "agents", projects: "agents", memory: "system", changes: "system" };  // saved views from before
  const REFRESH = { today: 30000, board: 5000, tasks: 5000, sessions: 8000, usage: 30000, projects: 30000, system: 3000, memory: 20000, changes: 60000, setup: 10 * 60000 };
  const cache = {};   // part -> { data, at }: a part is refetched only when its own refresh time is up
  const aside = document.querySelector("aside"), nav = document.getElementById("views"), panel = document.getElementById("panel");
  let view = "feed", timer = null, wide = false;
  const opened = new Set();   // <details> left open, kept open across refreshes
  let setupMsg = "";          // the Setup tab's last "saved" / "opened the sign-in" note, kept across repaints

  const get = tab => fetch(`/insights?tab=${tab}&token=${encodeURIComponent(TOKEN)}`).then(r => r.json());
  const n = x => x >= 1e6 ? (x / 1e6).toFixed(x >= 1e7 ? 0 : 1) + "M" : x >= 1e3 ? (x / 1e3).toFixed(x >= 1e4 ? 0 : 1) + "k" : String(x || 0);
  const color = s => (T.status && T.status[s]) || "var(--accent)";
  const pctColor = p => p >= 90 ? "var(--bad)" : p >= 70 ? "var(--you)" : "var(--good)";
  const h3 = (title, note = "") => `<h3>${esc(title)}${note ? `<small>${note}</small>` : ""}</h3>`;
  const none = text => `<div class="none">${esc(text)}</div>`;
  const kpi = (value, label, c) => `<div class="kpi"${c ? ` style="--c:${c}"` : ""}><b>${value}</b><span>${esc(label)}</span></div>`;
  const bar = (p, c) => `<div class="bar" style="--c:${c || pctColor(p)}"><i style="width:${Math.max(0, Math.min(100, p))}%"></i></div>`;
  const details = (key, summary, body) =>
    `<details data-key="${esc(key)}"${opened.has(key) ? " open" : ""}><summary>${summary}</summary>${body}</details>`;
  const KIND = { coder: "Coder", reviewer: "Reviewer", standing: "★ Always on", agent: "Agent" };
  function when(iso) {   // "today 12:00", "tomorrow 8:30", "Tue 9:00"
    const d = new Date(iso), now = new Date(), days = Math.round((new Date(d).setHours(0, 0, 0, 0) - new Date(now).setHours(0, 0, 0, 0)) / 864e5);
    const time = d.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
    return days === 0 ? `today ${time}` : days === 1 ? `tomorrow ${time}` : `${d.toLocaleDateString([], { weekday: "short" })} ${time}`;
  }
  function resets(value) {   // an ISO time or epoch seconds, as "in 2h 10m"
    if (!value) return "";
    const t = typeof value === "number" ? value * 1000 : Date.parse(value);
    if (!t) return "";
    const mins = Math.round((t - Date.now()) / 6e4);
    if (mins <= 0) return "resets now";
    const h = Math.floor(mins / 60), d = Math.floor(h / 24);
    return "resets in " + (d >= 1 ? `${d}d ${h % 24}h` : h ? `${h}h ${mins % 60}m` : `${mins}m`);
  }
  const elapsed = secs => { const m = Math.floor((Date.now() / 1000 - secs) / 60); return m < 60 ? `${m}m` : `${Math.floor(m / 60)}h ${m % 60}m`; };

  // ---------- views ----------
  // A Today tile: its data, or the short hint / problem / "loading" the server sent instead.
  function tile(icon, title, d, body, cls = "") {
    const why = !d ? "Loading…" : d.loading ? "Loading…" : d.error ? `Couldn't load this: ${d.error}` : d.hint || "";
    return `<div class="card t-card ${cls}"><div class="t-title">${icon} ${esc(title)}</div>${why ? `<div class="meta t-hint">${esc(why)}</div>` : ""}` +
           `${why ? "" : body}</div>`;
  }
  const rows = items => items.map(r => `<div class="t-row${r.past ? " past" : ""}${r.now ? " now" : ""}"><span class="t-when">${esc(r.when)}</span>` +
    `<span class="t-what">${esc(r.title ?? r.message)}${r.where ? ` <span class="meta">· ${esc(r.where)}</span>` : ""}</span></div>`).join("");
  const money = v => `${v < 0 ? "-" : v > 0 ? "+" : ""}$${Math.abs(v).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  const RENDER = {
    today(d) {   // the home screen: what today holds, at a glance, every part on its own
      const w = d.weather || {}, cal = d.calendar || {}, rem = d.reminders || {}, tr = d.trading || {}, meal = d.meals || {};
      const ag = d.agents || {}, hp = d.health || {};
      let html = `<div class="t-head"><div><div class="t-hello">${esc(d.greeting || "Hello")}${d.name ? ", " + esc(d.name) : ""}</div>` +
        `<div class="t-date">${esc(d.date || "")}</div></div></div>`;
      const tiles = [];
      tiles.push(tile("🌤️", "Weather", d.weather, w.now === undefined ? "" :
        `<div class="t-big">${esc(w.icon || "")} ${esc(w.now)}°${esc(w.unit || "")} <span class="t-sub">${esc(w.sky || "")}</span></div>` +
        `<div class="meta">Feels ${esc(w.feels)}° · high ${esc(w.high)}° · low ${esc(w.low)}°${w.rain != null ? ` · ${esc(w.rain)}% rain` : ""}</div>` +
        `<div class="meta">${esc(w.place || "")}</div>`));
      tiles.push(tile("📅", "Calendar", d.calendar, cal.events ? (cal.events.length ? rows(cal.events) : `<div class="meta">Nothing on your calendar today.</div>`) : ""));
      tiles.push(tile("⏰", "Reminders", d.reminders, rem.items ? (rem.items.length ? rows(rem.items) : `<div class="meta">No reminders today.</div>`) : ""));
      const tone = tr.net > 0 ? "good" : tr.net < 0 ? "bad" : "";
      tiles.push(tile("📈", "Trading today", d.trading, tr.trades === undefined ? "" : !tr.trades ? `<div class="meta">No trades today.</div>` :
        `<div class="t-big ${tone}">${money(tr.net)}</div>` +
        `<div class="meta">${tr.trades} trade${tr.trades === 1 ? "" : "s"}${tr.win_rate != null ? ` · ${tr.win_rate}% win rate (${tr.wins}W/${tr.losses}L)` : ""}` +
        `${tr.best != null && tr.trades > 1 ? ` · best ${money(tr.best)} · worst ${money(tr.worst)}` : ""}</div>` +
        (tr.curve && tr.curve.length > 2 ? `<div class="chart-box t-spark">${chartSvg({ kind: "line", values: tr.curve, labels: [] }, true)}</div>` : "")));
      const busy = (ag.working || []).map(a => `<div class="t-row click" data-chat="${esc(a.id)}"><span class="t-when">⚙️ ${esc(a.name)}</span>` +
        `<span class="t-what">${esc(a.doing || "working")}</span></div>`).join("");
      const needs = (ag.needs || []).map(a => `<button class="t-chip" data-chat="${esc(a.id)}">❓ ${esc(a.name)} needs you</button>`).join("");
      const asks = (ag.approvals || []).map(p => `<div class="t-row click" data-chat="${esc(p.agent || "jarvis")}"><span class="t-when">🔐 ${esc(p.who)}</span>` +
        `<span class="t-what">${esc(p.question)}</span></div>`).join("");
      tiles.push(tile("🤖", "Your team", d.agents, ag.working ? (needs ? `<div class="t-chips">${needs}</div>` : "") + asks + busy +
        (!busy && !needs && !asks ? `<div class="meta">Nobody's working right now, and nothing's waiting on you.</div>` : "") : ""));
      const probs = (hp.problems || []).map(p => `<div class="t-row"><span class="t-what">⚠️ ${esc(p.what)}${p.fix ? `<div class="meta">To fix it: ${esc(p.fix)}</div>` : ""}</span></div>`).join("");
      const gauge = (label, p) => p == null ? "" : `<div class="t-gauge"><span>${label}</span>${bar(p)}<b>${Math.round(p)}%</b></div>`;
      tiles.push(tile("🩺", "PC health", d.health, hp.problems ? (probs || `<div class="meta">✅ Everything's working.</div>`) +
        gauge("CPU", hp.cpu) + gauge("Memory", hp.memory) + gauge("Disk", hp.disk) : ""));
      tiles.push(tile("🍳", "Meals", d.meals, meal.text ? `<div class="meta">${esc(meal.agent)} · ${esc(meal.when)}</div>` +
        `<div class="t-meal">${feedHtml(meal.text, { agent: meal.agent_id })}</div>` +
        (meal.agent_id ? `<a href="#" class="t-link" data-chat="${esc(meal.agent_id)}">Open ${esc(meal.agent)}'s chat →</a>` : "") : "", "t-wide"));
      return html + `<div class="today-grid">${tiles.join("")}</div>`;
    },
    setup(d) {   // every connection, green or red with its fix; settings filled in from here, never shown back
      const mark = ok => ok === true ? "✅" : ok === false ? "⚠️" : "➖";
      let html = h3("Connections", "checked just now");
      html += (d.checks || []).map(c => `<div class="card"><b>${mark(c.ok)} ${esc(c.name)}</b> <span class="meta">${esc(c.what)}</span>` +
        (c.ok === false && c.fix ? `<div class="meta">To fix it: ${esc(c.fix)}</div>` : "") + `</div>`).join("");
      html += `<div class="card">Sign in: <button data-connect="spotify">Connect Spotify</button> <button data-connect="google">Connect Google Calendar</button>` +
        `<div class="meta">Opens the sign-in page in the browser on the PC. Claude itself: on the PC run claude, then /login.</div></div>`;
      html += h3("Settings", "saved to .env on the PC; values are never shown back");
      html += (d.settings || []).map(x => `<div class="card setup-row"><b>${esc(x.label)}</b> <span class="meta">${x.set ? "✓ set" : "not set"} · ${esc(x.help)}</span>` +
        `<div class="setup-edit"><input type="${x.secret ? "password" : "text"}" data-key="${esc(x.key)}" autocomplete="off" placeholder="${x.set ? "replace…" : "paste here"}">` +
        `<button data-env="${esc(x.key)}">Save</button></div></div>`).join("");
      html += `<div class="card"><button data-restart>Restart Jarvis</button> <span class="meta">to use saved settings</span><div class="meta" id="setup-msg">${esc(setupMsg)}</div></div>`;
      return html;
    },
    board(d) {   // one row per agent: now · done today · waiting on you · next
      if (!d.rows.length) return none("Nobody's on the team yet.");
      const time = s => new Date(s).toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
      return `<table class="board"><tr><th>Agent</th><th>Now</th><th>Done today</th><th>Next</th></tr>${d.rows.map(r => {
        const now = r.waiting.length ? `<span class="tag" style="--c:var(--bad)">waiting on you</span> <span class="meta">${esc(r.waiting.join(" · "))}</span>`
          : r.now ? `<span class="dotc live" style="--c:${color(r.status)}"></span>${esc(r.now)}`
          : `<span class="meta">${esc(PLAIN[r.status] || r.status)}</span>`;
        const done = r.done_count ? `<b>${r.done_count}</b> <span class="meta">${r.done.map(j => `${j.ok ? "✓" : "⚠"} ${esc(j.job.replace(/^\(Scheduled job[^)]*\)\s*/, "").replace(/^Message from the user[^:]*:\s*/, "you: "))}`).join(" · ")}</span>`
          : `<span class="meta">—</span>`;
        const next = r.next ? `${esc(when(r.next.when))}<div class="meta">${esc(r.next.label)}</div>` : `<span class="meta">—</span>`;
        return `<tr class="click" data-agent="${esc(r.id)}"><td><b>${r.kind === "standing" ? "★ " : ""}${esc(r.name)}</b></td>
          <td class="clamp">${now}</td><td class="clamp">${done}</td><td>${next}</td></tr>`;
      }).join("")}</table>`;
    },
    changes(d) {
      const OUTCOME = { done: ["✅", "var(--good)"], failed: ["⚠️", "var(--bad)"], waiting: ["⏳", "var(--you)"], skipped: ["⏭", "var(--bad)"] };
      const day = s => new Date(s + "T12:00").toLocaleDateString([], { weekday: "short", month: "short", day: "numeric" });
      const plannedWhen = s => !s ? "" : s.includes("T") ? when(s) : day(s);
      let html = h3("Planned", "what's coming next");
      html += d.planned.length ? d.planned.map(p => {
        const o = p.outcome && OUTCOME[p.outcome.status];
        return `<div class="card"${o ? ` style="--c:${o[1]}"` : ""}><div class="top"><b>${o ? o[0] + " " : ""}${esc(p.title)}</b>
          <span class="meta" style="margin-left:auto">${esc([plannedWhen(p.when), p.who].filter(Boolean).join(" · "))}</span></div>
          <div class="meta">${esc(p.detail || "")}</div>${p.outcome ? `<div class="meta"><b>${esc(p.outcome.status)}:</b> ${esc(p.outcome.detail || "")}</div>` : ""}</div>`;
      }).join("") : none("Nothing planned right now.");
      html += h3("What's changed", "newest first");
      let last = "";
      html += d.done.map(c => {
        const head = c.date !== last ? `<div class="meta" style="margin:10px 0 4px">${esc(day(c.date))}</div>` : "";
        last = c.date;
        return head + `<div class="card">${details("chg:" + c.date + c.title, `<b>${esc(c.title)}</b>`, `<div class="meta">${esc(c.detail || "")}</div>`)}</div>`;
      }).join("");
      return html;
    },
    tasks(d) {
      const needs = d.agents.filter(a => a.status === "needs you").length + d.approvals;
      const next = d.scheduled[0];
      let html = `<div class="kpis">${kpi(d.agents.filter(a => ["working", "starting"].includes(a.status)).length, "agents working", color("working"))}` +
        kpi(d.background.length, "background tasks") + kpi(needs, "need you", needs ? "var(--bad)" : "") +
        kpi(d.scheduled.length ? esc(when(next.when).replace(/^today /, "")) : "—", next ? `next: ${next.agent}` : "nothing scheduled") + "</div>";
      // Only agents actually doing something. An always-on specialist's "task" is its whole job description and
      // its start time is when the team service first made it, so it shows its role and steps instead.
      html += h3("Working on now", d.agents.length ? `${d.agents.length}` : "");
      html += d.agents.length ? d.agents.map(a => `<div class="card click" data-agent="${esc(a.id)}" style="--c:${color(a.status)}">
          <div class="top"><span class="dotc live"></span><b>${esc(a.name)}</b>
          <span class="tag soft">${esc(KIND[a.kind] || a.kind)}</span><span class="meta">${esc(PLAIN[a.status] || a.status)}</span>
          <span class="meta" style="margin-left:auto">${a.steps} steps${a.kind === "standing" ? "" : " · " + elapsed(a.started)}</span></div>
          <div class="clamp">${esc(a.kind === "standing" ? a.role : a.task)}</div>
          ${a.doing ? `<div class="meta clamp">↳ ${esc(a.doing)}</div>` : ""}
          ${a.repo ? `<div class="meta">⎇ ${esc(a.repo)} · ${esc(a.branch)}</div>` : ""}</div>`).join("")
        : none("Nobody is working on anything right now.");
      const standby = d.standby || [];   // missing until the dashboard server restarts onto this version
      if (standby.length) {
        html += h3("Standing by", `${standby.length} · click one to talk to it`);
        html += `<div class="card"><div class="top">${standby.map(a => `<span class="tag click" data-agent="${esc(a.id)}"
            title="${esc((a.role || "") + (a.kind === "standing" ? "" : " (" + (PLAIN[a.status] || a.status) + ")"))}">${a.kind === "standing" ? "★ " : ""}${esc(a.name)}</span>`).join("")}</div></div>`;
      }
      if (d.background.length) {
        html += h3("Background tasks");
        html += d.background.map(t => `<div class="card" style="--c:var(--accent)"><div class="top"><span class="dotc live"></span><b>${esc(t.title)}</b>
          <span class="meta" style="margin-left:auto">since ${esc(t.started)} · ${t.steps} steps</span></div><div class="meta clamp">${esc(t.task)}</div></div>`).join("");
      }
      // One row per agent: its next job, and how many more follow in the next 24 hours (Ghostwriter checks mail 5 times)
      const byAgent = [];
      for (const j of d.scheduled) {
        const row = byAgent.find(r => r.agent === j.agent);
        row ? row.more++ : byAgent.push({ ...j, more: 0 });
      }
      html += h3("Coming up", "next 24 hours");
      html += byAgent.length ? `<table>${byAgent.map(j => `<tr><td style="white-space:nowrap">${esc(when(j.when))}</td><td><b>${esc(j.agent)}</b>
          ${j.more ? `<span class="meta">· then ${j.more} more</span>` : ""}<div class="meta clamp" title="${esc(j.task)}">${esc(j.label || j.task)}</div></td></tr>`).join("")}</table>`
        : none("Nothing scheduled in the next 24 hours.");
      if (d.reminders.length) html += h3("Reminders") + `<table>${d.reminders.map(r => `<tr><td style="white-space:nowrap">${esc(when(r.due))}</td><td>${esc(r.message)}</td></tr>`).join("")}</table>`;
      const done = [...d.finished.map(a => ({ name: a.name, status: a.status, what: a.task })),
                    ...d.background_done.map(t => ({ name: t.title, status: t.status, what: `background · ${t.finished}` }))];
      if (done.length) html += h3("Finished recently") + done.map(f => `<div class="card" style="--c:${color(f.status === "cancelled" ? "stopped" : f.status)}">
          <div class="top"><b>${esc(f.name)}</b><span class="meta">${esc(PLAIN[f.status] || f.status)}</span></div><div class="meta clamp">${esc(f.what)}</div></div>`).join("");
      return html;
    },

    sessions(d) {
      const mine = d.processes.filter(p => !p.jarvis), jarvis = d.processes.filter(p => p.jarvis);
      let html = `<div class="kpis">${kpi(d.active.length, "your sessions active", d.active.length ? "var(--good)" : "")}` +
        kpi(mine.length, "Claude Code windows open") + kpi(jarvis.length, "Jarvis Claude processes") +
        kpi(d.agents_working.length, "agents thinking", color("working")) + "</div>";
      const row = s => `<div class="card" style="--c:${s.active ? "var(--good)" : "var(--line)"}">
          <div class="top">${s.active ? '<span class="dotc live" style="--c:var(--good)"></span>' : ""}<b class="clamp">${esc(s.title)}</b></div>
          <div class="meta">📁 ${esc(s.project)}${s.branch ? ` · ⎇ ${esc(s.branch)}` : ""} · ${esc(s.model.replace(/^claude-/, ""))}</div>
          <div class="meta">last activity ${esc(s.last)} · started ${esc(s.started)} · ${s.prompts} prompts · ${n(s.tokens_today)} tokens today (${n(s.tokens)} total)</div></div>`;
      html += h3("Your Claude Code, active now") + (d.active.length ? d.active.map(row).join("") : none("No Claude Code session has been active in the last 15 minutes."));
      html += h3("Jarvis's Claude sessions", "one per agent at work");
      const team = [...d.agents_working.map(a => ({ who: a.name, what: a.doing || a.task, kind: KIND[a.kind] || a.kind })),
                    ...d.background.map(b => ({ who: b.title, what: "background task", kind: "Background" }))];
      html += team.length ? team.map(t => `<div class="card" style="--c:${color("working")}"><div class="top"><span class="dotc live"></span><b>${esc(t.who)}</b>
          <span class="tag soft">${esc(t.kind)}</span></div><div class="meta clamp">${esc(t.what)}</div></div>`).join("") : none("Only Jarvis's own conversation is open.");
      if (d.processes.length) {
        html += h3("Claude Code processes on this PC");
        html += `<table><tr><th>Who</th><th>Folder</th><th class="num">Up</th><th class="num">RAM</th></tr>${d.processes.map(p =>
          `<tr class="${p.jarvis ? "mine" : ""}"><td>${esc(p.who)}</td><td class="meta">${esc(p.folder ? p.folder.split(/[\\/]/).slice(-2).join("/") : p.jarvis ? "Jarvis" : "")}</td>
           <td class="num">${esc(p.uptime)}</td><td class="num">${p.memory_mb} MB</td></tr>`).join("")}</table>`;
      }
      html += h3("Recent sessions", "last 8 days") + (d.recent.length ? d.recent.map(row).join("") : none("No other Claude Code sessions recently."));
      return html;
    },

    usage(d) {
      const caveman = r => {
        const until = new Date(r.end * 1000).toLocaleString([], { weekday: "short", hour: "numeric", minute: "2-digit" });
        const row = (c, title) => {
          const a = c.caveman, b = c.normal, pct = v => `${v > 0 ? "+" : ""}${Math.round(v)}%`;
          return `<div class="card"><div class="top"><b>${esc(title)}</b><span class="meta" style="margin-left:auto">${esc(c.verdict)}</span></div>
            <div class="meta">${a.turns && b.turns ? `per turn $${a.cost.toFixed(4)} with vs $${b.cost.toFixed(4)} without (${pct(c.change)}) ·
            output ${n(Math.round(a.out))} vs ${n(Math.round(b.out))} tokens (${pct(c.out_change)}) · ` : ""}${a.turns} vs ${b.turns} turns</div></div>`;
        };
        return h3("Caveman test", r.done ? "finished" : `running until ${esc(until)}`) +
          row(r.all, "Everything") + row(r.jarvis, "Your chats with Jarvis") + row(r.agents, "Agents and tasks");
      };
      let html = h3("Your Claude plan");
      const windows = (d.plan && d.plan.windows) || [];
      if (windows.length) html += windows.map(w => `<div class="card" style="--c:${pctColor(w.percent)}"><div class="top"><b>${esc(w.name)}</b>
          <span style="margin-left:auto;font-weight:800">${w.percent}%</span></div>${bar(w.percent)}<div class="meta">${esc(resets(w.resets))}</div></div>`).join("");
      else html += `<div class="none">Plan limits aren't available: ${esc((d.plan && d.plan.error) || "unknown")}.</div>`;
      for (const [kind, l] of Object.entries(d.limits || {})) {
        const until = typeof l.resetsAt === "number" ? l.resetsAt * 1000 : Date.parse(l.resetsAt || "");
        if (l.status === "rejected" && until > Date.now()) html += `<div class="card" style="--c:var(--bad)"><b>Limit reached: ${esc(kind.replace(/_/g, " "))}</b>
          <div class="meta">${esc(l.status)} · ${esc(resets(l.resetsAt))}</div></div>`;
      }
      const t = d.totals;
      html += h3("Tokens used", "input + output");
      html += `<div class="kpis">${kpi(n(t.jarvis.today), "Jarvis + agents today", "var(--accent)")}${kpi(n(t.you.today), "your Claude Code today")}` +
        `${kpi(n(t.jarvis["5h"] + t.you["5h"]), "last 5 hours")}${kpi(n(t.jarvis.week + t.you.week), "last 7 days")}</div>`;
      const max = Math.max(1, ...d.days.map((_, i) => d.by_day.jarvis[i] + d.by_day.you[i]));
      html += `<div class="chart">${d.days.map((day, i) => `<div class="col" title="${esc(day)}: Jarvis ${n(d.by_day.jarvis[i])}, you ${n(d.by_day.you[i])}">
          <i style="height:${d.by_day.you[i] / max * 100}%;background:var(--accent);opacity:.4"></i><i style="height:${d.by_day.jarvis[i] / max * 100}%;background:var(--accent)"></i>
          <em>${esc(day)}</em></div>`).join("")}</div>
        <div class="key"><span style="--c:var(--accent)">Jarvis &amp; agents</span><span class="faint" style="--c:var(--accent)">Your Claude Code</span></div>`;
      if (d.caveman) html += caveman(d.caveman);
      if (d.skipped) html += `<div class="meta">${d.skipped} scheduled agent job${d.skipped === 1 ? "" : "s"} skipped this week because a free check found nothing new (no Claude used).</div>`;
      html += h3("Who used it", "this week");
      const top = Math.max(1, ...d.by_who.map(w => w.week));
      html += d.by_who.length ? d.by_who.map(w => `<div class="card"><div class="top"><b>${esc(w.who)}</b><span class="meta" style="margin-left:auto">
          ${n(w.today)} today · ${n(w.week)} this week · ${w.turns} turns today</span></div>${bar(w.week / top * 100, "var(--accent)")}</div>`).join("")
        : none("Jarvis hasn't used Claude since this update (it's counted from now on).");
      return html;
    },

    projects(list) {
      if (!list.length) return none("No projects yet.");
      const KINDS = { jarvis: "Jarvis", repo: "Code repo", project: "Project", claude: "Claude Code" };
      return h3("Projects", `${list.length}`) + list.map(p => {
        const g = p.git || {}, live = p.agents.length || p.sessions.some(s => s.active);
        let body = `<div class="meta">📁 ${esc(p.folder)}</div>`;
        if (p.description) body += `<div class="meta">${esc(p.description)}</div>`;
        const facts = [];
        if (g.branch) facts.push(`⎇ ${esc(g.branch)}`);
        if (p.git) facts.push(`${g.week} commit${g.week === 1 ? "" : "s"} this week`);
        if (g.changed) facts.push(`${g.changed} uncommitted change${g.changed === 1 ? "" : "s"}`);
        if (p.session_count) facts.push(`${p.session_count} Claude Code session${p.session_count === 1 ? "" : "s"} (last ${esc(p.last_session)})`);
        if (facts.length) body += `<div style="margin:4px 0">${facts.join(" · ")}</div>`;
        if (p.agents.length) body += `<div class="top" style="margin:4px 0">${p.agents.map(a => `<span class="tag" style="--c:${color(a.status)}" title="${esc(a.task)}">${esc(a.name)} · ${esc(PLAIN[a.status] || a.status)}</span>`).join("")}</div>`;
        for (const s of p.sessions.filter(s => s.active)) body += `<div class="meta">● now in Claude Code: ${esc(s.title)}</div>`;
        if (p.prs && p.prs.length) body += details(p.name + ":prs", `<b>${p.prs.length} open pull request${p.prs.length === 1 ? "" : "s"}</b>`,
          `<ul>${p.prs.map(pr => `<li><a href="${esc(pr.url)}" target="_blank" rel="noopener">#${pr.number}</a> ${esc(pr.title)} ${pr.draft ? '<span class="tag soft">draft</span>' : ""}${pr.team ? ' <span class="tag soft">agents</span>' : ""}</li>`).join("")}</ul>`);
        if (g.commits && g.commits.length) body += details(p.name + ":log", `Recent commits <span class="meta">(latest ${esc(g.commits[0].ago)})</span>`,
          `<ul>${g.commits.map(c => `<li><code>${esc(c.sha)}</code> ${esc(c.subject)} <span class="meta">· ${esc(c.author)}, ${esc(c.ago)}</span></li>`).join("")}</ul>`);
        if (g.agent_branches && g.agent_branches.length) body += `<div class="meta">Agent branches: ${g.agent_branches.map(esc).join(", ")}</div>`;
        if (p.commands.length) body += `<div class="meta">Commands Jarvis can run: ${p.commands.map(esc).join(", ")}</div>`;
        if (p.sessions.length && !p.sessions.some(s => s.active)) body += `<div class="meta">Last Claude Code session: ${esc(p.sessions[0].title)} (${esc(p.sessions[0].last)})</div>`;
        return `<div class="card" style="--c:${live ? "var(--good)" : g.week ? "var(--accent)" : "var(--line)"}"><div class="top">${live ? '<span class="dotc live" style="--c:var(--good)"></span>' : ""}
          <b>${esc(p.name)}</b><span class="tag soft">${esc(KINDS[p.kind] || p.kind)}</span></div>${body}</div>`;
      }).join("");
    },

    system(d) {
      let html = `<div class="kpis">${kpi(Math.round(d.cpu) + "%", `CPU · ${d.cores} cores`, pctColor(d.cpu))}${kpi(Math.round(d.memory.percent) + "%", `RAM · ${d.memory.used_gb} of ${d.memory.total_gb} GB`, pctColor(d.memory.percent))}` +
        (d.disk ? kpi(Math.round(d.disk.percent) + "%", `disk · ${d.disk.free_gb} GB free`, pctColor(d.disk.percent)) : "") +
        (d.battery ? kpi(d.battery.percent + "%", d.battery.plugged ? "battery, charging" : "battery", d.battery.percent < 20 ? "var(--bad)" : "") : "") +
        kpi(esc(d.uptime), "since restart") + kpi(d.jarvis_memory_mb >= 1024 ? (d.jarvis_memory_mb / 1024).toFixed(1) + " GB" : d.jarvis_memory_mb + " MB", "RAM Jarvis uses") + "</div>";
      const table = (rows, sortBy) => `<table><tr><th>Process</th><th class="num">CPU</th><th class="num">RAM</th></tr>${rows.map(r =>
        `<tr class="${r.jarvis ? "mine" : ""}"><td>${esc(r.label ? `${r.label} (${r.name})` : r.name)} <span class="meta">${r.pid}</span></td>
         <td class="num">${r.cpu.toFixed(1)}%</td><td class="num">${n(r.memory_mb)} MB</td></tr>`).join("")}</table>`;
      html += h3("Jarvis's processes", "Jarvis, the team service, Claude Code and tools") + table(d.jarvis);
      html += `<div class="row2"><div>${h3("Busiest (CPU)")}${table(d.top_cpu)}</div><div>${h3("Biggest (memory)")}${table(d.top_memory)}</div></div>`;
      return html + `<div class="meta" style="margin-top:8px">${d.processes} processes running · CPU is measured between refreshes</div>`;
    },

    memory(d) {
      let html = h3("Things Jarvis remembers", `${d.facts.length}`);
      html += d.facts.length ? `<div class="card"><ul>${d.facts.map(f => `<li>${esc(f.fact)} <span class="meta">· ${esc(f.added || "")}</span></li>`).join("")}</ul></div>`
        : none('Nothing yet. Say "remember that..." and it shows up here.');
      const lists = Object.entries(d.lists || {});
      if (lists.length) html += h3("Lists") + lists.map(([name, items]) => `<div class="card">${details("list:" + name, `<b>${esc(name)}</b> <span class="meta">${items.length} items</span>`,
        `<ul>${items.map(i => `<li>${esc(i)}</li>`).join("")}</ul>`)}</div>`).join("");
      if (d.reminders.length) html += h3("Reminders") + `<div class="card"><ul>${d.reminders.map(r => `<li>${esc(when(r.due))}: ${esc(r.message)}</li>`).join("")}</ul></div>`;
      html += h3("Agents' notebooks", "their long-term memory");
      html += d.notebooks.map(b => `<div class="card">${details("nb:" + b.agent, `<b>${esc(b.agent)}</b> <span class="meta">${b.chars ? `${n(b.chars)} characters · updated ${esc(b.updated)}` : "empty so far"}</span>`,
        b.text ? `<pre>${esc(b.text)}</pre>` : none("Nothing written yet."))}</div>`).join("");
      const tr = d.trackers, jobs = Object.entries(tr.jobs || {});
      html += h3("Trackers");
      html += `<div class="kpis">${kpi(d.conversation_turns, "messages in Jarvis's recent memory")}${kpi(jobs.reduce((s, [, c]) => s + c, 0), "jobs tracked")}` +
        `${kpi(tr.trips.length, "trips saved")}${kpi(tr.holdings, "holdings")}</div>`;
      if (jobs.length) html += `<div class="meta">Jobs: ${jobs.map(([s, c]) => `${c} ${esc(s)}`).join(" · ")}</div>`;
      if (tr.trips.length) html += `<div class="meta">Trips: ${tr.trips.map(t => `${esc(t.name)} (${esc(t.status)})`).join(" · ")}</div>`;
      return html;
    },
  };

  // ---------- switching and refreshing ----------
  function renderNav() {
    nav.innerHTML = VIEWS.map(([key, label]) => `<button data-view="${key}" class="${key === view ? "on" : ""}">${label}</button>`).join("");
  }
  async function load() {
    clearTimeout(timer);
    if (OWN.includes(view)) return;
    const shown = view, parts = PARTS[shown], now = Date.now();
    const paint = () => {   // what's arrived so far; a slow part (Sessions scans every process) doesn't hold up the rest
      if (shown !== view) return;
      const html = parts.map(p => {
        const data = cache[p] && cache[p].data, title = parts.length > 1 ? `<div class="part-title">${esc(TITLES[p])}</div>` : "";
        const body = !cache[p] ? none("Loading…") : data && data.error && !Array.isArray(data)
          ? `<div class="err">Couldn't load this: ${esc(data.error)}</div>` : RENDER[p](data);
        return `<section>${title}${body}</section>`;
      }).join("");
      const top = panel.scrollTop;
      panel.innerHTML = `<div class="ptools">${TOKEN ? "" : '<form method="post" action="/logout"><button class="grow">Sign out</button></form>'}` +
        `<button class="grow" data-grow="1">${wide ? "⇥ narrower" : "⇤ wider"}</button></div>` + html;
      panel.scrollTop = top;
    };
    try {
      await Promise.all(parts.filter(p => !cache[p] || now - cache[p].at >= REFRESH[p]).map(async p => {
        const data = await get(p);
        cache[p] = { data, at: Date.now() };
        paint();
      }));
      paint();
    } catch (e) {
      if (shown === view) panel.innerHTML = `<div class="err">Couldn't reach Jarvis (${esc(e.message)}). Retrying…</div>`;
    }
    if (shown === view && !document.hidden) timer = setTimeout(load, Math.min(...parts.map(p => REFRESH[p])));
  }
  function show(next) {
    view = OLD[next] || next;
    if (!OWN.includes(view)) for (const p of PARTS[view]) delete cache[p];   // opening a tab always shows fresh data
    try { localStorage.setItem("jarvis-view", view); } catch (e) {}
    aside.classList.toggle("panel", !OWN.includes(view));
    aside.classList.toggle("chat", view === "chat");
    aside.classList.toggle("big", wide && !OWN.includes(view));
    if (!OWN.includes(view)) panel.innerHTML = '<div class="none">Loading…</div>';
    window.dispatchEvent(new CustomEvent("jarvis-view", { detail: view }));
    renderNav(); load();
    window.dispatchEvent(new Event("resize"));   // the map's width may have changed
  }
  nav.addEventListener("click", ev => { const b = ev.target.closest("button"); if (b) show(b.dataset.view); });

  // ---------- resizing: drag the panel's left edge; normal and "wider" each keep their own width ----------
  const main = aside.parentElement, grip = document.getElementById("grip");
  const widthVar = () => aside.classList.contains("big") ? "--aside-w-big" : "--aside-w";
  for (const v of ["--aside-w", "--aside-w-big"]) {
    try { const w = localStorage.getItem("jarvis" + v); if (w) main.style.setProperty(v, w + "px"); } catch (e) {}
  }
  let dragging = null;
  grip.addEventListener("pointerdown", ev => {
    ev.preventDefault();
    grip.setPointerCapture(ev.pointerId);
    dragging = { v: widthVar(), frame: 0 };
    document.body.classList.add("resizing");
  });
  grip.addEventListener("pointermove", ev => {
    if (!dragging) return;
    const w = Math.round(Math.max(260, Math.min(window.innerWidth - 320, window.innerWidth - ev.clientX)));
    main.style.setProperty(dragging.v, w + "px");
    dragging.w = w;
    cancelAnimationFrame(dragging.frame);   // the map redraws for its new size once per frame, not per mouse move
    dragging.frame = requestAnimationFrame(() => window.dispatchEvent(new Event("resize")));
  });
  const stop = () => {
    if (!dragging) return;
    try { if (dragging.w) localStorage.setItem("jarvis" + dragging.v, dragging.w); } catch (e) {}
    dragging = null;
    document.body.classList.remove("resizing");
    window.dispatchEvent(new Event("resize"));
  };
  grip.addEventListener("pointerup", stop);
  grip.addEventListener("pointercancel", stop);
  grip.addEventListener("dblclick", () => {   // back to the default width
    const v = widthVar();
    main.style.removeProperty(v);
    try { localStorage.removeItem("jarvis" + v); } catch (e) {}
    window.dispatchEvent(new Event("resize"));
  });

  panel.addEventListener("click", async ev => {
    const env = ev.target.closest("[data-env]"), connect = ev.target.closest("[data-connect]"), restart = ev.target.closest("[data-restart]");
    if (env || connect || restart) {
      const msg = panel.querySelector("#setup-msg");
      let body;
      if (env) {
        const box = panel.querySelector(`input[data-key="${env.dataset.env}"]`);
        if (!box || !box.value.trim()) return;
        body = { action: "env", key: env.dataset.env, value: box.value.trim() }; box.value = "";
      } else body = connect ? { action: "connect", service: connect.dataset.connect } : { action: "restart" };
      const r = await api("/setup", body);
      setupMsg = r.error || r.result || "";
      if (msg) msg.textContent = setupMsg;
      if (env && !r.error) { delete cache.setup; load(); }
      return;
    }
    if (ev.target.closest("[data-grow]")) {
      wide = !wide;
      try { localStorage.setItem("jarvis-panel-wide", wide ? "1" : "0"); } catch (e) {}
      return show(view);
    }
    const chat = ev.target.closest("[data-chat]");
    if (chat) { ev.preventDefault(); window.jarvisOpenChat?.(chat.dataset.chat); return; }
    const card = ev.target.closest("[data-agent]");
    if (card && agents[card.dataset.agent]) openDrawer(card.dataset.agent);
  });
  panel.addEventListener("toggle", ev => {
    const key = ev.target.dataset && ev.target.dataset.key;
    if (key) ev.target.open ? opened.add(key) : opened.delete(key);
  }, true);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) load(); });
  document.addEventListener("keydown", ev => {   // shift + 1-7 picks a view
    if (ev.target.tagName === "INPUT" || !ev.shiftKey) return;
    const i = "!@#$%^".indexOf(ev.key);
    if (i >= 0 && VIEWS[i]) { ev.preventDefault(); show(VIEWS[i][0]); }
  });

  // the header chip: how much of the plan's tightest window is used
  const chip = document.getElementById("claude-chip");
  chip.addEventListener("click", () => show("usage"));
  async function updateChip() {
    try {
      const s = await get("summary"), w = s.window;
      if (w) {
        chip.style.display = "inline-flex";
        chip.innerHTML = `Claude <span class="mini" style="--c:${pctColor(w.percent)}"><i style="width:${Math.min(100, w.percent)}%"></i></span><b>${Math.round(w.percent)}%</b>`;
        chip.title = `${w.name}: ${w.percent}% used, ${resets(w.resets)} (click for details)`;
      } else if (s.today) {
        chip.style.display = "inline-flex";
        chip.innerHTML = `Claude today <b>${n(s.today)}</b>`;
        chip.title = "Tokens used today by Jarvis, its agents and your Claude Code (click for details)";
      }
    } catch (e) {}
    setTimeout(updateChip, 60000);
  }

  try {
    wide = localStorage.getItem("jarvis-panel-wide") === "1"; view = localStorage.getItem("jarvis-view") || "today";
    if (!localStorage.getItem("jarvis-today-intro")) { view = "today"; localStorage.setItem("jarvis-today-intro", "1"); }  // Today is new: show it once
  } catch (e) {}
  view = OLD[view] || view;   // a tab saved before the tabs were merged
  if (!VIEWS.some(([k]) => k === view)) view = "today";
  window.jarvisShowView = show;
  show(view);
  updateChip();
})();
