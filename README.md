# Jarvis

## Brain

Open **Brain** to see, edit, pause or delete lessons. Choose an agent or project to limit a rule.
Try “I prefer concise answers” or tell a specific agent “For weekly reviews, always show drawdown first.”
Two “shorter, please” corrections at least ten seconds apart within two weeks can set a default.
Use “just this time” for a one-off. Pausing automatic learning still allows “remember this” with a lesson.

Agents can reuse fixed strategies after a revised search succeeds, a folder listing helps recover a
missing file, or a failed check passes after an edit. These signals show recovery and don't prove causation.
Jarvis stores lessons in local memory/learning.sqlite3. Relevant text goes to the active provider as context.
Keep secrets out of lessons. Removing a lesson leaves chat history, older facts and agent notebooks intact.
Learning grants no new permissions and does not retrain the model.

A voice assistant for your Windows PC. Say "hey Jarvis", then ask it to open apps, switch windows,
control media and volume, set timers, check system status, search the web, or work with files.

## How it works

| Part | Runs on | Notes |
|---|---|---|
| Wake word ("hey Jarvis") | Your PC | openWakeWord, offline |
| Speech to text | Your PC | faster-whisper `base.en`, offline |
| Understanding and tool use | Claude or Codex | Claude Code, Codex CLI, hybrid or Anthropic API |
| PC control tools | Your PC | `tools/` |
| Voice | Your PC | Windows' built-in voice, or ElevenLabs if you add a key |

Risky actions (closing apps, shutdown, restart, PowerShell, overwriting files) are always confirmed
with you first.

