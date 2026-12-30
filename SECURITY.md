# Security

- Data stays on your machine unless you enable Turso sync or the HTTP endpoint.
- Every file, config and network access is gated by an explicit grant (`ctxvault grants`, `ctxvault audit`).
- The HTTP endpoint requires a token, rate-limits (300 requests a minute per caller) and caps bodies at 1 MB. Always put TLS in front of it.
- Connector links (`/c/<token>/mcp`) contain the credential. Anyone with a link can read and change everything that account can see, including shared transcripts. `--read-only` makes a link that cannot change anything, but it still reads everything. Only a hash is stored; revoke with `ctxvault connector revoke ID`. A tunnel or proxy in front may log the link: turn off path logging there.
- Connectors cannot export, import, scan folders, or run paid models. They cannot see the owner's connections.
- A shared skill is text that every agent follows. Only the owner (dashboard or CLI) can share one; agents and links cannot share, or change a shared one. Read a skill before sharing it: downloads are pinned to a commit, but skills can tell an agent to run other software. An agent that can run commands on this computer could run the CLI itself.
- Skill usage counts stay in the vault and are never reported.
- Private memories are hidden from other accounts, not encrypted. An owner or any program on this computer can read them.
- The dashboard token travels in the URL fragment, which browsers do not send, and is kept for the tab only. Agent-written text is never rendered as HTML.
- Chats are copied only from tools you turn on, and only the messages, not tool output or files. They are readable by every account and link you connect unless marked private. Private is a rule inside ctxvault: anyone who can open the vault file can read it.
- Secrets are blocked when saving memories, and removed from chats, tasks and messages: about 45 key formats plus labelled passwords and tokens (best effort, not a guarantee). `ctxvault scrub` cleans older entries, but not backups made before it.
- Backups in the vault folder are full, unencrypted copies. A deleted chat or memory stays in them until they rotate out (7 copies).
- The local database is not encrypted; use full-disk encryption. Exports (`.enc`) and Turso payloads (`CTXVAULT_TURSO_ENCRYPT=1`) can be encrypted with a passphrase.
- Report vulnerabilities privately to the maintainer by email rather than a public issue.
