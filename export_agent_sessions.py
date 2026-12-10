#!/usr/bin/env python3
"""Export the local session data of AI coding harnesses into one zip, raw.

Harnesses: Claude Code, Codex, Cursor, Devin, Gemini CLI, Antigravity,
GitHub Copilot (VS Code + CLI), Windsurf, OpenCode.

What it does
  1. Copies every session-related file of each harness, byte for byte, into
     raw/<harness>/<source>/<original relative path> inside the zip.
     SQLite databases are snapshotted (so a running app cannot give a torn
     copy) and login tokens are removed from the snapshot.
  2. Writes sessions_index.jsonl: one row per session with the folder it ran
     in, and repos.json: the git repo, remote and commit for each folder.
  3. Writes manifest.json and files.jsonl (what was copied, from where).

It only reads from the harness folders. Standard library only, Python 3.8+.

  python3 export_agent_sessions.py                 # export everything found
  python3 export_agent_sessions.py --list          # show what would be copied
  python3 export_agent_sessions.py --only claude_code,codex --out ~/exports
"""
import argparse
import fnmatch
import getpass
import hashlib
import json
import os
import platform
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

VERSION = "1.0"
HOME = Path.home()
# In Docker the host's home is mounted into a Linux container, so the wrapper
# passes the host's real OS and name: paths must follow the host, not the image.
SYSTEM = os.environ.get("EXPORT_HOST_OS") or platform.system()
HOST_NAME = os.environ.get("EXPORT_HOST_NAME") or platform.node()


def current_user():
    try:
        return getpass.getuser()
    except Exception:  # a container user id with no passwd entry
        return str(os.getuid()) if hasattr(os, "getuid") else "unknown"


# --------------------------------------------------------------------------
# Where things live
# --------------------------------------------------------------------------

def app_support(name):
    """Per-user application data folder of a desktop app."""
    if SYSTEM == "Darwin":
        return HOME / "Library" / "Application Support" / name
    if SYSTEM == "Windows":
        return Path(os.environ.get("APPDATA", HOME / "AppData" / "Roaming")) / name
    return Path(os.environ.get("XDG_CONFIG_HOME", HOME / ".config")) / name


def xdg(var, default, name):
    return Path(os.environ.get(var) or (HOME / default)) / name


class Src:
    """One folder to copy from. Patterns are fnmatch on the relative path
    ('*' also matches '/', so 'sessions/*' means everything below sessions)."""

    def __init__(self, label, root, include, exclude=()):
        self.label, self.root = label, Path(root)
        self.include, self.exclude = list(include), list(exclude)


VSCODE_BASE = [
    "globalStorage/state.vscdb",
    "workspaceStorage/*/workspace.json",
    "workspaceStorage/*/state.vscdb",
]
VSCODE_CHAT = [
    "globalStorage/emptyWindowChatSessions/*",
    "globalStorage/github.copilot-chat/*",
    "workspaceStorage/*/chatSessions/*",
    "workspaceStorage/*/chatEditingSessions/*",
    "workspaceStorage/*/GitHub.copilot-chat/*",
]
# Same layout as ~/.codeium/windsurf: Antigravity grew out of the same code.
CASCADE_STYLE = [
    "conversations/*", "cascade/*", "brain/*", "implicit/*", "knowledge/*",
    "memories/*", "annotations/*", "code_tracker/*", "context_state/*",
    "conversation_summaries.db", "agyhub_summaries_proto.pb",
]

CODEX_HOME = Path(os.environ.get("CODEX_HOME") or HOME / ".codex")
CLAUDE_HOME = Path(os.environ.get("CLAUDE_CONFIG_DIR") or HOME / ".claude")
VSCODE_APPS = ["Code", "Code - Insiders", "VSCodium"]
CURSOR_USER = app_support("Cursor") / "User"


def slug(s):
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def vscode_srcs(apps, include):
    return [Src("app-" + slug(a), app_support(a) / "User", include) for a in apps]


