# Context Vault (ctxvault)

One shared memory, chat history, task board and skill library for all your AI tools and accounts: Claude, ChatGPT, Antigravity, Qwen Code, Cursor and more. Local SQLite, exposed over MCP, with a CLI and a browser dashboard. Runs on Windows, macOS and Linux. Nothing leaves your computer unless you turn on sync or a public link.

## Start

```bash
pip install ".[crypto]"       # from this folder, Python 3.10+
ctxvault connect all          # asks before editing each tool's config, and saves a backup
ctxvault dashboard            # board, memory, skills, chats, messages, connections
ctxvault rules path/to/repo   # tells every agent in that repo to use the shared board (AGENTS.md)
ctxvault doctor               # checks the vault, and that the MCP server really answers
```

If `ctxvault` is not found, use `python -m ctxvault` instead.

## Connect your tools

| Tool | How |
|---|---|
| Claude Code, Claude Desktop, Cursor, Antigravity, Qwen Code, Codex, Gemini CLI, VS Code, Windsurf | `ctxvault connect TOOL --account NAME`. `connect list` shows the state, `--print` only shows the entry |
| ChatGPT, claude.ai (web and phone) | `ctxvault connector add NAME --client chatgpt --public-url https://your-host`, then add the printed link as a custom MCP server with no authentication |
| Another computer | the same link: `ctxvault connect TOOL --url LINK` |

Add `--read-only` to `connector add` for a link that can look but not change anything.

ChatGPT and claude.ai run in the cloud, so they need `ctxvault dashboard` (or `serve-http`) running behind a public https address, such as a Cloudflare Tunnel to port 8765. Whether your ChatGPT plan allows custom servers that can write depends on OpenAI.

### Several accounts

- Signed in to a tool with another login? `ctxvault use work --client cursor`. No config edit or restart.
- Two logins of one tool side by side: give each its own config folder (`CLAUDE_CONFIG_DIR`, `CODEX_HOME`) and connect with `--account NAME --pin`.
- Everything is recorded as account/tool, for example `work/cursor`.

## The shared board

An agent calls `start_session` (who am I, messages, open tasks, project context), then `claim_task`. A claim is exclusive: two agents using the same vault cannot get the same task. It lasts 2 hours, renews when the agent updates or comments, and then the task is free again. Tasks have a project, priority, labels, dependencies, a review state, comments and a full history.

From a terminal: `ctxvault task add "Title" --project shop --priority 1`, `task claim`, `task comment ID "text"`, `task done ID "result"`, `ctxvault tasks`.

Exclusive claims need one shared vault (one computer, or links to it). Devices that only sync copies can claim the same task before they sync; the latest change wins.

## Shared skills

A skill is a folder with a `SKILL.md`: instructions that agents follow for one kind of work. Add it once and every connected tool can use it.

```bash
ctxvault skills library                      # 22 popular public skills, Modern Web Guidance included
ctxvault skills add modern-web-guidance      # download it from GitHub at the pinned version
ctxvault skills show modern-web-guidance     # read it first
ctxvault skills share modern-web-guidance    # now every tool and account can use it
ctxvault skills suggest react                # most used in your vault, then popular public ones
ctxvault skills add ./my-skill --share       # your own folder
ctxvault skills add owner/repo --skill NAME  # any public GitHub skill (not reviewed by us)
ctxvault skills install NAME --client cursor # also copy it into that tool's own skills folder
```

The dashboard has the same under **Skills**.

