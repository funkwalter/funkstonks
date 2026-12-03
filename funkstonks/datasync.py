"""The database follows its owner: the stand-alone build keeps moneyflow.db
in step with a private GitHub repo - without git, without Python.

Owner 2026-12-03: "ich will 2 separate programme haben. funkstonks und
funkstonks private. das private soll genauso upgedated werden mit der exe wie
das andere ... nur das privat halt eben mit meiner datenbank" - the same EXE
becomes the private one as soon as the secrets file next to it names a
private repo and a token. Without that file nothing here ever runs and
nothing of it is visible.

How both sides are compared: git's own fingerprint of a file (blob SHA) can
be computed locally, GitHub lists it for the file in the repo, and the SHA of
the last successful sync is remembered next to the database (SYNC_STATE).
No clocks are involved.

    local == remote                     in step
    local == remembered, remote differs GitHub is newer  -> download
    remote == remembered, local differs this one is newer -> upload
    both differ from the remembered one changed on both sides -> NOTHING is
                                        overwritten or uploaded, WARNUNG
                                        (the same rule as sync.sync_dev)

A download is written to a temp file, must open as SQLite, pass the
integrity check and be a funkSTONKS database; then the local database is
backed up (backup.backup_db, tag vor-abgleich) and the file is swapped. The
start-up sync runs before the database is opened, the upload at the end runs
when the app closes - also when the browser watchdog ends it. What a hard
power-off leaves undone is caught up at the next start.

The developer checkout keeps its git-based sync (sync.sync_dev) and never
uses this module; both write to the same repo and each fetches what the
other one pushed.

Network: api.github.com with the owner's token, only when configured. The
token lives in the secrets file, never in the database, the code or a log
line.
"""

import base64
import hashlib
import json
import os
import re
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime

from . import config
from .backup import backup_db
from .config import SECRETS_FILE
from .sync import TIMEOUT, checkout_mode

API = "https://api.github.com"
DB_NAME = "moneyflow.db"  # the path of the database in the private repo (where sync_dev commits it)
SYNC_STATE = "datasync_state.json"  # next to the database: {"base": <blob sha of the last sync>, "when"}
SECTION = "data_sync"  # key in the secrets file: {"repo": "owner/name", "token": "...", "enabled": true}
UPLOAD_LIMIT = 50 * 1024 * 1024  # the contents API takes the file as base64 inside one JSON request
DATA_SUBJECT = "Data"  # same subject as the data commits of the developer checkout

# What the pages show: last result and whether the owner has to decide.
STATE = {"text": "", "when": "", "conflict": False, "ok": True}


class SyncError(Exception):
    """Reason in German, without any secret in it."""


# ------------------------------------------------------------------ secrets file and local state
def _dir():
    return os.path.dirname(os.path.abspath(config.DB_PATH))


def read_secrets():
    try:
        with open(os.path.join(_dir(), SECRETS_FILE), encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_secrets(data):
    path = os.path.join(_dir(), SECRETS_FILE)
    if not data:
        if os.path.exists(path):
            os.remove(path)
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)


def settings():
    """{"repo", "token", "enabled"} from the secrets file, {} when not set up."""
    cfg = read_secrets().get(SECTION)
    if not isinstance(cfg, dict) or not cfg.get("repo") or not cfg.get("token"):
        return {}
    return {
        "repo": str(cfg["repo"]).strip(),
        "token": str(cfg["token"]).strip(),
        "enabled": cfg.get("enabled", True) is not False,
    }


def save_settings(repo=None, token=None, enabled=None, remove=False):
    data = read_secrets()
    if remove:
        data.pop(SECTION, None)
    else:
        cfg = dict(data.get(SECTION) or {})
        for key, value in (("repo", repo), ("token", token), ("enabled", enabled)):
            if value is not None:
                cfg[key] = value
        data[SECTION] = cfg
    write_secrets(data)


def active():
    """Set up, switched on, and not the developer checkout (git syncs there)."""
    cfg = settings()
    return bool(cfg) and cfg["enabled"] and checkout_mode() != "dev"


