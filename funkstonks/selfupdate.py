"""The stand-alone build installs a newer release by itself.

Owner 2026-12-01: starting an outdated EXE ends with the new version
running, without a click. Replaces "banner, install on request" of
2026-11-02 for the frozen build; the setting auto_update switches back to
the banner, whose button then runs the same steps.

Three steps, each of which leaves the installation alone when it fails:

  stage      sync.check_frozen() found a release built from other code.
             Download its ZIP and its checksum file, compare the SHA-256,
             unpack into update_tmp/ next to the EXE.
  hand over  Start the unpacked NEW version as installer (INSTALL_ARG) and
             wait until it reports ready - a build that cannot even start
             never replaces a working one. Then this process exits.
  install    The installer waits until the old process is really gone,
             copies the new program files next to the old ones
             (update_new/) and swaps them in by renaming, one by one. The
             old ones wait in update_old/ and come back when a rename
             fails. Then it starts the installed EXE.

Never moved, overwritten or deleted: sync.KEEP_FILES and sync.KEEP_DIRS -
the database with its journal, backups/, uploads/, the secrets file.

A failure is written to UPDATE_STATE next to the EXE (not into the database,
which no update opens): the pages show it, and the same build is not tried
again automatically. RESTART_ENV in the started process keeps it from
updating twice in a row. Windows only - there is no other stand-alone build
with an update source.

What remains: if the machine dies during the renames (milliseconds), the
folder can hold a mix of old and new program files. The data are not
affected; unpacking the release ZIP over the folder repairs it.
"""

import hashlib
import io
import json
import os
import shutil
import subprocess
import time
import zipfile

from .config import APP_DIR, BUILD_INFO
from .db import get_setting
from .share import _read_settings
from .sync import (
    KEEP_DIRS,
    KEEP_FILES,
    RESTART_ENV,
    STATE,
    TIMEOUT,
    _rmtree,
    clear_update_state,
    http_get,
    read_update_state,
    write_update_state,
)

INSTALL_ARG = "--install-update"  # funkSTONKS.exe --install-update <folder to update> <pid of the old process>
EXE_NAME = "funkSTONKS.exe"
BUNDLE_DIR = "funkSTONKS"  # top folder inside the release ZIP
TMP_DIR, NEW_DIR, OLD_DIR = "update_tmp", "update_new", "update_old"
LOCK = "pid"  # in TMP_DIR: the process that is working on the update right now
READY = "ready"  # in TMP_DIR: written by the installer once it runs
DOWNLOAD_LIMIT = 120  # seconds for the ZIP
HANDSHAKE_WAIT = 30  # seconds the old version waits for the installer to report ready
EXIT_WAIT = 60  # seconds the installer waits for the old process to end
RENAME_TRIES = 10  # a virus scanner may hold a fresh file for a moment


class UpdateError(Exception):
    """Reason in German - it ends up in the banner."""


class UpdateBusy(Exception):
    """Another process of the app is installing an update right now."""


def auto_update_enabled():
    """Setting auto_update ("1" by default); without a database: on."""
    v = _read_settings(lambda con: get_setting(con, "auto_update"))
    return v is None or v == "1"


def pid_alive(pid):
    """Does this process still exist? (The installer polls this instead of
    waiting a fixed time - the old helper script simply slept 3 seconds.)"""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32
        kernel32.OpenProcess.restype = ctypes.c_void_p
        handle = kernel32.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
        if not handle:
            return False
        try:
            return kernel32.WaitForSingleObject(ctypes.c_void_p(handle), 0) == 0x102  # WAIT_TIMEOUT: still running
        finally:
            kernel32.CloseHandle(ctypes.c_void_p(handle))
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    return True


