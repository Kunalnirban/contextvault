<!-- Paste into the site's admin area. Keep the slug: share-claude-memory-across-accounts-context-vault
Title: Claude Forgets You When You Switch Accounts. I Built the Fix.
Excerpt: AI memory and chat history are locked to one tool and one account. Context Vault is a free MCP server that gives Claude, ChatGPT, Cursor, Antigravity and more one shared memory, resumable chats, a task board and a skill library.
SEO title: Share Claude Memory Across Accounts and AI Tools (Free)
Preview description: Share memory, chats, tasks and skills across Claude accounts, ChatGPT, Cursor, Antigravity and Codex with Context Vault, a free local-first MCP server.
Content starts below this line. -->

You spend forty minutes explaining a project to Claude. The stack, the naming rules, the decision about the database and why. The next morning you open Claude on your other account and type "let's continue". It has no idea what you are talking about.

Nothing was broken. Claude's memory and chat history belong to one account. Sign in with a different one and you are a stranger again.

I use more than one Claude account, and plenty of people do: a personal one, one from work, one a client set up. I also use Cursor, Antigravity and ChatGPT, and each of those starts from zero too. So I built **Context Vault**, a free memory server that all of them can read and write. You can [get it here](https://kunalyadav.co.in/context-vault) and set it up with two commands.

**Update, December 2026: version 0.2.0 is out.** The first version only knew about Claude. This one connects nine tools on your computer plus ChatGPT and claude.ai, and adds a shared task board, shared skills and a browser dashboard.

This post covers the problem, why the obvious fixes fall short, how Context Vault works, and where it still has rough edges.

## The problem: your context is locked to one login

Three things live inside a single Claude account and do not leave it:

- **Chat history.** Every conversation you have had.
- **Memory.** The preferences and facts Claude has picked up about you.
- **Project context.** The background you built up over a long thread.

Switch accounts and all three reset. Switch apps and it gets worse. Claude Code, Cursor, Antigravity, ChatGPT and claude.ai on your phone each keep their own picture of you.

The cost is not dramatic, it is just constant. You re-explain your stack. You paste the same handoff note again. You forget one detail, and the AI confidently builds on the wrong assumption.

## Why the obvious fixes don't hold up

**Handoff notes.** The usual workaround is a file you paste into every new chat. It works until the file goes stale, and it always goes stale, because updating it by hand is exactly the kind of chore nobody keeps doing.

**Exporting your data.** Claude lets you export your conversations. That gives you a large file, not a working memory. Nothing reads it back in for you.

**Per-project note tools.** There are good tools that keep Markdown notes inside a repository so an AI agent can read them. They solve a different problem: one project's documentation. They do not follow you across accounts, and they do not store your chats.

What I wanted was simple to describe. One store that no account owns, that every AI tool can reach, and that fills itself in.

## How Context Vault works

Context Vault is an **MCP server**. MCP, the Model Context Protocol, is an open standard that lets AI apps such as Claude, Cursor and ChatGPT call external tools. Context Vault's tools are things like `save_memory`, `recall` and `resume_conversation`.

Your vault is a single SQLite file on your own computer. Every tool and account you use talks to that same file.

### 1. Memories that follow you

You label each account once, for example `work` and `personal`. Signed in to Cursor with another login? Run `ctxvault use work --client cursor`, with no config to edit. From then on:

- The agent calls `recall` at the start of a conversation and gets the relevant memories.
- It calls `save_memory` when something is worth keeping: a decision, a preference, a summary.
- Every memory records which account and tool saved it, such as `work/cursor`, so you can always see where a fact came from.

Memories are shared with all your accounts by default. Mark one private and only the account that saved it can see it.

### 2. Chat history you can resume from any point

A summary is not the conversation. Context Vault keeps the messages too, so you can stop in one tool and carry on in another.

```bash
ctxvault capture      # asks once per tool, then copies its chats
ctxvault resume       # the latest chat of this folder, ready to continue
```

This copies your chats from Claude Code, Codex, Antigravity, Gemini CLI and Qwen Code, and picks up new messages every minute while the dashboard runs. If a session dies halfway because you hit a usage limit, it is still there. ChatGPT and claude.ai chats come in through their official data exports.

To continue, say "resume" in any connected tool. It loads the last messages and carries on from there. To go back further, open the chat in the dashboard and press **Resume from here** on the message you want. For a tool that is not connected, copy the chat as text and paste it in.

Agents also save **checkpoints**: what the goal is, what is done and what comes next. The next agent sees the latest one as soon as it starts.

Four honest limits:

- Cursor, VS Code, Windsurf and Claude Desktop keep no chat file I can read reliably. There you get what the agent saves, not the full chat.
- Only the messages are kept. Tool output, file contents and images are not, so the next agent should look at the files again.
- The old conversation does not appear in the new account's chat list. It is loaded into a new chat as context.
- Chats hold private things. Nothing is copied until you turn a tool on. You can skip a project, delete a chat, or keep it private to one account. Known kinds of keys and passwords are removed before saving, but that is a safety net, not a promise.

### 3. One task board for every agent

Shared memory tells the next agent what happened. It does not stop two agents from doing the same job. So the vault now has a task board.

An agent calls `start_session` to see its messages and the open tasks, then `claim_task` to take one. A claim is exclusive: when two agents ask at the same moment, only one gets it. If that agent disappears, the task is free again after two hours. Tasks have priorities, labels, dependencies, comments and a review state.

Open the board, your memories, chats and connections in the browser with:

```bash
ctxvault dashboard
```

### 4. Skills you add once and use everywhere

A skill is a small folder of instructions that teaches an agent one kind of work, such as writing modern CSS or finding the cause of a bug. Normally you install it in each tool, one by one.

Now you add it to the vault, read it, and mark it shared. Every connected tool can then open it.

```bash
ctxvault skills library
ctxvault skills add modern-web-guidance
ctxvault skills show modern-web-guidance
ctxvault skills share modern-web-guidance
```

The library starts with 22 popular public skills, including Modern Web Guidance from the Chrome team, frontend design, React performance, test-driven development and debugging. Each one links to its source and is pinned to one version. You can also add your own folder or any public GitHub skill.

Suggestions put the skills your own tools use most first, then popular public ones you do not have yet. Those usage counts stay in your vault. Nothing is reported to me.

Agents can write new skills, but only you can share one. That is deliberate: a shared skill is text that every agent will follow, so a person should read it first.

### 5. It asks before it touches anything

A memory tool sees a lot of your life, so this part mattered to me. Context Vault needs an explicit grant for every file it reads, every file it writes, every config it edits and every network host it contacts. In a terminal it asks: once, always or no. You can list the grants, revoke them, and read an audit log of every allow and deny.

It also refuses to save anything that looks like an API key or a password, and recalled text is labelled as data so a stored note cannot pose as an instruction.

### 6. claude.ai and ChatGPT

A local server cannot be reached from claude.ai, so there is an optional cloud side. You sign in with the same account as my [Markdown Editor](https://kunalyadav.co.in/markdown-viewer/) and Diagram Studio, verified by a code sent to your email. Then:

```bash
ctxvault cloud login
ctxvault cloud sync
ctxvault cloud connector
```

The last command gives you a personal connector URL. Add it in claude.ai under Settings, then Connectors, and Claude on the web and on your phone can use the same vault. You can also create and revoke connectors from your [account dashboard](https://kunalyadav.co.in/account).

If you would rather the server never sees your data in readable form, turn on encryption with a passphrase. The trade-off is real: encrypted items can only be searched by the app on your own machine, not through the claude.ai connector.

For ChatGPT, or if you prefer to host the link yourself, run the vault behind your own https address, such as a Cloudflare Tunnel, and create a personal link with `ctxvault connector add`. Whether your ChatGPT plan allows custom servers depends on OpenAI.

The cloud account stores memories and chats, not the task board or skills yet. Those sync through a shared folder or your own Turso database.

You can skip the cloud entirely. The vault works offline, and there is folder sync for people who already use Dropbox, OneDrive or Syncthing.

## Install it

You need Python 3.10 or newer. It runs on Windows, macOS and Linux.

```bash
pip install https://kunalyadav.co.in/downloads/ctxvault-0.2.0-py3-none-any.whl
ctxvault connect all
```

`ctxvault connect all` finds the tools on your computer (Claude Code, Claude Desktop, Cursor, Antigravity, Qwen Code, Codex, Gemini CLI, VS Code and Windsurf) and adds the vault to each. It asks before changing any file and keeps a backup. Then try it:

```bash
ctxvault save "Editor" "I prefer neovim"
ctxvault recall editor
```

Inside a repository, run `ctxvault rules .` once. It adds a short note to `AGENTS.md` telling every agent there to use the shared board and memory. If you use 0.1 on several computers, update all of them before you sync again.

The full guide is on the [Context Vault page](https://kunalyadav.co.in/context-vault), or use the short link [kydv.in/vault](https://kydv.in/vault).

## What else is in there

- **Export and import** as a zip, JSON, JSONL, SQLite or a folder of Markdown files, with a checksum. Your data is never trapped.
- **Duplicate detection**, so saving the same fact twice updates it instead of piling up copies.
- **Project and global scopes**, so a note about one repository does not leak into another.
- **A small desktop window** for searching and saving without a terminal.
- **Mesh**, an optional multi-agent runner. A fixed set of rules decides whether a task is really worth splitting before any parallel agents start. It defaults to not splitting.

## Honest limitations

- **It is version 0.2.** I built it for my own setup on Windows. It is written to run on macOS and Linux too, but those have had far less use. If something breaks there, tell me.
- **Not every app has been tried by hand.** The settings for all nine tools are tested on sample files, and the server with the official MCP client. If your tool does not pick it up, tell me which one.
- **The claude.ai connector is new.** It follows the MCP standard and passes my own tests, but it has had little real-world use. Treat the connector URL like a password, because anyone who has it can use your vault.
- **Memories depend on the agent being told to save them.** Chats can be copied automatically, but a decision worth keeping is saved by the agent. Add one line to your custom instructions: call `recall` at the start and `save_memory` at checkpoints.
- **Unencrypted cloud sync means the data is readable on my server.** That is what lets the connector search it. If that is not acceptable for your work, use encryption, folder sync, or stay local.
- **Search is keyword-based.** It is fast and predictable, but it will not find a memory that uses completely different words from your question.

## FAQ

### How do I share memory between two Claude accounts?

Install Context Vault, run `ctxvault use NAME` when you switch, and both will read and write the same local store. A fact saved on one account is recalled on the other.

### Can I continue a Claude chat on another account?

Yes, as context. Say "resume" in the new chat, or pick the exact message in the dashboard. The earlier conversation is loaded into the new chat. It will not appear in the new account's chat list.

### Which tools does it work with?

Claude Code, Claude Desktop, Cursor, Antigravity, Qwen Code, Codex, Gemini CLI, VS Code and Windsurf on your computer, plus claude.ai and ChatGPT through a personal link.

### Are the public skills safe?

I read the main instructions of every skill in the library and scanned its other files, and each is pinned to that version. Some skills run other software, and the library says which. Read a skill before you share it, above all one you add from elsewhere.

### Is my data sent anywhere?

Not unless you turn on sync. By default everything stays in one file on your computer.

### Is it free?

Yes. It is free and MIT licensed.

## Try it

If you have ever typed "as I mentioned before" to an AI that had never met you, this is for you. [Install Context Vault](https://kunalyadav.co.in/context-vault), save one memory, open a different tool and ask for it back.

And if it breaks, or you want a feature, tell me in the comments.