- Agents see shared skills in `start_session` and open them with `use_skill`. They can save new ones with `save_skill`, but only you can share a skill, and an agent cannot change one you already shared.
- Suggestions put skills used by the most of your tools and accounts first (last 90 days). These counts stay in your vault and the devices you sync; nothing is reported to us or anyone else. The public ranking uses install counts from [skills.sh](https://skills.sh), as of 2026-12-28.
- The library stores links, licences and pinned commits, not copies. We read the main instructions of each skill and scanned its other files. Some skills run other software, and the library notes say so: Modern Web Guidance runs the newest `modern-web-guidance` npm package, which a pin does not cover.
- Refused: skills with hidden characters, unsafe paths, keys, or more than 400 files or 3 MB. Skills that arrive in an imported file are never shared until you say so, even from your own backup.
- `install` works for Claude Code, Cursor, Qwen Code, Codex and Antigravity, and never replaces a folder it did not create. The folder locations were not checked inside each app.

## Keep chats and resume them anywhere

```
ctxvault capture                 # asks once per tool, then copies its chats
ctxvault resume                  # the latest chat of this folder, with its last messages
ctxvault resume --conv ID --at 12    # go back to message 12 and continue from there
ctxvault resume --text           # as text, to paste into a tool that is not connected
ctxvault checkpoint "Cart works" "Write the payment test"
```

In a connected tool, say "resume" or "resume ctxvault chat ID". The dashboard has **Resume from here** on every message.

- New messages are copied every minute while the dashboard runs, and whenever a session starts or resumes. A chat that was cut off by a crash or a usage limit is picked up too.
- A checkpoint holds the goal, what is done and the next step. Agents are told to save one after each milestone and before they stop, and `start_session` shows the latest one.

| Tool | How its chats get into the vault |
|---|---|
| Claude Code, Codex, Antigravity | copied automatically; checked against real chats on Windows |
| Gemini CLI, Qwen Code | copied automatically; written from their published source code, not tried with the real apps |
| Cursor, VS Code, Windsurf, Claude Desktop | no chat file we can read reliably: only what the agent saves (checkpoints, `save_transcript_chunk`) |
| ChatGPT, claude.ai | import the official export (`import-chatgpt-export`, `import-claude-export`), or what the agent saves over the link |

What is copied: your messages and the assistant's answers. Tool output, file contents, images and hidden reasoning are not, so the next agent should look at the files again. Resuming starts a chat in the new tool with this context; it does not reopen the old window.

Privacy:

- Nothing is read until you turn a tool on. `ctxvault capture --off TOOL` stops it, `ctxvault capture --skip PROJECT` leaves a project out.
- Every account and link you connect can read saved chats. `ctxvault chat private ID` limits one to its own account and keeps it out of the hosted account. Folder and Turso sync still carry it to your own devices, so encrypt those.
- `ctxvault chat rm ID` deletes a chat here and, after a sync, on your other devices and in Turso. A copy already uploaded to the hosted account is not erased by this.
- Known key formats (about 45 services), and passwords and tokens in `.env` lines, JSON, headers, cookies, commands, links and phrases such as "the password is ..." are removed before saving. Tasks and messages are cleaned too. This is best effort: a plain word used as a password cannot always be recognised.
- `ctxvault scrub` applies the current rules to everything saved earlier.

## Permissions (nothing is touched without asking)

Every read or write outside the vault, and every edit to another app's config, needs a grant.

- In a terminal, ctxvault asks: **once / always / no**.
- The MCP server and hooks cannot prompt, so they only use grants you made earlier. Otherwise they refuse and print the exact `ctxvault grant ...` command.
- `ctxvault grants` lists grants, `ctxvault revoke <kind> <path>` removes one, `ctxvault audit` shows every allow/deny.
- Kinds: `read`, `write`, `config`, `network`. A grant on a folder covers files inside it.

## Use

| Command | What it does |
|---|---|
| `ctxvault save "title" "body" [--scope project]` | save a memory |
| `ctxvault recall "query"` | search memories |
| `ctxvault history "query"` | search raw chat transcripts |
| `ctxvault resume [--conv ID] [--query Q] [--at N] [--text]` | continue a saved chat, also from an earlier message |
| `ctxvault capture [TOOL] [--list] [--off TOOL] [--skip PROJECT]` | copy chats from the AI tools on this computer |
| `ctxvault checkpoint "state" "next step"` | save the point to resume from |
| `ctxvault chat private\|shared\|rm ID` | hide, show or delete a saved chat |
| `ctxvault handoff` | paste-ready session handoff |
| `ctxvault bootstrap [path]` | scan a project into an architecture memory |
| `ctxvault ingest-claude-code` | import local Claude Code sessions |
| `ctxvault import-claude-export conversations.json` | import a claude.ai data export |
| `ctxvault import-chatgpt-export conversations.json` | import a ChatGPT data export |
| `ctxvault ingest-codex` | import local Codex sessions |
| `ctxvault export out.zip` / `import in.zip` | zip, json, jsonl or sqlite; checksummed, idempotent |
| `ctxvault export-md folder` | one Markdown file per memory |
| `ctxvault accounts` / `accounts add NAME --label L` | list or register accounts |
| `ctxvault conversations [--account NAME]` | list chats, optionally for one account |
| `ctxvault switch NAME` | brief of another account's latest chats, to continue on this one |
| `ctxvault sync <shared-folder>` | merge between devices via Dropbox/OneDrive/Syncthing/NAS |
| `ctxvault serve-http [--port 8765]` | remote MCP over HTTP with a bearer token (put it behind your own HTTPS tunnel/host for claude.ai) |
| `ctxvault gui` | desktop window (Linux needs `python3-tk`) |

Data lives in `%LOCALAPPDATA%\ctxvault` (Windows), `~/Library/Application Support/ctxvault` (macOS), `$XDG_DATA_HOME/ctxvault` (Linux). Override with `CTXVAULT_HOME`.

## Multiple accounts

All accounts share one store; nothing an account saved is lost or overwritten when you switch.

- **Shared** memories (default) are visible to every account. **Private** memories (`--private`, or `visibility="private"`) are only visible to the account that saved them.
- Other accounts' chats stay intact and attributed. Use `ctxvault conversations --account work`, then `ctxvault resume --conv ID` or `ctxvault switch work` to carry one on from the active account. Claude can do the same with `list_accounts`, `list_conversations`, `continue_from_account`.
- Limit: a chat can't be written back into another account's native claude.ai chat list; it is loaded into the new chat as context.
- Private is a convenience filter, not encryption: anyone with the database file can read everything.

## Messages and the split gate

- `send_message` / `read_inbox`: persistent agent-to-agent messages (`*` broadcasts), so a crashed or switched-account session can resume.
- `plan_split`: a model proposes `{divisible, subtasks[...]}`; ctxvault validates it with fixed rules (at least 2 independent subtasks, disjoint files, at least 30% estimated saving after coordination overhead) and logs the decision. It defaults to not splitting. The model that proposes plans and the subagent launcher belong to Mesh, which is not in this repo.

## Hosted account, cloud sync and claude.ai (kunalyadav.co.in/context-vault)

```bash
ctxvault cloud signup      # or: ctxvault cloud login  (a 6-digit code is emailed to you)
ctxvault cloud sync
ctxvault cloud connector   # personal MCP URL to add as a custom connector in claude.ai
```

Uses the shared ByteLabs account (same as Markdown Editor and Diagram Studio). `ctxvault cloud status`, `revoke` and `logout` manage it. Set `CTXVAULT_CLOUD_ENCRYPT=1` and `CTXVAULT_PASSPHRASE` to upload ciphertext only; encrypted rows are then not searchable from claude.ai. Backend source lives in the website repo (`functions/api/ctxvault`, `migrations/0021_ctxvault.sql`). The hosted service does not store the task board or skills yet; sync those through a folder, Turso or your own server. `tests/live_cloud_check.py` is damaged and needs to be restored or rewritten.

## Turso cloud sync

Set `CTXVAULT_TURSO_URL` and `CTXVAULT_TURSO_TOKEN` in your environment (never in files), grant the host once (`ctxvault grant network <your-db>.turso.io`), then `ctxvault turso sync` (or `push` / `pull`). It uses Turso's documented HTTP pipeline API with a bearer token, compares versions row by row, merges last-write-wins by timestamp, propagates deletions, and with `CTXVAULT_TURSO_ENCRYPT=1` stores only ciphertext in the cloud. Tested against a local fake that implements the documented protocol, not yet against a real Turso database.

## Mesh

`ctxvault mesh "task"` (or the `mesh_run` MCP tool): a planner model proposes a split, the fixed gate approves it (default: no split), subagents run in parallel only if approved, and a reviewer merges. Needs `OPENROUTER_API_KEY` and `ctxvault grant network openrouter.ai`. Tested with a scripted fake model; not run against real models.

## Deploy the HTTP endpoint

```bash
docker build -t ctxvault .
docker run -d -p 8765:8765 -v ctxvault-data:/data -e CTXVAULT_TOKEN=<long-random> ctxvault
```

Put TLS in front (Caddy, nginx or a Cloudflare Tunnel) and add `https://<your-host>/mcp` as a custom connector in claude.ai with the bearer token.

## Project website and account dashboard

The product page is kunalyadav.co.in/context-vault and the account dashboard is kunalyadav.co.in/account (profile, password, connectors, delete). Both are pages of the website repo (`src/pages/context-vault.js`, `src/pages/account.js`, `src/components/account.js`). Sign-in codes for Context Vault are sent from ctxvault@kunalyadav.co.in.

## Backups and health

- The vault is backed up once a day, and before every upgrade and restore. The newest 7 copies are kept in `backups` inside the vault folder.
- `ctxvault backup` makes one now. `ctxvault restore` lists them, `ctxvault restore NAME` puts one back and saves the current state first, so a restore can be undone.
- `ctxvault doctor` checks the database, the search index, backups, disk space, every tool's config, and starts the MCP server and calls it as an AI tool would. `doctor --fix` rebuilds the search index.
- Backups are on the same disk. For protection against a lost computer, use `ctxvault export vault.enc` or a sync target.
- An older ctxvault refuses to open a vault that a newer one has upgraded, instead of damaging it. Update every tool's install together.

## Encryption

`pip install ctxvault[crypto]`, set `CTXVAULT_PASSPHRASE`, export to a `.enc` path. Uses scrypt + Fernet from the `cryptography` package. The live database itself is not encrypted.

## MCP tools

MCP is the way in for every tool: local ones start `ctxvault serve` (stdio), remote ones use the link (Streamable HTTP). Tools that only read are marked as such, so apps can run them without asking each time; those that delete are marked too. Failures are returned as MCP errors. Answers are capped at 60,000 characters.

Prompts, shown as commands by apps that support them: `resume`, `checkpoint`, `start` (in Claude Code: `/mcp__ctxvault__resume`).

`start_session`, `claim_task`, `comment_task`, `update_memory`, `status`, `send_message`, `read_inbox`, `task_board`, `list_skills`, `use_skill`, `suggest_skills`, `save_skill`, `plan_split`, `mesh_run`, `turso_sync`, `project_context`, `list_projects`, `vault_tree`,
`list_accounts`, `list_conversations`, `continue_from_account`, `save_memory`, `recall`, `list_recent`, `search_history`, `resume_conversation`, `save_checkpoint`, `save_transcript_chunk`, `handoff`, `bootstrap_project`, `forget`, `export_bundle`, `import_bundle`.

## Features

- Global and per-project memories (project = current folder name)
- Near-duplicate rejection on save (same title or high word overlap); update with `supersedes_id`
- Secret scanner blocks saves of keys and passwords (`CTXVAULT_MODE=strict|off`, default strict)
- Size cap (20,000 chars per memory) and control-character stripping
- Raw transcripts with per-message hash dedup, so re-imports are safe
- `forget` hard-deletes and leaves a tombstone so imports don't bring it back
- Recalled text is wrapped and labelled as data, not instructions
- Claude Code hooks: recent memories at session start, transcript saved at session end; a session that never ended is picked up at the next start

## Status and limits

- Tested with `pytest`: everything above, including a remote ChatGPT-style link and a local stdio client sharing one vault through the official MCP client, six agents racing for tasks, and config edits for all nine tools on sample files.
- Tried in a real app: Antigravity 1.6.0 on Windows, told only "resume", continued a chat that was saved from Codex under another account.
- Not tried yet: the other real apps, ChatGPT's and claude.ai's own connector screens, a real Turso database, real models in Mesh.
- Every push is tested on Windows, macOS and Linux with Python 3.10, 3.12 and 3.14 (`.github/workflows/build.yml`).
- Cursor, VS Code, Windsurf and Claude Desktop chats are not copied by themselves; agents can store them with `save_transcript_chunk`.
- An agent uses the vault only if it follows its instructions. `ctxvault rules` makes that far more likely.
- A chat cannot be written back into another account's own chat list; it is loaded into the new chat as context.