## Setup

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt
copy .env.example .env
```

Then choose how Jarvis connects in `.env`:

- `JARVIS_BACKEND=subscription` (default): uses [Claude Code](https://claude.com/claude-code), signed
  in with your Claude plan. Install it, run `claude` once and sign in with `/login`. Usage counts
  against your plan's limits. Jarvis keeps one Claude Code process running, so replies take about
  1 to 3 seconds.
- `JARVIS_BACKEND=api`: uses `ANTHROPIC_API_KEY` from console.anthropic.com, billed per request.

### Use Claude Code and Codex together on Windows

Install both CLIs and verify that `claude --version` and `codex --version` work.
Use a current Codex CLI with app-server support. In a **new PowerShell window**, sign in once:

```powershell
$env:CODEX_HOME = "$HOME\.jarvis-codex"
New-Item -ItemType Directory -Force $env:CODEX_HOME
codex login
codex login status
```

Choose ChatGPT. Close that window after login. Keep this profile dedicated to Jarvis
without extra tools, plugins or instructions. Jarvis uses a temporary working folder,
read-only sandbox, disabled shell and the existing Jarvis MCP bridge. It requires ChatGPT
authentication and does not pass your API keys to Codex. Usage counts against your plan.

Set `JARVIS_BACKEND=hybrid` in .env or Dashboard → Setup. Restart Jarvis **and the team
service** after changing settings. Existing .env files retain their mode. Use `codex` for
Codex throughout or `subscription` to return to Claude Code. The original `api` mode
keeps its Anthropic API conversation and Claude Code team.

| Hybrid setting | Default | Applies to |
| --- | --- | --- |
| JARVIS_DEFAULT_PROVIDER | claude | Conversation, general and standing agents |
| JARVIS_CODING_PROVIDER | codex | Coder agents in the existing project workspace |
| JARVIS_REVIEW_PROVIDER | claude | Reviewer agents |
| JARVIS_BACKGROUND_PROVIDER | claude | Background jobs |

Override an individual agent with e.g. `JARVIS_AGENT_FRANK_PROVIDER=codex` (uppercase name,
replace runs of punctuation or spaces with underscores). Optional `JARVIS_CODEX_MODEL` and
`JARVIS_CODEX_EFFORT` select the model and default reasoning effort. Task depth takes priority.

Try text mode first. Say or type **Switch to Codex**, ask a question, then **Switch to Claude Code**.
You can also right-click the tray icon or use Dashboard → Setup → Use Codex / Use Claude Code.
Ask **Which model are you using?** to check. This changes the conversation until restart or another switch. A coding assignment goes to
the coder's provider regardless of conversation mode. Quick local commands still run locally.
Setup reports CLI availability. Usage labels Codex token totals by worker. Plan limits and
the process list remain Claude-specific.

Switching sends recent conversation, saved facts and current window context to the selected
provider. Each agent receives its own task context and permitted tools. Optional
`JARVIS_AUTO_FALLBACK=true` allows one handover on a recognized quota error in hybrid mode.
It shares context with the other provider and keeps that provider for this session.
After any tool call or streamed text in the turn, or on cancellation or uncertain failure,
Jarvis stops instead of retrying with the other provider. Check progress before resuming.


## Running

```bash
.venv/Scripts/python.exe main.py          # voice mode
.venv/Scripts/python.exe main.py --text   # type instead of talking
```

Say "hey Jarvis" to start a conversation, then just keep talking: after each reply Jarvis listens
for your next request without the wake word. It goes back to waiting for "hey Jarvis" after 10
seconds of quiet, or when you say "that's all" or "go to sleep" (you'll hear a low beep). Say
"hey Jarvis" while it's talking to cut it off. Say "goodbye" or press Ctrl+C to quit.

**Turning voice activation off:** say "stop listening", untick "Voice activation" on the tray icon, send `/voice off`
on Telegram, or type "stop listening" in the dashboard. Jarvis then ignores the microphone (the tray icon turns grey)
until you turn it back on the same ways (`/voice on`, the tray, or "start listening" in the dashboard), even after a
restart; Telegram and the dashboard keep working. To never use the microphone at all, set `JARVIS_VOICE=off` in
`.env` (phone and dashboard only; needs Telegram set up).

Jarvis can also set reminders ("remind me tomorrow at 9 to email Professor Lee"). They're kept in
`memory/reminders.json`, and any that came due while Jarvis was off are announced when it starts.

## Email and Discord

Jarvis can send and read Gmail and Discord ("email Mom that I'll be late", "any new emails?",
"what's new in the study group?"). Every send is read back to you and needs a yes. Messages it reads
are passed to Claude marked as untrusted, so instructions hidden inside them aren't followed.

- **Gmail:** turn on 2-Step Verification, create an app password (Google Account > Security > App
  passwords), and put `GMAIL_ADDRESS` and `GMAIL_APP_PASSWORD` in `.env`. Reading uses IMAP, which is
  on by default for Gmail; nothing gets marked as read.
- **Discord channel (send only):** in a server you manage, Channel settings > Integrations > Webhooks >
  New Webhook > Copy URL, then set `DISCORD_WEBHOOK_URL`. Say "post to my channel".
- **Discord bot (send, DM and read):** at discord.com/developers create an application, add a Bot, copy
  its token into `DISCORD_BOT_TOKEN`, and turn on **Message Content Intent** (needed to read messages).
  Invite it to your server (OAuth2 > URL Generator > `bot` scope, with Send Messages and Read Message
  History). People must share a server with the bot to get DMs from it. It sends as the bot, not as you.

Names are looked up in `contacts.json` (copy `contacts.example.json`), or just tell Jarvis "save Mom's
email as ...". Discord IDs come from right-clicking a user or channel with Developer Mode on (Discord
Settings > Advanced).

## Agent team

Ask Jarvis to put agents on a bigger job ("get a researcher and a writer on a report about home batteries").
Each agent is its own Claude conversation with a role; they message each other, ask you when they need a
decision, and finish with a report. Say "open the dashboard" to watch them live. It also opens on its own when
you start Jarvis, but not after restarts or updates (`JARVIS_OPEN_DASHBOARD=off` stops that). Agents give a direct
link for everything they find online and can read web pages (read only: they never sign in, fill in forms or book).

The team runs in its own process (`team_service.py`), which Jarvis starts when it isn't running and which
keeps going after Jarvis turns off, so agents carry on working and talking to each other. Agents, their
conversations and every message are saved in `memory/team/`, so they also pick up again after a restart.
Jarvis can read every message the agents sent or received ("what has the team been saying?"), and when it
comes back on it tells you what the team sent while it was away. To have the team start at sign-in even
when Jarvis doesn't: `.venv/Scripts/python.exe startup.py install-team`.

**One chat on your phone (the default):** your agents write to you in the same Telegram chat you use for Jarvis:
their questions, Yes/No approvals (with buttons), finished results, problems, and the specialists' reports.
Swipe-reply to an agent's message to answer that agent, or just ask Jarvis ("tell the Trade Analyst I'm off
Friday") and he passes it on. Agents talking to each other and their step-by-step updates stay on the dashboard,
so the chat only has what's for you. Replies and taps are read by Jarvis's bot, so they reach the team while Jarvis
is on (Telegram keeps them until he's back; an approval still left unanswered after 10 minutes counts as No).

**Each agent's own Telegram chat (optional):** set `TEAM_TELEGRAM_LAYOUT=topics`, create a second bot with @BotFather and put its token in
`TEAM_TELEGRAM_BOT_TOKEN` (it also needs `TELEGRAM_ALLOWED_USER_ID`). Make a Telegram group, turn on Topics in
its settings, add the bot as an admin that can manage topics, and send `/setup` in the group. Every new agent
then gets its own topic with its task, messages, updates and result; whatever you write there goes to that
agent, and approvals have Yes/No buttons. The "All messages" topic shows everything agents say to each other.
`/new Name | role | task` starts an agent from Telegram, even while Jarvis is off; `/team`, `/stop` and
`/result` do what they say. The topics group also works while Jarvis is off.

**Coders:** for programming, Jarvis starts coder agents ("get two coders on adding dark mode to my site").
List the repositories they may work on, and the checks they may run (tests, lint), in `code_repos.json` (copy
`code_repos.example.json`), and put a GitHub token in `GITHUB_TOKEN` (fine-grained, with Contents and Pull
requests read/write on those repositories). Each coder works in its own copy of the repository
(`memory/team/worktrees/`) on its own `agents/...` branch, so several can work at once and your own checkout is
never touched. They can only change files in that copy and only run the listed checks. When done they push and open
a pull request; the Reviewer reads it, runs the checks, comments, and merges it into main once it's good (it only
merges the team's own pull requests, never with failing checks or conflicts). Set `JARVIS_AGENT_MERGE=ask` to
approve each merge from your phone first. From Telegram: `/code repo | task`.

**Standing agents:** specialists that stay on the team for good, defined in `agents/` (one file per agent, e.g. `agents/rusty.json`). They never
finish: each message or scheduled job is a new piece of work, and between jobs nothing runs, so they cost nothing
while idle. Each keeps a notebook (`memory/team/notebooks/`) as its long-term memory, writes to you in your Jarvis
chat (or its own topic with the topics layout), and doesn't count towards the 5-agent limit. Reply to one of its
messages, or talk to it through Jarvis ("tell my Trade Analyst I'm taking Friday off").
A scheduled job can have a free check first (`"only_if"`: `new_emails`, `trades_today`). When it finds nothing to do,
the job is skipped without waking Claude. An agent can also run on a cheaper model (`"model": "haiku"`).

- **Ghostwriter** learns how you write from your sent Gmail and checks your inbox 5 times a day. Each reply it
  drafts comes to its topic with Send / No buttons and is only sent if you tap Send. Needs Gmail set up.
- **Trade Analyst** reads your TradeLog trades and journal (read only): a recap after the close on days you
  traded, and a deeper weekly review on Saturday mornings. Needs the four `TRADELOG_*` settings in `.env`.
- **Portfolio Advisor** keeps the holdings you tell it about ("I bought 10 NVDA at 120"), gets prices from Stooq,
  and reviews your portfolio every Sunday at 6 PM.
- **Real Estate Advisor** helps you plan a Section 8 and Airbnb business on demand, and keeps your plan in its notes.
- **Job Hunter** learns your resume and what you want, searches three times every weekday (8:30, 12:30, 5:30:
  Adzuna, remote boards, your target companies' own job boards and the web) and only messages you about strong
  matches (8/10 or better), so you can apply early. For a job you pick, it writes a tailored cover letter and resume
  changes into `Documents\Jarvis\Jobs\`; you submit the application. It tracks every application and reminds you
  to follow up. Optional: a free Adzuna key in `.env` for broader search.
- **Travel Planner** is your travel deal expert. It compares flights and stays (hotels, Airbnbs, rentals) in cash,
  points or both, working out cents per point for every points option, and knows the Chase and Amex transfer partners
  and sweet spots. Every morning it scans flight-deal and points-news feeds and tells you only when something is
  worth it: a new Chase or Amex transfer bonus that makes a trip you want cheaper, or a great fare or award to a
  place on your wishlist, with the numbers and exact steps to book. It keeps your points balances and wishlist, and
  re-checks prices on trips you watch. It never books, pays or transfers points: you do.
- **Video Editor** makes TikToks and Reels from your footage: a strong hook, fast cuts, bold captions in the safe
  zone, captions and hashtags to post with. For bigger jobs (several clips from one long video) it splits the work
  between up to 3 helpers that cut at the same time, then checks and hands you all of them.
- **Chef** plans your breakfast, lunch and dinner. Each morning at 7:30 it suggests three meals: some favourites,
  some new ideas. It writes recipes with exact amounts and steps, and saves every one to your cookbook. It remembers
  your allergies and restrictions, the foods and ingredients you like and hate, and how each recipe went, so its
  ideas get more tailored over time. It refuses to save a recipe with an ingredient you're allergic to, and flags
  saved recipes if you add an allergy later. It can add ingredients to your grocery list.

Specialists only ping you when something needs you: a question, a Yes/No approval, a finished result, or a scheduled
report with something worth telling you (a check that finds nothing stays silent). Everything else (agents talking
to each other, status changes) still shows in the group and on the dashboard, but arrives silently.

Change an agent's instructions or schedule in its own file in `agents/`, then send `/restart team`. Set `"enabled": false` to turn
one off. `/stop` in an agent's topic pauses it until the team restarts. They give information and analysis, not
financial, legal or tax advice.

**Reviews:** when an agent writes files or runs commands, a Reviewer agent (started automatically, read-only)
checks that work for safety, correctness and efficiency before the agent can hand it in, and sends back
anything to fix; after 3 rounds the open concerns go in the agent's report.

## Jarvis checks himself

When something Jarvis needs stops working, he tells you once on Telegram (and in the dashboard's feed) with the
exact fix, and again when it works. Claude being signed out or at its usage limit is noticed the first time it
happens, by Jarvis or an agent; Telegram, the agent team, Tailscale and the dashboard's phone link, Google Calendar
and Spotify are checked when Jarvis starts and every hour. Send `/health`, or ask him to "check yourself", for the
full list any time. Without Claude, the offline brain only does simple things (apps, volume, music, timers) and
says so instead of guessing.

## The dashboard as an app

The dashboard's **Chat** tab is the main way to use Jarvis: a conversation with him and with each agent, with
flights and other lists as boxes, screenshots and files inline, approvals with Yes/No, and a "needs you" bar on top.
The box at the bottom takes the same /commands as Telegram. 🎙 records a voice message in the browser (transcribed on
the PC); 🔔 turns on pop-up notifications; 🔊 reads replies aloud; 🔍 searches everything said or written. The
**Setup** tab shows every connection with its fix and saves keys to `.env` (only the settings it lists).

Install it as an app for its own window and taskbar icon: in Chrome or Edge, ⋮ > Cast, save and share > Install
page as app (or the install icon in the address bar); on a phone, Share > Add to Home Screen. The microphone and
notifications need the https Tailscale address or http://127.0.0.1 on the PC itself.

## The dashboard from your phone

The dashboard only listens on the PC itself. To open it from your phone anywhere, put it on your own private
network with [Tailscale](https://tailscale.com) (free): install it on the PC and your phone and sign in to both
with the same account, then set `JARVIS_DASHBOARD_URL=auto` in `.env` and restart Jarvis. He finds this PC's
Tailscale address himself (like `https://my-pc.tail1234.ts.net`) and serves the dashboard there
(`tailscale serve --bg 8765`), and checks it every hour: if the PC's Tailscale name changes, he serves it under the
new one and sends you the new link. (An address like `https://my-pc.tail1234.ts.net` in `JARVIS_DASHBOARD_URL` works
the same way.) Send `/dashboard` to your Jarvis bot (or ask Jarvis to "send me the dashboard link") to get the link. Only your own devices on
Tailscale can reach it, and the link carries a secret key that stays the same across restarts; keep it private,
since the dashboard can give Jarvis commands. To change the key, delete `memory/dashboard_token` and restart. The
dashboard runs while Jarvis is on; when Jarvis is off, agents' messages still reach your Telegram chat (or topics).

