# Coding agent session exporter

Copies the local session data of AI coding harnesses into one zip, unchanged, and adds an index that links each session to the folder and git repo it ran in.

Harnesses: Claude Code, Codex, Cursor, Devin, Gemini CLI, Antigravity, GitHub Copilot (VS Code and CLI), Windsurf, OpenCode.

The script uses only the Python standard library and only reads from the harness folders. `git` is used for the repo lookup if it is installed.

## Run

There are three ways to run it. All take the same flags and write the same zip.

**With uv (recommended).** Python is pinned to 3.12 in `.python-version` and `pyproject.toml`, and `uv.lock` pins the packages (none today). uv downloads that Python if the machine does not have it.

```bash
uv run --frozen python export_agent_sessions.py --out output
```

**With Docker.** Nothing but Docker is needed on the machine. The wrapper builds the image, mounts your home folder read-only at its real path, and writes the zip to `./output` (set `OUT=` for another folder).

```bash
./run-docker.sh
```

The wrapper works on macOS and Linux. Session folders outside your home folder are not mounted, so those sessions are still exported but get no repo fields.

**With plain Python** (3.8 or newer):

```bash
python3 export_agent_sessions.py --out output
```

To add a package later, run `uv add <name>`, commit `pyproject.toml` and `uv.lock`, and rebuild the image.

| Flag | What it does |
|---|---|
| `--list` | Show what would be copied per harness. Writes nothing. |
| `--only claude_code,codex` | Export only these harnesses. |
| `--skip cursor` | Leave these out. |
| `--no-git` | Skip the repo lookup. |
| `--max-file-mb 500` | Skip single files above this size. |
| `--level 1..9` | Zip compression level (default 6). |

Harness names: `claude_code`, `codex`, `cursor`, `devin`, `gemini_cli`, `antigravity`, `copilot`, `windsurf`, `opencode`.

## What is in the zip

| Path | Contents |
|---|---|
| `raw/<harness>/<source>/...` | The files, byte for byte, at their original relative path. |
| `manifest.json` | Machine, time, per-harness counts, source folders, problems. |
| `files.jsonl` | Every file seen: path in the zip, original path, size, modified time, and the reason if it was skipped. |
| `sessions_index.jsonl` | One row per session: harness, session id, `raw_path`, `cwd`, start time, branch, commit, repo root, repo remote. |
| `repos.json` | For every folder in the index: git root, remotes, current HEAD and branch. |

### Linking a session to code

Each row in `sessions_index.jsonl` gives the best commit the script could find:

- `git_commit`: the commit the harness itself recorded when the session started (Codex does this). Exact.
- `commit_before_start`: the newest commit on the repo's current branch made before the session started. An estimate: the session may have run on another branch or on uncommitted changes.
- `repo_remote`: where to clone the repo from. Folders that no longer exist (deleted worktrees) have no repo fields; Codex rows still carry the `git_remote` the harness recorded.

Rows with `"kind": "workspace"` are editor workspaces (Cursor, Copilot, Antigravity, Windsurf), not sessions. They map a workspace id to its folder.

## What is left out

- Login files: `auth.json`, `oauth_creds.json`, `account.json`, `config.toml`, `.env*`, key files.
- Login rows inside databases: `secret://`, `cursorAuth/` and token keys in every `state.vscdb`, and the credential and account tables in `opencode.db`. Databases are copied as a snapshot, so these rows are removed from the copy only.
- Binaries, caches, extensions, `node_modules`.

The session text itself is not filtered. Anything pasted or printed during a session (keys, `.env` contents, customer data) is in the zip. Scan it before it leaves your control.

## Per-harness notes

| Harness | Main source | Format |
|---|---|---|
| Claude Code | `~/.claude/projects`, `file-history`, desktop app session folders | JSONL transcripts; file snapshots before each edit |
| Codex | `~/.codex/sessions`, `state_*.sqlite` | Rollout JSONL, compressed with zstd on newer versions |
| Cursor | `User/globalStorage/state.vscdb`, `~/.cursor/projects` | One SQLite key/value store for all chats; JSONL agent transcripts |
| Devin | `~/.local/share/devin/cli/sessions.db` | SQLite |
| Gemini CLI | `~/.gemini/tmp/<project>/chats` | JSON |
| Antigravity | `~/.gemini/antigravity*/conversations`, `brain` | Binary `.pb` files, copied as they are, not decoded |
| Copilot | VS Code `workspaceStorage/*/chatSessions`, `~/.copilot` | JSON |
| Windsurf | `~/.codeium/windsurf/cascade` | Binary `.pb` files, copied as they are, not decoded |
| OpenCode | `~/.local/share/opencode/opencode.db`, `storage`, `snapshot` | SQLite and JSON |

Cloud sessions (Devin web, Codex cloud, Cursor background agents, Copilot coding agent) are not on disk and are not exported.