def _base():
    try:
        with open(os.path.join(_dir(), SYNC_STATE), encoding="utf-8") as f:
            return str(json.load(f).get("base") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def _remember(sha):
    with open(os.path.join(_dir(), SYNC_STATE), "w", encoding="utf-8") as f:
        json.dump({"base": sha, "when": datetime.now().strftime("%Y-%m-%d %H:%M")}, f)


def _result(ok, text, conflict=False):
    STATE.update(ok=ok, text=text, conflict=conflict, when=datetime.now().strftime("%Y-%m-%d %H:%M"))
    return {"ok": ok, "text": text, "conflict": conflict}


# ------------------------------------------------------------------ GitHub
def blob_sha(data):
    """git's fingerprint of a file with this content."""
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def http(method, url, token, body=None, raw=False):
    """One request to the GitHub API -> (status, bytes). Swapped out in the tests."""
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github.raw+json" if raw else "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    req.add_header("User-Agent", "funkSTONKS")
    if body is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT * 4 if body is not None or raw else TIMEOUT) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def _call(request, method, path, cfg, body=None, raw=False):
    try:
        status, data = request(method, API + path, cfg["token"], body, raw)
    except Exception as e:
        raise SyncError("keine Verbindung zu GitHub (offline?)") from e
    if status in (401, 403):
        raise SyncError("GitHub lehnt das Token ab (abgelaufen oder ohne Recht „Contents“ für dieses Repo).")
    return status, data


def remote_sha(cfg, request=None):
    """(blob SHA of the database in the repo or '' when it is not there yet, branch)."""
    request = request or http
    status, data = _call(request, "GET", f"/repos/{cfg['repo']}", cfg)
    if status == 404:
        raise SyncError("Das Repo gibt es nicht oder das Token darf es nicht sehen.")
    if status != 200:
        raise SyncError(f"GitHub antwortet mit Status {status}.")
    branch = json.loads(data).get("default_branch") or "main"
    status, data = _call(request, "GET", f"/repos/{cfg['repo']}/git/trees/{branch}", cfg)
    if status in (404, 409):  # empty repo: no branch yet
        return "", branch
    if status != 200:
        raise SyncError(f"GitHub antwortet mit Status {status}.")
    for entry in json.loads(data).get("tree", []):
        if entry.get("path") == DB_NAME and entry.get("type") == "blob":
            return entry["sha"], branch
    return "", branch


def _local_bytes():
    """The database file as it is, or None. A journal a crash left behind is
    rolled back first (opening the file does that); a write lock makes sure
    no request is in the middle of a change while the bytes are read."""
    path = config.DB_PATH
    if not os.path.exists(path):
        return None
    con = sqlite3.connect(path, timeout=10)
    try:
        con.execute("BEGIN IMMEDIATE")
        with open(path, "rb") as f:
            return f.read()
    finally:
        con.rollback()
        con.close()


def _download(cfg, sha, branch, request):
    status, data = _call(request, "GET", f"/repos/{cfg['repo']}/contents/{DB_NAME}?ref={branch}", cfg, raw=True)
    if status != 200:
        raise SyncError(f"Download fehlgeschlagen (Status {status}).")
    if blob_sha(data) != sha:
        raise SyncError("Der Download ist unvollständig – die Datenbank hier bleibt, wie sie ist.")
    tmp = config.DB_PATH + ".download"
    with open(tmp, "wb") as f:
        f.write(data)
    try:
        con = sqlite3.connect(f"file:{tmp}?mode=ro", uri=True)
        try:
            healthy = con.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            ours = con.execute("SELECT COUNT(*) FROM sqlite_master WHERE name='transactions'").fetchone()[0] == 1
        finally:
            con.close()
    except sqlite3.DatabaseError:
        healthy = ours = False
    if not (healthy and ours):
        os.remove(tmp)
        raise SyncError(
            "Die Datei von GitHub ist keine unbeschädigte funkSTONKS-Datenbank – die hier bleibt, wie sie ist."
        )
    backup = backup_db("vor-abgleich")  # None when there is no local database yet
    os.replace(tmp, config.DB_PATH)
    _remember(sha)
    return backup


def _upload(cfg, data, replaces, branch, request):
    if len(data) > UPLOAD_LIMIT:
        raise SyncError("Die Datenbank ist zu groß für den Abgleich über GitHub.")
    body = {
        "message": f"{DATA_SUBJECT} {datetime.now():%Y-%m-%d %H:%M}",
        "content": base64.b64encode(data).decode("ascii"),
        "branch": branch,
    }
    if replaces:
        body["sha"] = replaces
    status, answer = _call(
        request, "PUT", f"/repos/{cfg['repo']}/contents/{DB_NAME}", cfg, json.dumps(body).encode("utf-8")
    )
    if status == 409 or status == 422:
        raise SyncError("GitHub hat inzwischen einen anderen Stand – nichts hochgeladen.")
    if status not in (200, 201):
        raise SyncError(f"Upload fehlgeschlagen (Status {status}).")
    _remember(blob_sha(data))