HARNESSES = {
    "claude_code": [
        Src("home", CLAUDE_HOME, [
            "projects/*",        # transcripts, subagents, tool results, memory
            "history.jsonl",     # every prompt typed, with its project
            "file-history/*",    # file contents before each edit
            "plans/*", "todos/*", "tasks/*", "sessions/*", "paste-cache/*",
        ]),
        Src("desktop", app_support("Claude"), [
            "claude-code-sessions/*", "local-agent-mode-sessions/*",
        ]),
    ],
    "codex": [
        Src("home", CODEX_HOME, [
            "sessions/*", "archived_sessions/*", "session_index.jsonl",
            "history.jsonl", "state_*.sqlite", "thread_history_*.sqlite",
            "logs_*.sqlite", "memories_*.sqlite", "goals_*.sqlite", "sqlite/*",
            "attachments/*", "plans/*", "memories/*",
            "transcription-history.jsonl",
        ]),
    ],
    "cursor": [
        Src("app", CURSOR_USER, VSCODE_BASE + [
            "globalStorage/conversation-search.db",
            "globalStorage/anysphere.cursor-agent-host/*",
        ]),
        Src("home", HOME / ".cursor", [
            "projects/*", "plans/*", "ai-tracking/*", "chats/*",
        ], exclude=["projects/*/mcps/*"]),
        Src("config", xdg("XDG_CONFIG_HOME", ".config", "cursor"), ["chats/*"]),
    ],
    "devin": [
        Src("data", xdg("XDG_DATA_HOME", ".local/share", "devin"), ["cli/*"],
            exclude=["cli/session_locks/*", "cli/installation_id"]),
        Src("app", app_support("devin"), ["cli/*"],
            exclude=["cli/session_locks/*", "cli/installation_id"]),
    ],
    "gemini_cli": [
        Src("home", HOME / ".gemini", ["tmp/*", "history/*", "projects.json"]),
    ],
    "antigravity": [
        Src("home", HOME / ".gemini" / "antigravity", CASCADE_STYLE),
        Src("home-ide", HOME / ".gemini" / "antigravity-ide", CASCADE_STYLE),
        Src("home-backup", HOME / ".gemini" / "antigravity-backup", CASCADE_STYLE),
    ] + vscode_srcs(["Antigravity", "Antigravity IDE"], VSCODE_BASE + VSCODE_CHAT),
    "copilot": vscode_srcs(VSCODE_APPS, VSCODE_BASE + VSCODE_CHAT) + [
        Src("cli", HOME / ".copilot", [
            "session-state/*", "history-session-state/*", "logs/*",
            "command-history-state.json",
        ]),
    ],
    "windsurf": [
        Src("home", HOME / ".codeium" / "windsurf", CASCADE_STYLE),
        Src("home-next", HOME / ".codeium" / "windsurf-next", CASCADE_STYLE),
    ] + vscode_srcs(["Windsurf", "Windsurf - Next"], VSCODE_BASE + VSCODE_CHAT),
    "opencode": [
        Src("data", xdg("XDG_DATA_HOME", ".local/share", "opencode"), [
            "opencode.db", "storage/*", "snapshot/*", "tool-output/*", "log/*",
        ]),
        Src("state", xdg("XDG_STATE_HOME", ".local/state", "opencode"),
            ["prompt-history.jsonl"]),
    ],
}

# --------------------------------------------------------------------------
# Things that must never go into the zip
# --------------------------------------------------------------------------

PRUNE_DIRS = {"node_modules", "__pycache__", ".git"}
SECRET_NAMES = {
    "auth.json", "account.json", "oauth_creds.json", "google_accounts.json",
    "credentials.json", ".credentials.json", "hosts.json", "apps.json",
    "cookies", "config.toml",
}
SECRET_RE = re.compile(r"(^\.env)|(\.(pem|key|p12|pfx)$)|oauth", re.I)
SKIP_SUFFIXES = ("-wal", "-shm", "-journal", ".lock", ".ds_store")
DB_SUFFIXES = (".sqlite", ".sqlite3", ".db", ".vscdb")
STORED_SUFFIXES = (".zst", ".gz", ".zip", ".png", ".jpg", ".jpeg", ".webp",
                   ".mp4", ".pdf")