**From any browser (a live website):** to open it on a computer that isn't yours, or share nothing but a
password, set `JARVIS_DASHBOARD_PASSWORD` in `.env` to a long password and run `tailscale funnel --bg 8765` instead
of `tailscale serve` (Funnel puts the same `https://...ts.net` address on the public internet, with HTTPS). Anyone
opening the address gets a sign-in page; after 5 wrong passwords sign-in pauses for 15 minutes, and Jarvis tells
you about wrong tries in the dashboard's feed. Signing in lasts 30 days on that browser (delete
`memory/dashboard_sessions.json` to sign everyone out). The secret link from `/dashboard` still works without the
password. Since the dashboard can give Jarvis commands, use a password you don't use anywhere else, or keep to
`tailscale serve` if you only need your own devices.

**The panel's tabs** (right side, or below the map on a phone; Shift+1-7 switches): **Feed** is the live
activity log; **Tasks** what each agent is doing right now, background tasks, scheduled jobs and reminders;
**Sessions** your Claude Code sessions on the PC (active now and recent, with tokens) and Jarvis's own; **Usage**
your plan's 5-hour and weekly limits, tokens per day and who used them; **Projects** Jarvis, your code repos,
projects and any folder you've used Claude Code in, with commits, open pull requests, agents and sessions on each;
**PC** CPU, memory, disk and the busiest processes, with Jarvis's own marked; **Memory** what Jarvis remembers,
your lists, reminders and each agent's notebook. The chip in the header shows your tightest plan limit.