def _bundle_source(folder):
    """`source` hash of the build in folder ('' when it carries none)."""
    try:
        with open(os.path.join(folder, "_internal", BUILD_INFO), encoding="utf-8") as f:
            return str(json.load(f).get("source") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def _busy_pid(root):
    """pid of a LIVING process that works on an update in root, else None."""
    try:
        with open(os.path.join(root, TMP_DIR, LOCK), encoding="utf-8") as f:
            pid = int(f.read().strip())
    except (OSError, ValueError):
        return None
    return pid if pid != os.getpid() and pid_alive(pid) else None


def _write_lock(root):
    with open(os.path.join(root, TMP_DIR, LOCK), "w", encoding="utf-8") as f:
        f.write(str(os.getpid()))


def stage_update(update, root=None, get=None):
    """Download, verify and unpack the release into update_tmp/. Returns the
    folder with the new version; raises UpdateError before anything of the
    installation is touched."""
    root = root or APP_DIR
    get = get or http_get
    if _busy_pid(root):
        raise UpdateBusy()
    tmp = os.path.join(root, TMP_DIR)
    try:
        if os.path.isdir(tmp):
            _rmtree(tmp)
        os.makedirs(tmp)
        _write_lock(root)
    except OSError as e:
        raise UpdateError("Im Programmordner kann nicht geschrieben werden – nichts verändert.") from e
    try:
        data = get(update["asset"], DOWNLOAD_LIMIT)
        listed = get(update["sha256"], TIMEOUT).decode("utf-8", "replace").split()
    except Exception as e:
        raise UpdateError("Der Download ist fehlgeschlagen – nichts verändert.") from e
    digest = hashlib.sha256(data).hexdigest()
    expected = listed[0].lower() if listed else ""
    api = str(update.get("digest") or "").lower().removeprefix("sha256:")
    if digest != expected or (api and digest != api):
        raise UpdateError("Die Prüfsumme der heruntergeladenen Datei stimmt nicht – nichts verändert.")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for name in z.namelist():
                parts = name.split("/")
                if parts[0] != BUNDLE_DIR or ".." in parts or "\\" in name or ":" in name:
                    raise UpdateError("Die heruntergeladene Datei hat einen unerwarteten Inhalt – nichts verändert.")
            z.extractall(tmp)
    except (zipfile.BadZipFile, OSError) as e:
        raise UpdateError("Die heruntergeladene Datei ließ sich nicht entpacken – nichts verändert.") from e
    staged = os.path.join(tmp, BUNDLE_DIR)
    if not os.path.isfile(os.path.join(staged, EXE_NAME)):
        raise UpdateError("In der heruntergeladenen Datei fehlt das Programm – nichts verändert.")
    if update.get("source") and _bundle_source(staged) != update["source"]:
        raise UpdateError("Die heruntergeladene Datei passt nicht zum Release – nichts verändert.")
    return staged


def _launch(cmd, cwd, restarted=False):
    """Start an EXE of the app detached from this process. A PyInstaller
    build hands its own bundle location down to child processes through the
    environment; PYINSTALLER_RESET_ENVIRONMENT tells the started EXE to
    ignore that and run from its OWN folder - without it the new version
    would run the old code."""
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    if restarted:
        env[RESTART_ENV] = "1"
    kwargs = {"cwd": cwd, "env": env, "close_fds": True}
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cmd, **kwargs)


def hand_over(staged, root=None, launch=None, wait=HANDSHAKE_WAIT, sleep=time.sleep):
    """Start the staged version as installer and wait for its READY file.
    True: it runs and waits for this process to exit - the caller must do so
    now. False: it never came up (and is stopped); nothing was changed."""
    root = root or APP_DIR
    ready = os.path.join(os.path.dirname(staged), READY)
    try:
        proc = (launch or _launch)([os.path.join(staged, EXE_NAME), INSTALL_ARG, root, str(os.getpid())], staged)
    except OSError:
        return False
    deadline = time.monotonic() + wait
    while time.monotonic() < deadline and not os.path.exists(ready) and proc.poll() is None:
        sleep(0.2)
    if os.path.exists(ready):
        return True
    if proc.poll() is None:
        proc.kill()
    return False


def apply_update(update, root=None, get=None, launch=None):
    """Stage the update and hand over to its installer. Returns (ok, text);
    ok: the installer has taken over and waits for this process to exit.
    Otherwise nothing was changed, the reason is remembered (UPDATE_STATE)
    and shown. UpdateBusy passes through."""
    root = root or APP_DIR
    try:
        staged = stage_update(update, root, get)
    except UpdateError as e:
        text = str(e)
    else:
        if hand_over(staged, root, launch):
            return True, "Die neue Version wird installiert."
        text = "Die neue Version ließ sich nicht starten – nichts verändert."
    write_update_state(root, update.get("source") or "", text)
    return False, text


