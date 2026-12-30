# Changelog
## 0.2.1
- MCP: failures are real MCP errors, read-only and deleting tools are marked, answers and lists are bounded, slow jobs no longer block other callers, `resume`, `checkpoint` and `start` prompts, read-only links.
- Daily backups, `backup`, `restore`, `doctor`, and a backup before every upgrade. An older version refuses a newer vault.
- Secret detection covers about 45 key formats plus labelled passwords, also in tasks and messages. `scrub` cleans older entries.
- Several tools can start at once on a new vault. Codex settings are read correctly on Python 3.10.
- Cloud sync skips or repairs badly shaped rows instead of stopping.

## 0.2.0
One vault for every AI tool, not only Claude.
- `connect`: Claude Code, Claude Desktop, Cursor, Antigravity, Qwen Code, Codex, Gemini CLI, VS Code, Windsurf. Personal links for ChatGPT and claude.ai.
- `use`: switch the active account of a tool without editing configs. Work is recorded as account/tool.
- Task board: exclusive claims with a 2-hour lease, priority, project, labels, review status, comments, history. `start_session`, `claim_task`, `comment_task`.
- Shared skills: add from a library of 22 popular public skills, any GitHub repository or your own folder; mark to share; suggestions from what your tools use most. `ctxvault skills`, `use_skill`, `suggest_skills`.
- Chats: `capture` copies them from Claude Code, Codex (also its compressed sessions), Antigravity, Gemini CLI and Qwen Code. Checkpoints. Resume in any tool, also from an earlier message. Private chats and deletion.
- Dashboard: board, memory, skills, chats, messages, connections.
- Board, messages and skills now sync (folder, Turso) and are part of exports. Update every device before syncing.
- Imports: ChatGPT export, Codex sessions. `rules` writes shared-context rules to AGENTS.md.
- Fixed: a config file that could not be parsed was treated as empty and overwritten; Turso skipped rows from a device that had been offline; a broadcast vanished after the first reader; requests through a tunnel were rejected by the Host check; private memories of another account could be replaced or deleted by id; importing a `.db` modified it; emoji crashed Windows pipes; keys, `.env` passwords and tokens in transcripts are now redacted; repeated short messages such as "yes" were dropped from chats; imported chats got the import time instead of their own.
## 0.1.0
Local SQLite store, MCP (stdio + HTTP), permissions gate, multi-account, transcripts, export/import, folder sync,
Turso sync, Mesh split gate and runner, encrypted exports, CLI and GUI.