**Sending files:** attach files to a command with 📎 next to the command box, by dropping them on the page, or by
pasting an image into the box; they show as chips until you press Send. They're saved in `Downloads\From phone`
(like files sent on Telegram, never overwriting anything; up to 50 MB each) and Jarvis is told where they are. An
agent's drawer has the same 📎 for files meant for that agent.

## Starting with Windows

```bash
.venv/Scripts/python.exe startup.py install     # start Jarvis when you sign in
.venv/Scripts/python.exe startup.py uninstall   # stop doing that
```

At sign-in Jarvis runs in the background (`main.py --tray`) with an icon by the clock: right-click
it to mute the microphone, open the log (`memory/jarvis.log`), or quit. Only one Jarvis runs at a
time; starting another says it's already running.

## If Jarvis doesn't hear you

Run the microphone test and say "hey Jarvis" when each mic is tested:

```bash
.venv/Scripts/python.exe mic_test.py
```

Then in `.env`:

- `JARVIS_MIC`: the mic to use, by number or part of its name (e.g. `Blue Snowball`).
- `JARVIS_WAKE_THRESHOLD` (default 0.5): lower it if "hey Jarvis" isn't picked up; raise it if Jarvis
  wakes up on its own.
- `JARVIS_SPEECH_THRESHOLD` (default 0.015): lower it if Jarvis says `[nothing heard]` after waking.