# VS Code-family key/value store: rows whose key matches are login material.
ITEMTABLE_SECRET_KEYS = [
    "secret://%", "cursorAuth/%", "%accessToken%", "%refreshToken%",
    "%apiKey%", "%authToken%", "%password%", "%oauth%",
]
SECRET_TABLES = {"opencode.db": ["credential", "account", "control_account",
                                 "account_state"]}


def is_secret_name(name):
    return name.lower() in SECRET_NAMES or bool(SECRET_RE.search(name))


def needs_scrub(name):
    return name.endswith(".vscdb") or name in SECRET_TABLES


# --------------------------------------------------------------------------
# Walking and copying
# --------------------------------------------------------------------------

def literal_prefix(pattern):
    m = re.search(r"[*?\[]", pattern)
    return pattern[:m.start()] if m else pattern


def iter_files(src):
    """Yield (absolute path, relative posix path) of files the Src wants."""
    if not src.root.is_dir():
        return
    prefixes = [literal_prefix(p) for p in src.include]

    def dir_wanted(rel):
        if any(fnmatch.fnmatchcase(rel + "/", x) for x in src.exclude):
            return False
        return any(p.startswith(rel + "/") or rel.startswith(p.rstrip("/"))
                   for p in prefixes)

    for dirpath, dirnames, filenames in os.walk(src.root, followlinks=False):
        rel_dir = Path(dirpath).relative_to(src.root).as_posix()
        rel_dir = "" if rel_dir == "." else rel_dir + "/"
        dirnames[:] = sorted(d for d in dirnames
                             if d not in PRUNE_DIRS and dir_wanted(rel_dir + d))
        for fn in sorted(filenames):
            rel = rel_dir + fn
            if fn.lower().endswith(SKIP_SUFFIXES):
                continue
            if not any(fnmatch.fnmatchcase(rel, p) for p in src.include):
                continue
            if any(fnmatch.fnmatchcase(rel, x) for x in src.exclude):
                continue
            path = Path(dirpath) / fn
            if path.is_symlink() or not path.is_file():
                continue
            yield path, rel


def is_sqlite(path):
    try:
        with open(path, "rb") as fh:
            return fh.read(16) == b"SQLite format 3\x00"
    except OSError:
        return False


def ro_connect(path):
    return sqlite3.connect(Path(path).as_uri() + "?mode=ro", uri=True, timeout=30)


def snapshot_sqlite(path, tmpdir):
    """Consistent copy of a (possibly open) database, with login rows removed.
    Returns (snapshot path, rows removed)."""
    try:
        return _snapshot(path, path.name, tmpdir)
    except sqlite3.Error:
        # A write-ahead-log database cannot be opened on a read-only mount
        # (Docker). Copy it with its log files and snapshot the copy instead.
        work = Path(tmpdir) / "work"
        shutil.rmtree(str(work), ignore_errors=True)
        work.mkdir()
        try:
            for suffix in ("", "-wal", "-shm"):
                side = Path(str(path) + suffix)
                if side.is_file():
                    shutil.copyfile(str(side), str(work / ("copy.db" + suffix)))
            return _snapshot(work / "copy.db", path.name, tmpdir, writable=True)
        finally:
            shutil.rmtree(str(work), ignore_errors=True)