# ------------------------------------------------------------------ the sync itself
CONFLICT = (
    "WARNUNG Datenbank hier und auf GitHub wurden beide geändert – nichts überschrieben, nichts hochgeladen. "
    "Unter Einstellungen → Datenbank-Abgleich entscheiden, welcher Stand gilt."
)


def sync(request=None, direction="", upload_only=False):
    """Bring the local database and the one in the repo in step.

    direction "" decides by the table in the module docstring. "download" /
    "upload" are the owner's explicit decision after a conflict (or at the
    first connection of a device that already has a database): that side
    wins, the local database is backed up before it is replaced.
    upload_only (closing the app): never replace the local file, only push
    it when it is the newer one. Returns {"ok", "text", "conflict"}."""
    cfg = settings()
    if not cfg:
        return _result(True, "")
    request = request or http
    try:
        remote, branch = remote_sha(cfg, request)
        data = _local_bytes()
        local = blob_sha(data) if data is not None else ""
        base = _base()
        if direction == "download" or (not direction and remote and (not local or (local == base and remote != base))):
            if not remote:
                raise SyncError("Auf GitHub liegt noch keine Datenbank.")
            if upload_only:
                return _result(True, "auf GitHub liegt ein neuerer Stand – er wird beim nächsten Start geholt")
            if local == remote:
                _remember(remote)
                return _result(True, "aktuell")
            backup = _download(cfg, remote, branch, request)
            return _result(
                True,
                "neueren Stand von GitHub geholt" + (f" (bisherige Datenbank gesichert: {backup})" if backup else ""),
            )
        if not local:
            return _result(True, "noch keine Datenbank – nichts abzugleichen")
        if local == remote:
            if base != remote:
                _remember(remote)
            return _result(True, "aktuell")
        if direction == "upload" or not remote or remote == base:
            _upload(cfg, data, remote, branch, request)
            return _result(True, "Datenbank auf GitHub gesichert")
        return _result(False, CONFLICT, conflict=True)
    except SyncError as e:
        return _result(False, "WARNUNG Datenbank-Abgleich: " + str(e))
    except (OSError, sqlite3.Error) as e:
        return _result(False, f"WARNUNG Datenbank-Abgleich nicht möglich ({type(e).__name__}).")


def sync_at_start(request=None):
    """main() calls this BEFORE the database is opened."""
    if not active():
        return None
    res = sync(request)
    if res["text"]:
        print("Datenbank:", res["text"])
    return res


def sync_at_exit(request=None):
    """Called when the app closes: push what changed, never replace anything."""
    if not active():
        return None
    return sync(request, upload_only=True)


TOKEN_PREFIXES = ("github_pat_", "ghp_", "gho_", "ghu_", "ghs_")


def repo_slug(text):
    """'owner/name' out of what people paste into the repo field: the plain
    form, an address from the browser (with or without https://, with
    /tree/main behind it), a clone address. '' when no account is in it."""
    t = (text or "").strip()
    t = re.sub(r"^(?:https?://)?(?:www\.)?github\.com[/:]|^git@github\.com:", "", t, flags=re.I)
    t = re.split(r"[?#\s]", t, maxsplit=1)[0].strip("/")
    parts = [p for p in t.split("/") if p]
    if len(parts) < 2:
        return ""
    return parts[0] + "/" + re.sub(r"\.git$", "", parts[1])


def connect(repo, token, request=None):
    """Check a repo and a token and store them when they work. Returns
    {"ok", "text"}; nothing is saved when GitHub refuses. The message says
    which of the two fields is the problem (the first user got „Repo als
    konto/name und ein Token angeben“ and could not tell) - and never
    repeats a token, not even one pasted into the wrong field."""
    entered, token = (repo or "").strip(), (token or "").strip()
    if entered.startswith(TOKEN_PREFIXES):
        return {
            "ok": False,
            "text": "FEHLER Im ersten Feld steht ein Token – dort gehört das Repo hin (konto/name), das Token ins zweite Feld.",
        }
    repo = repo_slug(entered)
    if not repo:
        return {
            "ok": False,
            "text": "FEHLER Im ersten Feld fehlt das Repo in der Form konto/name, zum Beispiel meinkonto/funkstonks-private.",
        }
    if not token:
        return {"ok": False, "text": "FEHLER Das Feld für das Token ist leer."}
    try:
        remote_sha({"repo": repo, "token": token}, request or http)
    except SyncError as e:
        return {"ok": False, "text": "FEHLER " + str(e)}
    save_settings(repo=repo, token=token, enabled=True)
    return {"ok": True, "text": "Verbunden mit " + repo}
