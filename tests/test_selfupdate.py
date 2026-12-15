"""Self-update of the stand-alone build (funkstonks/selfupdate.py): a fake
GitHub (http_get), a fake installation in a temp folder and fake process
starts - nothing goes online, no EXE runs.

Checked: up to date / newer build / wrong checksum / download cut off /
offline / loop guard / setting off; that a failed build is not tried again by
itself; that the installer waits for the old process, swaps only program
files, rolls back when a rename fails and never touches the database, its
journal, backups/, uploads/ or the secrets file."""

import io
import json
import os
import subprocess
import sys
import urllib.error
import zipfile
from hashlib import sha256

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
from _harness import check, finish  # noqa: E402
from _ui_common import setup

from funkstonks import config, selfupdate
from funkstonks import web as web_module
from funkstonks.sync import STATE

REAL_RENAME = selfupdate._rename
OLD, NEW, NEWER = "aaaa11112222", "bbbb33334444", "cccc55556666"
DATA = {
    "moneyflow.db": b"the database",
    "moneyflow.db-journal": b"its journal",
    "backups/moneyflow_2026.db": b"a backup",
    "uploads/konto.csv": b"an upload",
    "funkstonks.secrets.json": b'{"token": "secret"}',
}


def write(root, rel, data):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data if isinstance(data, bytes) else data.encode("utf-8"))


def read(root, rel):
    with open(os.path.join(root, rel), "rb") as f:
        return f.read()


def make_install(tmp, name, source=OLD, version="1.2.7"):
    """A folder as the EXE user has it: program files of the old build plus data."""
    root = os.path.join(tmp, name)
    write(root, "funkSTONKS.exe", b"old exe")
    write(root, "_internal/app.dll", b"old dll")
    write(root, "_internal/build.json", json.dumps({"version": version, "source": source}))
    write(root, "update.json", json.dumps({"repo": "owner/repo", "source": source, "version": "1.2"}))
    for rel, data in DATA.items():
        write(root, rel, data)
    return root


def data_intact(root):
    return all(read(root, rel) == data for rel, data in DATA.items())


def program(root):
    """(exe, dll, source of the bundle) - which build's program files lie in root."""
    return (
        read(root, "funkSTONKS.exe"),
        read(root, "_internal/app.dll"),
        json.loads(read(root, "_internal/build.json"))["source"],
    )


OLD_PROGRAM, NEW_PROGRAM = (b"old exe", b"old dll", OLD), (b"new exe", b"new dll", NEW)


def make_zip(source, version="1.2.8", extra=None):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("funkSTONKS/funkSTONKS.exe", b"new exe")
        z.writestr("funkSTONKS/_internal/app.dll", b"new dll")
        z.writestr("funkSTONKS/_internal/build.json", json.dumps({"version": version, "source": source}))
        z.writestr("funkSTONKS/update.json", json.dumps({"repo": "owner/repo", "source": source, "version": "1.2"}))
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