def auto_update(root=None, get=None, launch=None):
    """main() calls this after startup_sync(), before the database is opened
    and the browser starts. True: exit now - the installer of a newer
    release has taken over (or another process of the app is busy with
    one). False: start normally."""
    root = root or APP_DIR
    update = STATE.get("update")
    if not update or update.get("kind") != "frozen" or not update.get("auto"):
        return False
    if os.environ.get(RESTART_ENV) or not auto_update_enabled():
        return False
    if read_update_state(root).get("failed") == update.get("source"):
        return False  # this build failed before: banner and button only
    try:
        ok, text = apply_update(update, root, get, launch)
    except UpdateBusy:
        print("Ein Update wird gerade installiert – dieser Start endet.")
        return True
    print("Update:", text)
    return ok


def _rename(src, dst):
    for attempt in range(RENAME_TRIES):
        try:
            os.rename(src, dst)
            return
        except OSError:
            if attempt == RENAME_TRIES - 1:
                raise
            time.sleep(0.3)


def _remove(path):
    if os.path.isdir(path):
        _rmtree(path)
    elif os.path.exists(path):
        os.remove(path)


def swap_program_files(staged, root):
    """Replace the program files in root by those in staged; returns their
    names. Only names the new version brings are touched, never KEEP_FILES
    or KEEP_DIRS. The new files are copied completely to update_new/ first;
    the swap itself is two renames per name. If one fails, everything done
    so far is undone and the error is raised - root then is as before."""
    protected = {n.lower() for n in (*KEEP_FILES, *KEEP_DIRS)}
    names = sorted(n for n in os.listdir(staged) if n.lower() not in protected)
    new, old = os.path.join(root, NEW_DIR), os.path.join(root, OLD_DIR)
    for folder in (new, old):
        _remove(folder)
        os.makedirs(folder)
    for name in names:
        src = os.path.join(staged, name)
        (shutil.copytree if os.path.isdir(src) else shutil.copy2)(src, os.path.join(new, name))
    done = []
    try:
        for name in names:
            had_old = os.path.lexists(os.path.join(root, name))
            done.append((name, had_old))
            if had_old:
                _rename(os.path.join(root, name), os.path.join(old, name))
            _rename(os.path.join(new, name), os.path.join(root, name))
    except OSError:
        for name, had_old in reversed(done):
            backup = os.path.join(old, name)
            if had_old and not os.path.lexists(backup):
                continue  # the old file never left its place
            _remove(os.path.join(root, name))
            if had_old:
                _rename(backup, os.path.join(root, name))
        raise
    return names


def install_update(root, old_pid, staged=None, alive=None, launch=None, sleep=time.sleep, wait=EXIT_WAIT):
    """Installer mode: main() calls this when the EXE was started with
    INSTALL_ARG, i.e. from update_tmp/ by the old version. Reports ready,
    waits until the old process is gone, swaps the program files and starts
    the installed EXE (the old one again when the swap failed). Returns the
    exit code."""
    staged = staged or APP_DIR
    alive = alive or pid_alive
    launch = launch or _launch
    exe = [os.path.join(root, EXE_NAME)]
    source = _bundle_source(staged)
    _write_lock(root)
    with open(os.path.join(root, TMP_DIR, READY), "w", encoding="utf-8"):
        pass
    deadline = time.monotonic() + wait
    while alive(old_pid):
        if time.monotonic() > deadline:
            # the old version still runs and holds its files: leave everything as it is
            write_update_state(root, source, "Die laufende Version hat sich nicht beendet – nichts verändert.")
            return 1
        sleep(0.2)
    try:
        swap_program_files(staged, root)
    except OSError:
        write_update_state(
            root, source, "Die Programmdateien ließen sich nicht austauschen – die bisherige Version läuft weiter."
        )
        launch(exe, root, restarted=True)
        return 1
    clear_update_state(root)
    launch(exe, root, restarted=True)
    return 0


def cleanup_update_dirs(root=None):
    """Remove what an update left behind (the installer cannot delete the
    folder it runs from). Skipped while a process is working on an update."""
    root = root or APP_DIR
    if _busy_pid(root):
        return
    for name in (TMP_DIR, NEW_DIR, OLD_DIR):
        shutil.rmtree(os.path.join(root, name), ignore_errors=True)