def _snapshot(path, name, tmpdir, writable=False):
    dst = Path(tmpdir) / "snapshot.db"
    if dst.exists():
        dst.unlink()
    con = sqlite3.connect(str(path), timeout=30) if writable else ro_connect(path)
    try:
        try:
            # Compact copy: free pages (which can hold old tokens) are left out.
            con.execute("VACUUM INTO ?", (str(dst),))
        except sqlite3.Error:
            if dst.exists():
                dst.unlink()
            out = sqlite3.connect(str(dst))
            con.backup(out)
            out.close()
    finally:
        con.close()
    removed = 0
    if needs_scrub(name):
        out = sqlite3.connect(str(dst))
        out.execute("PRAGMA secure_delete=ON")
        tables = {r[0] for r in out.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if "ItemTable" in tables:
            where = " OR ".join(["key LIKE ?"] * len(ITEMTABLE_SECRET_KEYS))
            removed += out.execute("DELETE FROM ItemTable WHERE " + where,
                                   ITEMTABLE_SECRET_KEYS).rowcount
        for t in SECRET_TABLES.get(name, []):
            if t in tables:
                removed += out.execute('DELETE FROM "%s"' % t).rowcount
        out.commit()
        out.close()
    return dst, removed


def home_rel(path):
    try:
        return "~/" + Path(path).relative_to(HOME).as_posix()
    except ValueError:
        return str(path)


class Exporter:
    def __init__(self, zf, tmpdir, level, max_bytes):
        self.zf, self.tmpdir, self.level, self.max_bytes = zf, tmpdir, level, max_bytes
        self.files = []          # rows of files.jsonl
        self.arc_by_src = {}     # absolute source path -> path in zip
        self.errors = []

    def add(self, harness, src, path, rel):
        arc = "raw/%s/%s/%s" % (harness, src.label, rel)
        row = {"path": arc, "source": home_rel(path)}
        try:
            st = path.stat()
            row.update(size=st.st_size, mtime=iso(st.st_mtime))
            if is_secret_name(path.name):
                row["skipped"] = "credentials file"
            elif self.max_bytes and st.st_size > self.max_bytes:
                row["skipped"] = "larger than --max-file-mb"
            elif path.suffix.lower() in DB_SUFFIXES and is_sqlite(path):
                self._add_db(path, arc, row)
            else:
                self._write(path, arc)
        except (OSError, sqlite3.Error, zipfile.LargeZipFile) as e:
            row["skipped"] = "error: %s" % e
            self.errors.append("%s: %s" % (home_rel(path), e))
        if "skipped" not in row:
            self.arc_by_src[str(path)] = arc
        self.files.append(row)
        return row

    def _write(self, path, arc, src_name=None):
        name = (src_name or path.name).lower()
        stored = name.endswith(STORED_SUFFIXES)
        self.zf.write(str(path), arc,
                      compress_type=zipfile.ZIP_STORED if stored else zipfile.ZIP_DEFLATED,
                      compresslevel=None if stored else self.level)

    def _add_db(self, path, arc, row):
        try:
            snap, removed = snapshot_sqlite(path, self.tmpdir)
        except sqlite3.Error as e:
            if needs_scrub(path.name):
                raise  # never copy a token-bearing database unscrubbed
            # Plain copy, with the write-ahead files so nothing is lost.
            self._write(path, arc)
            for suffix in ("-wal", "-shm"):
                side = Path(str(path) + suffix)
                if side.is_file():
                    self._write(side, arc + suffix)
            row["note"] = "copied as-is (snapshot failed: %s)" % e
            return
        try:
            self._write(snap, arc, src_name=path.name)
            row["note"] = "sqlite snapshot" + (
                ", %d login rows removed" % removed if removed else "")
            row["size"] = snap.stat().st_size
        finally:
            snap.unlink()


# --------------------------------------------------------------------------
# Session index: which session ran in which folder
# --------------------------------------------------------------------------

def iso(v):
    """Seconds, milliseconds or text -> ISO 8601 UTC text."""
    if v is None or v == "":
        return None
    if isinstance(v, str):
        if not re.fullmatch(r"\d+(\.\d+)?", v):
            return v
        v = float(v)
    if v > 1e11:
        v /= 1000.0
    try:
        return datetime.fromtimestamp(v, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (OverflowError, OSError, ValueError):
        return None


def uri_to_path(uri):
    if not uri:
        return None
    u = urlparse(uri)
    if u.scheme != "file":
        return None
    p = unquote(u.path)
    if SYSTEM == "Windows" and re.match(r"^/[A-Za-z]:", p):
        p = p[1:]
    return p


def table_cols(con, table):
    return [r[1] for r in con.execute('PRAGMA table_info("%s")' % table)]


def select_dicts(con, table, wanted):
    cols = [c for c in wanted if c in table_cols(con, table)]
    if not cols:
        return []
    cur = con.execute('SELECT %s FROM "%s"' % (", ".join('"%s"' % c for c in cols), table))
    return [dict(zip(cols, r)) for r in cur]


def index_claude(add):
    for f in sorted((CLAUDE_HOME / "projects").glob("*/*.jsonl")):
        meta = {}
        with open(f, errors="replace") as fh:
            for i, line in enumerate(fh):
                if i > 500:
                    break
                if '"cwd"' not in line:
                    continue
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                if isinstance(d, dict) and d.get("cwd"):
                    meta = d
                    break
        add("claude_code", f.stem, src=f, cwd=meta.get("cwd"),
            started_at=meta.get("timestamp"), git_branch=meta.get("gitBranch"),
            project_key=f.parent.name)


def index_codex(add):
    dbs = sorted(CODEX_HOME.glob("state_*.sqlite"))
    if not dbs:
        return
    con = ro_connect(dbs[-1])
    try:
        rows = select_dicts(con, "threads", [
            "id", "rollout_path", "cwd", "created_at", "created_at_ms", "git_sha",
            "git_branch", "git_origin_url", "model", "source", "archived"])
    finally:
        con.close()
    for r in rows:
        add("codex", r.get("id"), src=r.get("rollout_path") or dbs[-1],
            cwd=r.get("cwd"), started_at=iso(r.get("created_at_ms") or r.get("created_at")),
            git_branch=r.get("git_branch"), git_commit=r.get("git_sha"),
            git_remote=r.get("git_origin_url"),
            extra={"model": r.get("model"), "source": r.get("source")})


def index_vscode_family(add, harness, user_dir, chat_files=False, composers=False):
    """Workspace folders of a VS Code-style app, plus its chat sessions."""
    ws_root = user_dir / "workspaceStorage"
    if not ws_root.is_dir():
        return
    for ws in sorted(ws_root.iterdir()):
        try:
            meta = json.loads((ws / "workspace.json").read_text(errors="replace"))
        except (OSError, ValueError):
            continue
        uri = meta.get("folder") or meta.get("workspace")
        cwd = uri_to_path(meta.get("folder"))
        extra = {"workspace_uri": uri, "workspace_id": ws.name}
        add(harness, None, kind="workspace", src=ws / "workspace.json", cwd=cwd, extra=extra)
        if chat_files:
            for f in sorted((ws / "chatSessions").glob("*.json*")):
                add(harness, f.name.split(".")[0], src=f, cwd=cwd,
                    started_at=iso(f.stat().st_mtime), extra=extra)
        db = ws / "state.vscdb"
        if composers and db.is_file():
            try:
                con = ro_connect(db)
                row = con.execute("SELECT value FROM ItemTable WHERE key="
                                  "'composer.composerData'").fetchone()
                con.close()
                data = json.loads(row[0]) if row else {}
            except (sqlite3.Error, ValueError, TypeError):
                data = {}
            for c in data.get("allComposers") or []:
                if isinstance(c, dict) and c.get("composerId"):
                    add(harness, c["composerId"], src=db, cwd=cwd,
                        started_at=iso(c.get("createdAt")),
                        extra=dict(extra, store="composer"))


def index_cursor(add):
    index_vscode_family(add, "cursor", CURSOR_USER, composers=True)
    for d in sorted((HOME / ".cursor" / "projects").glob("*/agent-transcripts/*")):
        files = sorted(d.glob("*.jsonl")) if d.is_dir() else [d]
        if not files:
            continue
        add("cursor", d.stem, src=files[0], started_at=iso(files[0].stat().st_mtime),
            project_key=d.parent.parent.name, extra={"store": "agent-transcript"})


def index_copilot(add):
    for app in VSCODE_APPS:
        user = app_support(app) / "User"
        index_vscode_family(add, "copilot", user, chat_files=True)
        for f in sorted((user / "globalStorage" / "emptyWindowChatSessions").glob("*.json*")):
            add("copilot", f.name.split(".")[0], src=f, started_at=iso(f.stat().st_mtime))
    for d in sorted((HOME / ".copilot" / "session-state").glob("*")):
        add("copilot", d.stem, src=d, started_at=iso(d.stat().st_mtime),
            extra={"store": "cli"})


def index_cascade(add, harness, homes, apps):
    for h in homes:
        for sub in ("conversations", "cascade"):
            for f in sorted((h / sub).glob("*")):
                if f.name.lower().endswith(SKIP_SUFFIXES):
                    continue
                add(harness, f.stem, src=f, started_at=iso(f.stat().st_mtime),
                    extra={"store": h.name + "/" + sub})
    for app in apps:
        index_vscode_family(add, harness, app_support(app) / "User", chat_files=True)


def index_opencode(add):
    root = xdg("XDG_DATA_HOME", ".local/share", "opencode")
    db = root / "opencode.db"
    seen = set()
    if db.is_file():
        con = ro_connect(db)
        try:
            projects = {p.get("id"): p for p in select_dicts(
                con, "project", ["id", "worktree", "vcs"])}
            for s in select_dicts(con, "session", [
                    "id", "project_id", "parent_id", "directory", "time_created", "model"]):
                seen.add(s.get("id"))
                p = projects.get(s.get("project_id")) or {}
                add("opencode", s.get("id"), src=db,
                    cwd=s.get("directory") or p.get("worktree"),
                    started_at=iso(s.get("time_created")),
                    extra={"parent_id": s.get("parent_id"), "worktree": p.get("worktree")})
        finally:
            con.close()
    for f in sorted((root / "storage" / "session").glob("*/*.json")):
        try:
            s = json.loads(f.read_text(errors="replace"))
        except (OSError, ValueError):
            continue
        if s.get("id") in seen:
            continue
        add("opencode", s.get("id") or f.stem, src=f, cwd=s.get("directory"),
            started_at=iso((s.get("time") or {}).get("created")),
            extra={"parent_id": s.get("parentID"), "store": "storage"})


def index_devin(add):
    for base in (xdg("XDG_DATA_HOME", ".local/share", "devin"), app_support("devin")):
        db = base / "cli" / "sessions.db"
        if not db.is_file():
            continue
        con = ro_connect(db)
        try:
            for s in select_dicts(con, "sessions", [
                    "id", "working_directory", "created_at", "model", "title"]):
                add("devin", s.get("id"), src=db, cwd=s.get("working_directory"),
                    started_at=iso(s.get("created_at")), extra={"model": s.get("model")})
        finally:
            con.close()


def index_gemini(add):
    root = HOME / ".gemini"
    names = {}
    try:
        projects = json.loads((root / "projects.json").read_text()).get("projects", {})
        names = {v: k for k, v in projects.items() if isinstance(v, str)}
    except (OSError, ValueError, AttributeError):
        pass
    for f in sorted((root / "tmp").glob("*/chats/*.json*")):
        key = f.parent.parent.name
        add("gemini_cli", f.name.split(".")[0], src=f, cwd=names.get(key),
            started_at=iso(f.stat().st_mtime), project_key=key)


INDEXERS = {
    "claude_code": index_claude,
    "codex": index_codex,
    "cursor": index_cursor,
    "devin": index_devin,
    "gemini_cli": index_gemini,
    "antigravity": lambda add: index_cascade(
        add, "antigravity",
        [HOME / ".gemini" / n for n in ("antigravity", "antigravity-ide", "antigravity-backup")],
        ["Antigravity", "Antigravity IDE"]),
    "copilot": index_copilot,
    "windsurf": lambda add: index_cascade(
        add, "windsurf",
        [HOME / ".codeium" / n for n in ("windsurf", "windsurf-next")],
        ["Windsurf", "Windsurf - Next"]),
    "opencode": index_opencode,
}


# --------------------------------------------------------------------------
# Git lookups
# --------------------------------------------------------------------------

def git(cwd, *args):
    try:
        r = subprocess.run(["git", "-C", cwd] + list(args), capture_output=True,
                           text=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def clean_remote(url):
    """Drop user:token@ from a remote URL."""
    return re.sub(r"(?<=://)[^/@\s]+@", "", url) if url else url


def repo_info(cwd):
    if not os.path.isdir(cwd):
        return {"exists": False}
    top = git(cwd, "rev-parse", "--show-toplevel")
    if not top:
        return {"exists": True, "is_git": False}
    remotes = {}
    for line in (git(top, "remote", "-v") or "").splitlines():
        parts = line.split()
        if len(parts) >= 3 and parts[2] == "(fetch)":
            remotes[parts[0]] = clean_remote(parts[1])
    return {"exists": True, "is_git": True, "root": top, "remotes": remotes,
            "head": git(top, "rev-parse", "HEAD"),
            "branch": git(top, "branch", "--show-current")}


def path_key(p):
    """Cursor and Claude Code name project folders by flattening the path."""
    return re.sub(r"[^A-Za-z0-9]+", "-", p).strip("-").lower()


def resolve_repos(rows, use_git):
    cwds = sorted({r["cwd"] for r in rows if r.get("cwd")})
    by_key = {path_key(c): c for c in cwds}
    by_hash = {hashlib.sha256(c.encode()).hexdigest(): c for c in cwds}
    for r in rows:
        k = r.get("project_key")
        if not r.get("cwd") and k:
            r["cwd"] = by_hash.get(k) or by_key.get(path_key(k))
            if r["cwd"]:
                r["cwd_source"] = "matched from folder name"
    repos = {}
    if not use_git or not shutil.which("git"):
        return repos
    for c in cwds:
        repos[c] = repo_info(c)
    for r in rows:
        info = repos.get(r.get("cwd") or "")
        if not info or not info.get("is_git"):
            continue
        r["repo_root"] = info["root"]
        r["repo_remote"] = info["remotes"].get("origin") or next(
            iter(info["remotes"].values()), None)
        if r.get("started_at") and r.get("kind") == "session" and not r.get("git_commit"):
            # Newest commit on the current branch made before the session began.
            r["commit_before_start"] = git(info["root"], "rev-list", "-1",
                                           "--before=" + r["started_at"], "HEAD")
    return repos


# --------------------------------------------------------------------------
# Main
# --------------------------------------------------------------------------

def human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit) if unit != "B" else "%d B" % n
        n /= 1024.0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", default=".", help="folder for the zip (default: here)")
    ap.add_argument("--only", help="comma list of harnesses: " + ",".join(HARNESSES))
    ap.add_argument("--skip", help="comma list of harnesses to leave out")
    ap.add_argument("--list", action="store_true", help="show what would be copied, write nothing")
    ap.add_argument("--no-git", action="store_true", help="do not run git to look up repos")
    ap.add_argument("--level", type=int, default=6, help="zip compression 1-9 (default 6)")
    ap.add_argument("--max-file-mb", type=int, default=0, help="skip files above this size (0 = no limit)")
    args = ap.parse_args()

    chosen = [h for h in HARNESSES
              if (not args.only or h in args.only.split(","))
              and h not in (args.skip or "").split(",")]
    unknown = set((args.only or "").split(",") + (args.skip or "").split(",")) - set(HARNESSES) - {""}
    if unknown:
        ap.error("unknown harness: " + ", ".join(sorted(unknown)))

    if args.list:
        for h in chosen:
            for src in HARNESSES[h]:
                files = list(iter_files(src))
                size = sum(p.stat().st_size for p, _ in files)
                state = "%6d files %10s" % (len(files), human(size)) if src.root.is_dir() else "not installed"
                print("%-12s %-22s %s  %s" % (h, src.label, state, home_rel(src.root)))
        return

    out_dir = Path(args.out).expanduser()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    zip_path = out_dir / ("agent-sessions_%s_%s.zip" % (slug(HOST_NAME) or "host", stamp))
    part_path = zip_path.with_suffix(".zip.part")
    started = time.time()
    summary = {}

    with tempfile.TemporaryDirectory(dir=str(out_dir), prefix=".export-tmp-") as tmpdir, \
            zipfile.ZipFile(str(part_path), "w", zipfile.ZIP_DEFLATED, allowZip64=True) as zf:
        ex = Exporter(zf, tmpdir, args.level, args.max_file_mb * 1024 * 1024)
        for h in chosen:
            stat = {"files": 0, "bytes": 0, "skipped": 0, "sources": {}}
            for src in HARNESSES[h]:
                found = src.root.is_dir()
                stat["sources"][src.label] = {"root": home_rel(src.root), "found": found}
                for path, rel in iter_files(src):
                    row = ex.add(h, src, path, rel)
                    if "skipped" in row:
                        stat["skipped"] += 1
                    else:
                        stat["files"] += 1
                        stat["bytes"] += row.get("size", 0)
            summary[h] = stat
            print("%-12s %6d files %10s  %d skipped" % (
                h, stat["files"], human(stat["bytes"]), stat["skipped"]), flush=True)

        rows = []

        def add(harness, session_id, src=None, kind="session", **fields):
            row = {"harness": harness, "kind": kind, "session_id": session_id,
                   "raw_path": (ex.arc_by_src.get(str(src))
                                or ex.arc_by_src.get(str(src) + ".zst")) if src else None}
            row.update({k: v for k, v in fields.items() if v not in (None, {}, "")})
            if row.get("git_remote"):
                row["git_remote"] = clean_remote(row["git_remote"])
            rows.append(row)

        for h in chosen:
            try:
                INDEXERS[h](add)
            except Exception as e:  # the index is best effort; the raw copy is not
                ex.errors.append("index %s: %r" % (h, e))
        repos = resolve_repos(rows, not args.no_git)
        sessions = [r for r in rows if r["kind"] == "session"]
        for h in chosen:
            mine = [r for r in sessions if r["harness"] == h]
            summary[h]["sessions_indexed"] = len(mine)
            summary[h]["sessions_with_folder"] = sum(1 for r in mine if r.get("cwd"))
            summary[h]["sessions_with_repo"] = sum(1 for r in mine if r.get("repo_root"))

        manifest = {
            "tool": "export_agent_sessions.py", "version": VERSION,
            "created_at": iso(time.time()), "host": HOST_NAME,
            "user": current_user(), "os": SYSTEM,
            "runtime": platform.platform(),
            "home": str(HOME), "harnesses": summary, "errors": ex.errors,
            "layout": {
                "raw/<harness>/<source>/...": "files copied unchanged; sources are listed per harness above",
                "files.jsonl": "every file seen: path in zip, original path, size, mtime, skip reason",
                "sessions_index.jsonl": "one row per session (or workspace): folder, repo, branch, commit",
                "repos.json": "git root, remotes, HEAD and branch for every folder in the index",
            },
        }
        zf.writestr("manifest.json", json.dumps(manifest, indent=2))
        zf.writestr("files.jsonl", "".join(json.dumps(r) + "\n" for r in ex.files))
        zf.writestr("sessions_index.jsonl", "".join(json.dumps(r) + "\n" for r in rows))
        zf.writestr("repos.json", json.dumps(repos, indent=2))

    part_path.replace(zip_path)
    total = sum(s["bytes"] for s in summary.values())
    print("\nsessions indexed: %d, with a folder: %d, with a git repo: %d" % (
        len(sessions), sum(1 for r in sessions if r.get("cwd")),
        sum(1 for r in sessions if r.get("repo_root"))))
    if ex.errors:
        print("%d problems, listed in manifest.json; first: %s" % (len(ex.errors), ex.errors[0]))
    print("wrote %s  (%s raw -> %s, %d s)" % (
        zip_path, human(total), human(zip_path.stat().st_size), time.time() - started))


if __name__ == "__main__":
    sys.exit(main())
