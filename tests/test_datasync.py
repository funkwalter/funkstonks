"""Database sync of the stand-alone build with a private GitHub repo
(funkstonks/datasync.py): two 'devices' (two folders) and a fake GitHub -
nothing goes online.

Checked: unchanged / local newer / remote newer / changed on both sides /
offline / damaged download / token rejected; that a download backs up the
local database first and replaces it only by a healthy one; that closing the
app only uploads; that the developer checkout never takes part; that the
token stays in the secrets file and out of the database and every text."""

import base64
import json
import os
import sqlite3
import tempfile

from _harness import check, finish
from _ui_common import m

from funkstonks import datasync, views_manage
from funkstonks import web as web_module

TOKEN = "github_pat_TESTTOKEN123"
REPO = "owner/private"


class GitHub:
    """A repo with (at most) one moneyflow.db, as the GitHub API shows it."""

    def __init__(self):
        self.content, self.sha = None, ""
        self.token, self.offline, self.cut = TOKEN, False, False
        self.calls, self.messages = [], []

    def __call__(self, method, url, token, body=None, raw=False):
        path = url.split("api.github.com", 1)[1]
        self.calls.append((method, path))
        if self.offline:
            raise OSError("no network")
        if token != self.token:
            return 401, b'{"message": "Bad credentials"}'
        if method == "GET" and path == f"/repos/{REPO}":
            return 200, json.dumps({"default_branch": "master"}).encode()
        if method == "GET" and path == "/repos/owner/missing":
            return 404, b"{}"
        if method == "GET" and path == f"/repos/{REPO}/git/trees/master":
            tree = [{"path": "app.py", "type": "blob", "sha": "0" * 40}]
            if self.content is not None:
                tree.append({"path": "moneyflow.db", "type": "blob", "sha": self.sha})
            return 200, json.dumps({"tree": tree, "truncated": False}).encode()
        if method == "GET" and path.startswith(f"/repos/{REPO}/contents/moneyflow.db") and raw:
            return 200, self.content[: len(self.content) // 2] if self.cut else self.content
        if method == "PUT" and path == f"/repos/{REPO}/contents/moneyflow.db":
            req = json.loads(body)
            if self.content is not None and req.get("sha") != self.sha:
                return 409, b'{"message": "does not match"}'
            self.put(base64.b64decode(req["content"]))
            self.messages.append(req["message"])
            return 200, b"{}"
        raise AssertionError((method, path))

    def put(self, content):
        self.content, self.sha = content, datasync.blob_sha(content)

    def n(self, method):
        return sum(1 for c in self.calls if c[0] == method)


def use(folder):
    """Switch to the device whose database lies in folder."""
    os.makedirs(folder, exist_ok=True)
    m.DB_PATH = os.path.join(folder, "moneyflow.db")
    datasync.STATE.update(text="", when="", conflict=False, ok=True)
    return m.DB_PATH


def data(path):
    with open(path, "rb") as f:
        return f.read()


def change(path, label):
    con = sqlite3.connect(path)
    con.execute(
        "INSERT INTO transactions(source,booking_date,partner,description,amount,currency,raw_hash) "
        "VALUES('manual','2026-12-01',?,'x',-1,'EUR',?)",
        (label, "t-" + label),
    )
    con.commit()
    con.close()


def partners(path):
    con = sqlite3.connect(path)
    out = sorted(r[0] for r in con.execute("SELECT partner FROM transactions WHERE source='manual'"))
    con.close()
    return out


def backups(folder):
    d = os.path.join(folder, "backups")
    return sorted(os.listdir(d)) if os.path.isdir(d) else []


def test_datasync():
    tmp = tempfile.mkdtemp()
    real = (datasync.checkout_mode, datasync.http, web_module.checkout_mode, views_manage.checkout_mode)
    try:
        _run(tmp)
    finally:
        datasync.checkout_mode, datasync.http, web_module.checkout_mode, views_manage.checkout_mode = real
        datasync.STATE.update(text="", when="", conflict=False, ok=True)
    finish()


def _run(tmp):
    gh = GitHub()
    datasync.http = gh
    datasync.checkout_mode = lambda root=None: "frozen"
    dir_a, dir_b = os.path.join(tmp, "A"), os.path.join(tmp, "B")
    a = use(dir_a)
    m.init_db()

    print("1) Not set up: nothing happens")
    check("blob_sha is git's fingerprint", m.blob_sha(b"hello\n") == "ce013625030ba8dba906f756967f9e9ca394464a")
    check(
        "no secrets file: inactive, no request", not datasync.active() and m.sync_at_start() is None and gh.calls == []
    )

    print("2) Connecting: only a repo and a token that work are stored")
    gh.token = "another"
    res = datasync.connect(REPO, TOKEN)
    check(
        "rejected token -> FEHLER, nothing stored",
        not res["ok"] and res["text"].startswith("FEHLER") and datasync.settings() == {},
        res,
    )
    check("the token is not repeated in the message", TOKEN not in res["text"])
    gh.token = TOKEN
    check("unknown repo -> FEHLER", not datasync.connect("owner/missing", TOKEN)["ok"] and datasync.settings() == {})
    before = len(gh.calls)
    res = datasync.connect("nur-ein-wort", TOKEN)
    check(
        "repo without an account -> FEHLER names the first field",
        not res["ok"] and "ersten Feld" in res["text"] and "konto/name" in res["text"],
        res,
    )
    res = datasync.connect(REPO, "  ")
    check("empty token -> FEHLER names the token field", not res["ok"] and "Token ist leer" in res["text"], res)
    res = datasync.connect(TOKEN, REPO)
    check(
        "fields swapped -> says so and does not repeat the token",
        not res["ok"] and "ersten Feld steht ein Token" in res["text"] and TOKEN not in res["text"],
        res,
    )
    check("none of these asked GitHub or stored anything", len(gh.calls) == before and datasync.settings() == {})
    for pasted in (
        "owner/private",
        " owner/private/ ",
        "github.com/owner/private",
        "https://github.com/owner/private",
        "https://github.com/owner/private.git",
        "https://www.github.com/owner/private/tree/master?tab=readme",
        "git@github.com:owner/private.git",
    ):
        check(
            f"repo field understands {pasted.strip()!r}", datasync.repo_slug(pasted) == REPO, datasync.repo_slug(pasted)
        )
    res = datasync.connect("https://github.com/owner/private.git", TOKEN)
    check("works (address form accepted)", res["ok"] and datasync.settings()["repo"] == REPO and datasync.active(), res)
    secrets_path = os.path.join(dir_a, m.SECRETS_FILE)
    check("token lies in the secrets file next to the database", TOKEN in open(secrets_path, encoding="utf-8").read())
    check("and not in the database", TOKEN.encode() not in data(a))

    print("3) First sync: the repo has no database yet -> upload")
    res = m.sync_at_start()
    check("uploaded", res["ok"] and gh.content == data(a) and gh.n("PUT") == 1, res)
    check("commit subject like the developer checkout's", gh.messages[-1].startswith("Data 20"), gh.messages)
    check("token not in the result", TOKEN not in json.dumps(res))

    print("4) Unchanged: no upload, no download")
    before = len(gh.calls)
    res = m.sync_at_start()
    check(
        "aktuell with two reading requests",
        res["ok"] and res["text"] == "aktuell" and gh.n("PUT") == 1 and len(gh.calls) == before + 2,
        gh.calls[before:],
    )
    res = m.sync_at_exit()
    check("closing unchanged: nothing uploaded", res["text"] == "aktuell" and gh.n("PUT") == 1, res)

    print("5) Local newer: uploaded when the app closes")
    change(a, "from A")
    res = m.sync_at_exit()
    check("uploaded at exit", res["ok"] and gh.content == data(a) and gh.n("PUT") == 2, res)

    print("6) A second device without a database: download")
    b = use(dir_b)
    datasync.save_settings(repo=REPO, token=TOKEN, enabled=True)
    res = m.sync_at_start()
    check("downloaded, byte for byte", res["ok"] and data(b) == gh.content and partners(b) == ["from A"], res)
    check("nothing to back up on a fresh device", backups(dir_b) == [])
    check("no temp file left", not os.path.exists(b + ".download"))

    print("7) Remote newer: local database backed up, then replaced")
    use(dir_a)
    change(a, "second from A")
    m.sync_at_exit()
    use(dir_b)
    old_b = data(b)
    res = m.sync_at_exit()
    check("closing never replaces the local database", data(b) == old_b and "nächsten Start" in res["text"], res)
    res = m.sync_at_start()
    check(
        "newer state fetched at start",
        res["ok"] and partners(b) == ["from A", "second from A"] and data(b) == gh.content,
        res,
    )
    bk = backups(dir_b)
    check("one backup, tagged vor-abgleich", len(bk) == 1 and "_vor-abgleich" in bk[0], bk)
    check("the backup is the database from before", partners(os.path.join(dir_b, "backups", bk[0])) == ["from A"])
    check("named in the list of backups", [x["tag"] for x in m.list_backups()] == ["vor Abgleich mit GitHub"])

    print("8) Changed on both sides: nothing overwritten, nothing uploaded")
    use(dir_a)
    m.sync_at_start()  # A is in step again (it uploaded last)
    change(a, "third from A")
    m.sync_at_exit()
    use(dir_b)
    change(b, "only on B")
    mine, theirs, puts = data(b), gh.content, gh.n("PUT")
    res = m.sync_at_start()
    check("WARNUNG, marked as conflict", not res["ok"] and res["conflict"] and res["text"].startswith("WARNUNG"), res)
    check("local database untouched", data(b) == mine)
    check("GitHub untouched", gh.content == theirs and gh.n("PUT") == puts)
    res = m.sync_at_exit()
    check("closing does not upload over it either", res["conflict"] and gh.content == theirs and data(b) == mine, res)
    res = datasync.sync(direction="download")
    check("owner decides for GitHub: fetched", res["ok"] and data(b) == theirs and "only on B" not in partners(b), res)
    check(
        "his local state is in a backup",
        any("only on B" in partners(os.path.join(dir_b, "backups", f)) for f in backups(dir_b)),
    )
    use(dir_a)
    change(a, "fourth from A")
    m.sync_at_exit()
    use(dir_b)
    change(b, "B wins")
    res = m.sync_at_start()
    check("conflict again", res["conflict"], res)
    res = datasync.sync(direction="upload")
    check(
        "owner decides for this device: uploaded", res["ok"] and gh.content == data(b) and "B wins" in partners(b), res
    )
    check("in step afterwards", m.sync_at_start()["text"] == "aktuell")

    print("9) Offline")
    change(b, "while offline")
    gh.offline = True
    mine, puts = data(b), gh.n("PUT")
    res = m.sync_at_start()
    check(
        "WARNUNG, local database untouched",
        not res["ok"] and "offline" in res["text"] and not res["conflict"] and data(b) == mine,
        res,
    )
    gh.offline = False
    check("caught up at the next start", m.sync_at_start()["ok"] and gh.content == mine and gh.n("PUT") == puts + 1)

    print("10) Damaged download: the local database stays")
    use(dir_a)
    m.sync_at_start()
    change(a, "fifth from A")
    m.sync_at_exit()
    use(dir_b)
    mine, n_backups = data(b), len(backups(dir_b))
    gh.cut = True
    res = m.sync_at_start()
    check("cut-off download -> WARNUNG", not res["ok"] and "unvollständig" in res["text"], res)
    check(
        "database untouched, no backup, no temp file",
        data(b) == mine and len(backups(dir_b)) == n_backups and not os.path.exists(b + ".download"),
    )
    gh.cut = False
    good = gh.content
    gh.put(b"this is not a database at all")
    res = m.sync_at_start()
    check("file that is no database -> WARNUNG", not res["ok"] and "keine unbeschädigte" in res["text"], res)
    check("database untouched, no temp file", data(b) == mine and not os.path.exists(b + ".download"))
    empty = os.path.join(tmp, "empty.db")
    sqlite3.connect(empty).close()
    con = sqlite3.connect(empty)
    con.execute("CREATE TABLE other(x)")
    con.commit()
    con.close()
    gh.put(data(empty))
    res = m.sync_at_start()
    check("healthy SQLite file that is not a funkSTONKS database -> WARNUNG", not res["ok"] and data(b) == mine, res)
    gh.put(good)
    check("the real one is fetched", m.sync_at_start()["ok"] and data(b) == good)

    print("11) Token rejected")
    gh.token = "revoked"
    mine = data(b)
    res = m.sync_at_start()
    check(
        "WARNUNG names the token, not its value",
        not res["ok"] and "Token" in res["text"] and TOKEN not in res["text"],
        res,
    )
    check("database untouched", data(b) == mine)
    gh.token = TOKEN

    print("12) Switched off, and the developer checkout")
    before = len(gh.calls)
    datasync.save_settings(enabled=False)
    check(
        "switched off: inactive, no request",
        not datasync.active() and m.sync_at_start() is None and m.sync_at_exit() is None and len(gh.calls) == before,
    )
    datasync.save_settings(enabled=True)
    datasync.checkout_mode = lambda root=None: "dev"
    check(
        "developer checkout: git syncs, this never runs",
        not datasync.active() and m.sync_at_start() is None and len(gh.calls) == before,
    )
    datasync.checkout_mode = lambda root=None: "frozen"

    print("13) No updater and no publication touches the files")
    check(
        "secrets and sync state are kept by every updater",
        {m.SECRETS_FILE, datasync.SYNC_STATE, "moneyflow.db.download"} <= set(m.KEEP_FILES),
        m.KEEP_FILES,
    )
    check("secrets file excluded from the public snapshot", m.SECRETS_FILE in m.SHARE_EXCLUDE)

    print("14) Settings page")
    m.app.config["TESTING"] = True
    m.app.secret_key = "t"
    c = m.app.test_client()
    web_module.checkout_mode = views_manage.checkout_mode = lambda root=None: "frozen"
    page = c.get("/einstellungen").get_data(as_text=True)
    check("connected: repo shown, token nowhere", REPO in page and TOKEN not in page and 'value="sync"' in page)
    check("no decision buttons while in step", "datasync-download" not in page)
    use(dir_a)
    m.sync_at_start()
    change(a, "sixth from A")
    m.sync_at_exit()
    use(dir_b)
    change(b, "B again")
    mine = data(b)
    page = c.post("/datasync", data={"action": "sync"}, follow_redirects=True).get_data(as_text=True)
    check(
        "conflict: WARNUNG and both decision buttons",
        "beide geändert" in page and "datasync-download" in page and "datasync-upload" in page,
    )
    check("still nothing overwritten", data(b) == mine)
    check("banner on every page", "datasync-banner" in c.get("/hilfe").get_data(as_text=True))
    page = c.post("/datasync", data={"action": "download"}, follow_redirects=True).get_data(as_text=True)
    check(
        "decision taken in the browser: fetched, banner gone", data(b) == gh.content and "datasync-banner" not in page
    )
    c.post("/datasync", data={"action": "toggle"})
    check("switch stored in the secrets file", datasync.settings()["enabled"] is False)
    c.post("/datasync", data={"action": "remove"})
    check(
        "access removed: secrets file gone",
        datasync.settings() == {} and not os.path.exists(os.path.join(dir_b, m.SECRETS_FILE)),
    )
    page = c.get("/einstellungen").get_data(as_text=True)
    check("back to the connect form", 'name="token"' in page and REPO not in page)
    gh.token = "another"
    page = c.post(
        "/datasync", data={"action": "connect", "repo": REPO, "token": TOKEN}, follow_redirects=True
    ).get_data(as_text=True)
    check(
        "connect with a rejected token: FEHLER, nothing stored, token not echoed",
        "FEHLER" in page and datasync.settings() == {} and TOKEN not in page,
    )
    gh.token = TOKEN
    c.post("/datasync", data={"action": "connect", "repo": REPO, "token": TOKEN})
    check("connect from the form", datasync.settings().get("repo") == REPO)
    web_module.checkout_mode = views_manage.checkout_mode = lambda root=None: "dev"
    page = c.get("/einstellungen").get_data(as_text=True)
    check("developer checkout: no card", 'id="datasync"' not in page)
    before = len(gh.calls)
    c.post("/datasync", data={"action": "sync"})
    check("developer checkout: the route does nothing", len(gh.calls) == before)