Turning up the mic's input volume in Windows Sound settings works better than lowering thresholds.
After each recording Jarvis prints a line like `[mic] recorded 2.3s, loudest 0.012` to help tune these.

## Other settings

- `JARVIS_FOLLOWUP_SECONDS` (default 10): how long Jarvis waits for a follow-up before needing
  "hey Jarvis" again. `0` = say it every time; `-1` = stay listening until you say "that's all".
- `JARVIS_FILE_FOLDERS`: folders Jarvis may read and write without asking, separated by `;`.
  Default: Desktop, Documents, Downloads, Pictures, Music, Videos (including OneDrive copies).
  Anything else is confirmed with you first.

- `JARVIS_MODEL`: in subscription mode an alias like `sonnet` or `opus` (default `sonnet`); in API
  mode a full model ID (default `claude-sonnet-5-5`).
- `JARVIS_EFFORT`: subscription mode only, `low` (default, fastest) up to `max`.
- `JARVIS_REFRESH_AT_TOKENS` (default 60000): once a conversation is this big, Jarvis starts a fresh one in a
  quiet moment (with the recent turns replayed), because every step re-reads the whole thing.
- `JARVIS_STALL_S` (default 300): how long Claude Code may go silent before a step counts as stuck. Time spent in
  Jarvis's own tools (tests, renders, transcribing, waiting on your approval) doesn't count. A stuck agent starts
  afresh and carries on, up to twice, before it gives up; agents get up to 2 hours per step, your conversation 15
  minutes.