class Github:
    """Fake GitHub: the latest release with ZIP, checksum file and update.json."""

    def __init__(self, version, source, data=None):
        self.version, self.source = version, source
        self.data = make_zip(source, version) if data is None else data
        self.sha = sha256(self.data).hexdigest()
        self.digest = "sha256:" + self.sha
        self.offline = self.rate_limited = self.cut = self.zip_fails = False
        self.calls = []

    def __call__(self, url, limit=None):
        self.calls.append(url)
        if self.offline:
            raise OSError("no network")
        if self.rate_limited:
            raise urllib.error.HTTPError(url, 403, "rate limit exceeded", None, None)
        if url.endswith(".zip"):
            if self.zip_fails:
                raise TimeoutError("timed out")
            return self.data[: len(self.data) // 2] if self.cut else self.data
        if url.endswith(".sha256"):
            return f"{self.sha}  funkSTONKS.zip\n".encode()
        if url.endswith("/update.json"):
            return json.dumps({"repo": "owner/repo", "source": self.source, "version": "1.2"}).encode()
        name = f"funkSTONKS-v{self.version}-windows.zip"
        base = f"https://example.invalid/v{self.version}/"
        return json.dumps(
            {
                "tag_name": "v" + self.version,
                "html_url": f"https://github.com/owner/repo/releases/tag/v{self.version}",
                "assets": [
                    {"name": name, "browser_download_url": base + name, "digest": self.digest},
                    {"name": name + ".sha256", "browser_download_url": base + name + ".sha256"},
                    {"name": "update.json", "browser_download_url": base + "update.json"},
                ],
            }
        ).encode()

    def downloads(self):
        return sum(u.endswith(".zip") for u in self.calls)


class Proc:
    def __init__(self, running):
        self.running, self.killed = running, False

    def poll(self):
        return None if self.running and not self.killed else 1

    def kill(self):
        self.killed = True


class Launcher:
    """Fake process start. As installer it reports ready (or not): `ready`
    True -> writes the READY file, 'crash' -> exits at once, 'hang' -> runs
    but never reports."""

    def __init__(self, root, ready=True):
        self.root, self.ready = root, ready
        self.calls, self.procs = [], []

    def __call__(self, cmd, cwd, restarted=False):
        self.calls.append((cmd, cwd, restarted))
        if selfupdate.INSTALL_ARG in cmd and self.ready is True:
            write(self.root, "update_tmp/ready", b"")
        self.procs.append(Proc(running=self.ready != "crash"))
        return self.procs[-1]


def check_as(root, gh, m):
    """The release check as the build installed in root would run it. Returns
    the offered update with the platform switch forced on, so that the steps
    behind it are tested on every platform."""
    config.RES_DIR = os.path.join(root, "_internal")
    res = m.check_frozen(root, get=gh)
    if res["update"]:
        STATE["update"] = dict(res["update"], self_update=True, auto=bool(res["update"]["source"]))
    return res


def test_selfupdate():
    m, c, tmp = setup()
    res_dir = config.RES_DIR
    env_before = os.environ.pop(m.RESTART_ENV, None)
    real_mode = web_module.checkout_mode
    try:
        _run(m, c, tmp)
    finally:
        config.RES_DIR = res_dir
        selfupdate._rename = REAL_RENAME
        web_module.checkout_mode = real_mode
        STATE.update(mode="none", text="", update=None, when="", failed="")
        os.environ.pop(m.RESTART_ENV, None)
        if env_before is not None:
            os.environ[m.RESTART_ENV] = env_before
    finish()


def _run(m, c, tmp):
    def no_sleep(seconds):
        pass

    print("1) Up to date: nothing is downloaded")
    root = make_install(tmp, "uptodate")
    gh = Github("1.2.7", OLD)
    res = check_as(root, gh, m)
    check("own release: aktuell", res["ok"] and res["update"] is None, res)
    check("one request, no download", len(gh.calls) == 1 and gh.downloads() == 0, gh.calls)
    check("auto_update: start normally", m.auto_update(root, get=gh, launch=Launcher(root)) is False)
    gh = Github("1.2.9", OLD)  # "Run workflow" by hand: new version number, same code
    res = check_as(root, gh, m)
    check("rebuilt from the same code: aktuell", res["update"] is None and gh.downloads() == 0, res)
    check("its update.json was asked", gh.calls[-1].endswith("/update.json"), gh.calls)

    print("2) Newer build: staged, handed over, installed")
    root = make_install(tmp, "newer")
    gh = Github("1.2.8", NEW)
    res = check_as(root, gh, m)
    upd = res["update"]
    check("offered with its source", upd and upd["source"] == NEW and upd["version"] == "1.2.8", upd)
    check(
        "silent update only where the build can install itself (Windows)",
        upd["auto"] == upd["self_update"] == (os.name == "nt"),
        upd,
    )
    check("checksum file and GitHub's digest known", upd["sha256"].endswith(".zip.sha256") and upd["digest"], upd)
    launcher = Launcher(root)
    check("auto_update: exit, the installer has taken over", m.auto_update(root, get=gh, launch=launcher) is True)
    staged = os.path.join(root, "update_tmp", "funkSTONKS")
    cmd, cwd, restarted = launcher.calls[0]
    check(
        "the NEW version was started as installer for this folder and this process",
        cmd == [os.path.join(staged, "funkSTONKS.exe"), m.INSTALL_ARG, root, str(os.getpid())] and cwd == staged,
        cmd,
    )
    check("staged build is the new one", program(staged) == NEW_PROGRAM, program(staged))
    check("installation untouched so far", program(root) == OLD_PROGRAM and data_intact(root))
    check("no failure noted", m.read_update_state(root) == {} and STATE["failed"] == "")
    alive = iter([True, True, False])
    polled = []

    def old_process(pid):
        polled.append(pid)
        return next(alive)

    launcher = Launcher(root)
    code = m.install_update(root, "4242", staged=staged, alive=old_process, launch=launcher, sleep=no_sleep)
    check("installer: exit code 0", code == 0, code)
    check("waited until the old process was gone", polled == ["4242", "4242", "4242"], polled)
    check("program files are the new build", program(root) == NEW_PROGRAM, program(root))
    check("update.json next to the EXE names the new source", json.loads(read(root, "update.json"))["source"] == NEW)
    check("database, journal, backups, uploads, secrets untouched", data_intact(root))
    check("old program kept until the new one has started", read(root, "update_old/funkSTONKS.exe") == b"old exe")
    check(
        "installed EXE started, marked as restarted",
        launcher.calls == [([os.path.join(root, "funkSTONKS.exe")], root, True)],
        launcher.calls,
    )
    m.cleanup_update_dirs(root)
    left = sorted(n for n in os.listdir(root) if n.startswith("update_"))
    check("leftovers removed at the next start", left == [], left)
    res = check_as(root, gh, m)
    check("the updated build sees itself as aktuell", res["update"] is None, res)

    print("3) Wrong checksum: nothing touched, noted, banner")
    root = make_install(tmp, "badsum")
    gh = Github("1.2.8", NEW)
    gh.sha = "0" * 64
    check_as(root, gh, m)
    launcher = Launcher(root)
    check("auto_update: start normally", m.auto_update(root, get=gh, launch=launcher) is False)
    check("installer never started", launcher.calls == [])
    check("installation untouched", program(root) == OLD_PROGRAM and data_intact(root))
    state = m.read_update_state(root)
    check(
        "failed build noted next to the EXE", state.get("failed") == NEW and "Prüfsumme" in state.get("text", ""), state
    )
    check("reason for the banner", "Prüfsumme" in STATE["failed"], STATE["failed"])
    check("nothing unpacked", not os.path.exists(os.path.join(root, "update_tmp", "funkSTONKS")))
    r = c.get("/hilfe")
    page = r.get_data(as_text=True)
    check(
        "banner: Update fehlgeschlagen, with the button", "Update fehlgeschlagen" in page and 'action="/update"' in page
    )

    print("4) The same failed build is not tried again by itself")
    gh = Github("1.2.8", NEW)  # the download would work now
    res = check_as(root, gh, m)
    check("still offered, failure still shown", res["update"] and "Prüfsumme" in STATE["failed"], STATE["failed"])
    check("auto_update: start normally, no download", m.auto_update(root, get=gh, launch=launcher) is False)
    check("ZIP not requested", gh.downloads() == 0, gh.calls)
    gh.offline = True
    res = check_as(root, gh, m)
    check("offline later: failure still shown", not res["ok"] and "Prüfsumme" in STATE["failed"], STATE["failed"])
    gh.offline = False
    check_as(root, gh, m)
    ok, text = m.apply_update(STATE["update"], root, get=gh, launch=Launcher(root))
    check("the button tries it again", ok and gh.downloads() == 1, text)
    gh = Github("1.2.9", NEWER)
    check_as(root, gh, m)
    check("a newer build clears the note", m.read_update_state(root) == {} and STATE["failed"] == "")
    check("and is installed by itself", m.auto_update(root, get=gh, launch=Launcher(root)) is True)

    print("5) Download cut off")
    root = make_install(tmp, "cut")
    gh = Github("1.2.8", NEW)
    gh.cut = True  # half the bytes, no error: only the checksum notices
    check_as(root, gh, m)
    check("half a ZIP: start normally", m.auto_update(root, get=gh, launch=Launcher(root)) is False)
    check("noted as checksum failure", "Prüfsumme" in m.read_update_state(root).get("text", ""))
    check("installation untouched", program(root) == OLD_PROGRAM and data_intact(root))
    root = make_install(tmp, "timeout")
    gh = Github("1.2.8", NEW)
    gh.zip_fails = True  # connection breaks
    check_as(root, gh, m)
    check("broken connection: start normally", m.auto_update(root, get=gh, launch=Launcher(root)) is False)
    check("noted as download failure", "Download" in m.read_update_state(root).get("text", ""))
    check("installation untouched", program(root) == OLD_PROGRAM and data_intact(root))
    gh = Github("1.2.8", NEW)
    gh.digest = "sha256:" + "f" * 64  # checksum file fits, GitHub's own digest does not
    root = make_install(tmp, "digest")
    check_as(root, gh, m)
    check("GitHub's digest differs: refused", m.auto_update(root, get=gh, launch=Launcher(root)) is False)

    print("6) Offline or rate limit: normal start, nothing noted")
    root = make_install(tmp, "offline")
    for label, flag in (("offline", "offline"), ("rate limit", "rate_limited")):
        gh = Github("1.2.8", NEW)
        setattr(gh, flag, True)
        STATE["update"] = None
        res = check_as(root, gh, m)
        check(f"{label}: WARNUNG, no update", not res["ok"] and res["text"].startswith("WARNUNG") and not res["update"])
        launcher = Launcher(root)
        check(f"{label}: start normally", m.auto_update(root, get=gh, launch=launcher) is False)
        check(f"{label}: one request, nothing noted", len(gh.calls) == 1 and m.read_update_state(root) == {}, gh.calls)

    print("7) Loop guard: a restarted process never updates again")
    root = make_install(tmp, "loop")
    gh = Github("1.2.8", NEW)
    check_as(root, gh, m)
    os.environ[m.RESTART_ENV] = "1"
    launcher = Launcher(root)
    check("restarted: start normally", m.auto_update(root, get=gh, launch=launcher) is False)
    check("no download, no installer", gh.downloads() == 0 and launcher.calls == [])
    del os.environ[m.RESTART_ENV]

    print("8) Setting off: banner only")
    check("default: on", m.auto_update_enabled())
    con = m.db()
    m.set_setting(con, "auto_update", "")
    con.commit()
    con.close()
    check("switched off", not m.auto_update_enabled())
    check("off: start normally", m.auto_update(root, get=gh, launch=launcher) is False)
    check("off: no download, no installer", gh.downloads() == 0 and launcher.calls == [])
    check("off: the update stays offered", STATE["update"] and STATE["update"]["version"] == "1.2.8")
    page = c.get("/hilfe").get_data(as_text=True)
    check("off: banner Neue Version with the button", "Neue Version." in page and 'action="/update"' in page)
    con = m.db()
    m.set_setting(con, "auto_update", "1")
    con.commit()
    con.close()

    print("9) A new version that cannot start never replaces the old one")
    root = make_install(tmp, "crash")
    gh = Github("1.2.8", NEW)
    check_as(root, gh, m)
    launcher = Launcher(root, ready="crash")
    check("installer exits at once: start normally", m.auto_update(root, get=gh, launch=launcher) is False)
    check("noted", "nicht starten" in m.read_update_state(root).get("text", ""), m.read_update_state(root))
    check("installation untouched", program(root) == OLD_PROGRAM and data_intact(root))
    launcher = Launcher(root, ready="hang")
    staged = m.stage_update(STATE["update"], root, get=gh)
    check(
        "installer never reports: given up and stopped",
        m.hand_over(staged, root, launch=launcher, wait=0.05, sleep=no_sleep) is False and launcher.procs[0].killed,
    )

    print("10) A failing swap is rolled back")
    for fail_at, label in ((4, "in the middle"), (1, "at the first file")):
        root = make_install(tmp, f"swap{fail_at}")
        gh = Github("1.2.8", NEW)
        check_as(root, gh, m)
        staged = m.stage_update(STATE["update"], root, get=gh)
        count = [0]

        def failing(src, dst, fail_at=fail_at, count=count):
            count[0] += 1
            if count[0] == fail_at:
                raise PermissionError("file in use")
            os.rename(src, dst)

        selfupdate._rename = failing
        launcher = Launcher(root)
        code = m.install_update(root, "1", staged=staged, alive=lambda pid: False, launch=launcher, sleep=no_sleep)
        selfupdate._rename = REAL_RENAME
        check(f"{label}: exit code 1", code == 1, code)
        check(f"{label}: program files are the old build again", program(root) == OLD_PROGRAM, program(root))
        check(f"{label}: old update.json back", json.loads(read(root, "update.json"))["source"] == OLD)
        check(f"{label}: data untouched", data_intact(root))
        check(
            f"{label}: the old EXE is started again, marked as restarted",
            launcher.calls == [([os.path.join(root, "funkSTONKS.exe")], root, True)],
            launcher.calls,
        )
        state = m.read_update_state(root)
        check(
            f"{label}: failed build noted", state.get("failed") == NEW and "austauschen" in state.get("text", ""), state
        )

    print("11) The old process does not end: nothing is swapped")
    root = make_install(tmp, "stuck")
    gh = Github("1.2.8", NEW)
    check_as(root, gh, m)
    staged = m.stage_update(STATE["update"], root, get=gh)
    launcher = Launcher(root)
    code = m.install_update(root, "1", staged=staged, alive=lambda pid: True, launch=launcher, sleep=no_sleep, wait=0)
    check("exit code 1, nothing started", code == 1 and launcher.calls == [], launcher.calls)
    check("installation untouched", program(root) == OLD_PROGRAM and data_intact(root))
    check("noted", m.read_update_state(root).get("failed") == NEW)

    print("12) Data names inside a release are ignored; files outside its folder are refused")
    root = make_install(tmp, "protected")
    extra = {
        "funkSTONKS/moneyflow.db": b"FOREIGN DB",
        "funkSTONKS/moneyflow.db-journal": b"FOREIGN",
        "funkSTONKS/backups/x.db": b"FOREIGN",
        "funkSTONKS/uploads/x.csv": b"FOREIGN",
        "funkSTONKS/funkstonks.secrets.json": b"FOREIGN",
        "funkSTONKS/update_state.json": b"FOREIGN",
    }
    gh = Github("1.2.8", NEW, data=make_zip(NEW, extra=extra))
    check_as(root, gh, m)
    staged = m.stage_update(STATE["update"], root, get=gh)
    names = m.swap_program_files(staged, root)
    check("only program files swapped", names == ["_internal", "funkSTONKS.exe", "update.json"], names)
    check("new program in place", program(root) == NEW_PROGRAM)
    check("database, journal, backups, uploads, secrets are the user's", data_intact(root))
    check(
        "nothing foreign added",
        not os.path.exists(os.path.join(root, "backups", "x.db"))
        and not os.path.exists(os.path.join(root, "uploads", "x.csv"))
        and not os.path.exists(os.path.join(root, "update_state.json")),
    )
    root = make_install(tmp, "evil")
    for bad in ("evil.txt", "funkSTONKS/../evil.txt", "other/funkSTONKS.exe"):
        gh = Github("1.2.8", NEW, data=make_zip(NEW, extra={bad: b"x"}))
        check_as(root, gh, m)
        try:
            m.stage_update(STATE["update"], root, get=gh)
            refused = False
        except m.UpdateError:
            refused = True
        check(
            f"ZIP entry {bad!r}: refused, nothing unpacked",
            refused
            and not os.path.exists(os.path.join(root, "evil.txt"))
            and not os.path.exists(os.path.join(root, "update_tmp", "funkSTONKS")),
        )
    gh = Github("1.2.8", NEW, data=make_zip(NEWER))  # a ZIP of another build under this release
    check_as(root, gh, m)
    try:
        m.stage_update(STATE["update"], root, get=gh)
        refused = False
    except m.UpdateError:
        refused = True
    check("ZIP built from other code than the release names: refused", refused)

    print("13) Two starts at once: the second one leaves the update alone")
    done = subprocess.Popen([sys.executable, "-c", "pass"])
    done.wait()
    check("pid_alive: this process yes, a finished one no", m.pid_alive(os.getpid()) and not m.pid_alive(done.pid))
    root = make_install(tmp, "busy")
    gh = Github("1.2.8", NEW)
    check_as(root, gh, m)
    write(root, "update_tmp/pid", str(os.getppid()))  # a living process is at it
    launcher = Launcher(root)
    check("busy: this start ends", m.auto_update(root, get=gh, launch=launcher) is True)
    check("busy: no download, no installer, nothing noted", gh.downloads() == 0 and launcher.calls == [])
    m.cleanup_update_dirs(root)
    check("busy: the other one's files are not cleaned away", os.path.exists(os.path.join(root, "update_tmp", "pid")))
    write(root, "update_tmp/pid", str(done.pid))  # left by a process that is gone
    check("stale lock: the update runs", m.auto_update(root, get=gh, launch=Launcher(root)) is True)

    print("14) Settings: the switch exists only in the stand-alone build")
    STATE.update(update=None, failed="")
    page = c.get("/einstellungen").get_data(as_text=True)
    check("from source: no switch", 'name="auto_update"' not in page)
    web_module.checkout_mode = lambda root=None: "frozen"
    page = c.get("/einstellungen").get_data(as_text=True)
    check("stand-alone build: switch shown and on", 'name="auto_update" value="1" class="autosubmit" checked' in page)
    STATE["failed"] = "Die Prüfsumme stimmt nicht."
    page = c.get("/hilfe").get_data(as_text=True)
    check(
        "failure without a known update: banner without button",
        "Update fehlgeschlagen" in page and 'action="/update"' not in page,
    )