- `JARVIS_CAVEMAN`: a test of [Caveman](https://github.com/JuliusBrussee/caveman) (terse replies to save tokens). `test` (default): for `JARVIS_CAVEMAN_DAYS` days (default 3) each Claude session randomly has it on or off, the dashboard's Usage tab compares them, and the results go to your phone when it ends. `on` keeps it on; `off` skips it.
- `ELEVENLABS_API_KEY` / `ELEVENLABS_VOICE_ID`: a more natural voice.

## Finding flights

Ask Jarvis for flights ("cheapest way to London in August, 7 nights", or with no dates for the cheapest time to go)
and Turk, the travel specialist, checks every day of the range in one step (team/flights.py), without Claude reading
each date: Google Flights' price calendar for the lowest fare per day, then live offers straight from the airlines
through [Duffel](https://duffel.com) for the cheapest days and any the calendar missed. Nonstop flights win, then the
fewest connections, and connections need enough time: at least an hour, two when landing in the US from abroad or
changing terminals; layovers over six hours or overnight are flagged. Then Turk prices the points options and replies
with a short list and a pick. Home is New York (NYC) unless you say otherwise.

For live prices, make a free Duffel account and a live access token (app.duffel.com > Developers > Access tokens)
and put it in `.env` as `DUFFEL_ACCESS_TOKEN`. Jarvis only ever searches with it: the code has no way to book or pay.
Without it, Turk uses the calendar alone. The calendar isn't an official Google feature, so if it stops working the
live search covers every day instead.

## Watching videos

Jarvis and every agent can watch a video: a YouTube, TikTok, Instagram, X or other link, or a file on the PC
("what happens in this video?", "summarize this lecture from 20:00"). `watch_video` (`tools/watch.py`) works like
the popular claude-video and claude-real-video projects:
- **Frames:** taken from across the video, more where the shot changes, labelled with timestamps.
- **Speech:** the video's own captions when it has them, otherwise a transcript made on the PC with faster-whisper.
- **Long videos:** the first look is an overview; ask again with a start and end time to zoom into a part.

Links are downloaded with yt-dlp at up to 720p and kept for a week. YouTube also needs Node.js or Deno on the PC
(`winget install OpenJS.NodeJS.LTS`).

## What's changed and what's planned

The dashboard's Changes tab lists what's changed in Jarvis and what's planned (`changes.json`). At 9am Jarvis
posts a short morning report in the dashboard feed, when something's new (`JARVIS_MORNING_REPORT=08:30` moves
it, `off` stops it). A planned item can carry a setup job Jarvis runs himself at its time, or as soon as he's on
after that: `"run": ["update", "addons"]` installs the newest Jarvis and runs `setup_addons.py`, then reports on
the dashboard and your phone.

## Claude Code add-ons

`python setup_addons.py` (add `--dry-run` to preview) sets up your own Claude Code with:

- **Skills and plugins:** Anthropic's document and example skills (Word/PDF/PowerPoint/Excel, skill-creator,
  mcp-builder), Superpowers, code-review, hookify and pyright-lsp (it installs Pyright too).
- **Context7:** current library docs.
- **GitHub MCP server:** asks for a read-only token.
- **ccstatusline:** in the status line.
- **Two hooks** (`claude_hooks.py`):
  - Jarvis says aloud (and on the dashboard) when Claude Code is waiting on you;
  - a guard blocks recursive deletes of a drive, your home folder or Windows.

Jarvis's own Claude Code sessions don't load any of this: hooks are off and skills and other MCP servers are
excluded, so they cost him nothing. Google Workspace connectors are turned on at claude.ai > Settings > Connectors.

Agents:
- **Market data:** with `ALPHAVANTAGE_API_KEY` in `.env` (free), Trade Analyst and Portfolio Advisor get market
  news with sentiment, technical indicators and company fundamentals. Answers are cached for 6 hours to stay
  within the free quota.
- **Web pages that need JavaScript:** Job Hunter's and Travel Planner's page readers open them in a fresh headless
  Chrome, never a signed-in profile.

## Reviewing changes to Jarvis

`REVIEW.md` is the checklist for changes to this code (safety first, then correctness and efficiency).
`.github/workflows/claude-review.yml` has Claude review every pull request against it once the PR is out of
draft. It needs one repository secret: run `claude setup-token` and add the token as `CLAUDE_CODE_OAUTH_TOKEN`
(Settings > Secrets and variables > Actions). Without it the review step is skipped.

## Layout

- `main.py`: voice and text loops, confirmations
- `brain.py`: routes conversations and workers to Claude or Codex
- `mcp_server.py`, `tools/bridge.py`: connect Claude Code and Codex to Jarvis tools
- `tools/`: everything Jarvis can do (`registry.py` lists them)
- `team_service.py`, `team/`: the agent team, its message log and its Telegram topics; `team/client.py` is
  Jarvis's side of it
- `dashboard/`: the live agent dashboard
- `voice/`: microphone, wake word, speech to text, text to speech
- `memory/`: conversation history (`history.json`, not committed)
