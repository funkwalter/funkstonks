"""Build and release of the stand-alone version.

Owner 2026-12-01: every publication to the public repo becomes a GitHub
release with the Windows build, without anyone running build.bat. The
workflow .github/workflows/build.yml is only a list of steps; what they do
lives here, so that build.bat, build_mac.sh and CI build with the same
PyInstaller options and everything can be tested offline (`runner` replaces
PyInstaller and gh in tests/test_release.py).

    python -m funkstonks.release build          # dist/funkSTONKS, what build.bat always did
    python -m funkstonks.release build <run>    # CI: the same with a build identity, packed into dist/release
    python -m funkstonks.release publish <run>  # CI: dist/release -> GitHub release (gh)

<run> is the run number of the workflow; it becomes the third part of the
version (build_version).
"""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

from . import config
from .config import APP_DIR, APP_VERSION, BUILD_INFO
from .share import UPDATE_INFO, _git_error
from .sync import _version_tuple

APP_NAME = "funkSTONKS"
RELEASE_DIR = os.path.join("dist", "release")
# EXE users on 1.1.0 take the FIRST asset ending in .zip and expect the folder
# funkSTONKS/ inside: exactly one .zip per release, the checksum file must not end in .zip.
RELEASE_ZIP = "funkSTONKS-v{version}-windows.zip"
# Under every release, after what is new. German and short like the README
# (owner 2026-12-03: "so wenig verbos wie möglich ... menschlich klingen").
RELEASE_NOTES = (
    "ZIP entpacken, `funkSTONKS.exe` starten. Kein Python nötig.\n\n"
    "Windows warnt beim ersten Start (SmartScreen), weil die Datei nicht signiert ist: "
    "„Weitere Informationen“, dann „Trotzdem ausführen“."
)
# The public patch notes: newest date first, "## <date>" and "- <one short
# sentence>". One file, three places: the repo, the text of every release
# (newest section) and the app's help page (bundled into the EXE).
PATCH_NOTES = "PATCHNOTES.md"
KEEP_RELEASES = 3
# Only releases tagged like a build are ever removed - a draft written by hand stays.
BUILD_TAG_RE = re.compile(r"v\d+\.\d+\.\d+")


def build_version(run_number, app_version=APP_VERSION):
    """'1.2' and run 7 -> '1.2.7': unique per build and increasing, also for
    the release check of 1.1.0 (first three numbers of the tag)."""
    major, minor = ([*re.findall(r"\d+", app_version), "0", "0"])[:2]
    return f"{major}.{minor}.{int(run_number)}"


def pyinstaller_args(platform=None, build_info=None):
    """The one place with the PyInstaller options (until 2026-12-01 they were
    copied in build.bat and build_mac.sh). build_info: path of a BUILD_INFO
    file to bundle."""
    platform = platform or sys.platform
    sep = ";" if platform == "win32" else ":"
    args = ["--noconfirm", "--clean", "--onedir", "--noconsole", "--name", APP_NAME]
    for folder in ("templates", "static"):
        args += ["--add-data", f"{folder}{sep}{folder}"]
    args += ["--add-data", f"{PATCH_NOTES}{sep}."]  # shown on the help page
    if build_info:
        args += ["--add-data", f"{build_info}{sep}."]
    if platform == "win32":
        args += ["--icon", os.path.join("static", "funkstonks.ico")]
    return [*args, "app.py"]


def patch_notes(root=None, limit=None):
    """The sections of PATCH_NOTES, newest first: [{"title", "items"}].
    root: where the file lies (default: next to templates/ - the project
    folder, or the bundle of the EXE). [] when it is missing."""
    try:
        with open(os.path.join(root or config.RES_DIR, PATCH_NOTES), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        line = line.strip()
        if line.startswith("## "):
            out.append({"title": line[3:].strip(), "items": []})
        elif line.startswith("- ") and out:
            out[-1]["items"].append(line[2:].strip())
    return out[:limit] if limit else out


def release_notes(root=None):
    """Text of a release: what is new (newest section of the patch notes),
    then how to start it."""
    newest = patch_notes(root, 1)
    new = "\n".join("- " + item for item in newest[0]["items"]) + "\n\n" if newest and newest[0]["items"] else ""
    return new + RELEASE_NOTES


def _read_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _stream(cmd, cwd=None):
    """PyInstaller writes its progress straight to the console (a build takes minutes)."""
    return subprocess.run(cmd, cwd=cwd)


def _run(cmd, cwd=None):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def pack_release(dist, out_dir, version):
    """ZIP of the build with the top folder funkSTONKS/ plus `<zip>.sha256`
    (sha256sum format). Returns both paths."""
    os.makedirs(out_dir, exist_ok=True)
    zip_path = os.path.join(out_dir, RELEASE_ZIP.format(version=version))
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as z:
        for dirpath, dirnames, files in os.walk(dist):
            dirnames.sort()
            for fn in sorted(files):
                full = os.path.join(dirpath, fn)
                z.write(full, APP_NAME + "/" + os.path.relpath(full, dist).replace(os.sep, "/"))
    digest = hashlib.sha256()
    with open(zip_path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    sha_path = zip_path + ".sha256"
    with open(sha_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"{digest.hexdigest()}  {os.path.basename(zip_path)}\n")
    return [zip_path, sha_path]


def build_app(root=None, version=None, runner=None):
    """Run PyInstaller in root -> dist/funkSTONKS.

    Without a version this is the local build (build.bat, build_mac.sh): no
    identity, no update source. With one (CI, in a checkout of the public
    repo) the published UPDATE_INFO gives the build its identity: its `source`
    hash and the version go into the bundle as BUILD_INFO, UPDATE_INFO itself
    is copied next to the EXE, and dist/release receives what the release
    carries (ZIP, checksum, UPDATE_INFO). runner(cmd, cwd) replaces
    PyInstaller in tests. Returns (ok, text); text starts with "FEHLER " on
    failure."""
    root = root or APP_DIR
    run = runner or _stream
    info = None
    if version:
        info = _read_json(os.path.join(root, UPDATE_INFO))
        if not info.get("repo") or not info.get("source"):
            return False, (
                "FEHLER update.json fehlt oder nennt weder Repo noch Stand"
                " - ein Build mit Version geht nur aus dem veroeffentlichten Stand."
            )
    for old in (APP_NAME, APP_NAME + ".app", "release"):
        shutil.rmtree(os.path.join(root, "dist", old), ignore_errors=True)
    tmp = tempfile.mkdtemp(prefix="funkstonks-build-")
    try:
        build_info = None
        if info:
            build_info = os.path.join(tmp, BUILD_INFO)
            with open(build_info, "w", encoding="utf-8") as f:
                json.dump({"version": version, "source": info["source"]}, f)
        r = run([sys.executable, "-m", "PyInstaller", *pyinstaller_args(build_info=build_info)], cwd=root)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    dist = os.path.join(root, "dist", APP_NAME)
    if r is None or r.returncode != 0 or not os.path.isdir(dist):
        return False, "FEHLER Build fehlgeschlagen (PyInstaller, Ausgabe siehe oben)."
    if not info:
        return True, "Build fertig: " + dist
    shutil.copy2(os.path.join(root, UPDATE_INFO), os.path.join(dist, UPDATE_INFO))
    out = os.path.join(root, RELEASE_DIR)
    zip_path, _sha = pack_release(dist, out, version)
    shutil.copy2(os.path.join(root, UPDATE_INFO), os.path.join(out, UPDATE_INFO))
    return True, f"Build {version} (Stand {info['source']}) fertig: {zip_path}"


def releases_to_delete(releases, current, keep=KEEP_RELEASES):
    """Which entries of `gh release list --json tagName,isDraft,publishedAt`
    go once `current` is published: published builds beyond the newest `keep`
    and drafts a failed or cancelled run left behind."""
    builds = [r for r in releases if BUILD_TAG_RE.fullmatch(str(r.get("tagName", ""))) and r["tagName"] != current]
    published = sorted((r for r in builds if not r.get("isDraft")), key=lambda r: r.get("publishedAt") or "")
    old = published[: max(0, len(published) - (keep - 1))]  # `current` takes one of the kept places
    return [r for r in builds if r.get("isDraft")] + old


def publish_release(version, root=None, runner=None, env=None):
    """dist/release -> GitHub release v<version> of the repo UPDATE_INFO names.

    Draft first, then the assets, then published and marked as latest - no
    client ever sees a release without its ZIP. Afterwards old builds beyond
    KEEP_RELEASES are deleted together with their tags (a tag would keep its
    commit alive in a repo that is meant to have no history). Refuses a tag
    that exists or is not newer than every published build (the run number
    restarts when the workflow file is renamed - bump APP_VERSION then).
    runner(cmd, cwd) replaces gh in tests. Returns (ok, text)."""
    root = root or APP_DIR
    run = runner or _run
    env = os.environ if env is None else env
    out = os.path.join(root, RELEASE_DIR)
    files = sorted(os.path.join(out, f) for f in os.listdir(out)) if os.path.isdir(out) else []
    if sum(f.endswith(".zip") for f in files) != 1:
        return False, "FEHLER dist/release braucht genau eine ZIP-Datei - erst bauen."
    repo = str(_read_json(os.path.join(out, UPDATE_INFO)).get("repo", "")).strip()
    here = str(env.get("GITHUB_REPOSITORY", "")).strip()
    target = str(env.get("GITHUB_SHA", "")).strip()
    if not repo or not target or here.lower() != repo.lower():
        return False, (
            "FEHLER Release nur im Workflow des Repos, das update.json nennt"
            f" (update.json: {repo or '-'}, hier: {here or '-'}, Commit: {target or '-'})."
        )
    tag = "v" + version

    def gh(*args):
        r = run(["gh", "release", *args, "--repo", repo])
        return r, r is not None and r.returncode == 0

    r, ok = gh("list", "--limit", "100", "--json", "tagName,isDraft,publishedAt")
    try:
        releases = json.loads(r.stdout) if ok else None
    except ValueError:
        releases = None
    if not isinstance(releases, list):
        return False, "FEHLER gh release list fehlgeschlagen: " + _git_error(r)
    for rel in releases:
        name = str(rel.get("tagName", ""))
        if not rel.get("isDraft") and BUILD_TAG_RE.fullmatch(name) and _version_tuple(name) >= _version_tuple(tag):
            return False, f"FEHLER Release {name} gibt es schon, {tag} ist nicht neuer - APP_VERSION erhoehen."
    steps = [
        ("create", tag, "--draft", "--target", target, "--title", f"{APP_NAME} {tag}", "--notes", release_notes(root)),
        ("upload", tag, *files),
        ("edit", tag, "--draft=false", "--latest"),
    ]
    if any(rel.get("isDraft") and rel.get("tagName") == tag for rel in releases):
        steps.insert(0, ("delete", tag, "--yes"))  # left behind by an earlier attempt of this run
    for args in steps:
        r, ok = gh(*args)
        if not ok:
            return False, f"FEHLER gh release {args[0]} fehlgeschlagen: {_git_error(r)}"
    removed = 0
    for rel in releases_to_delete(releases, tag):
        # a draft has no tag yet; the release is out, so a failing clean-up is not an error
        args = ("--yes",) if rel.get("isDraft") else ("--yes", "--cleanup-tag")
        removed += gh("delete", rel["tagName"], *args)[1]
    return True, (
        f"Release {tag} veroeffentlicht ({len(files)} Dateien), {removed} alte entfernt"
        f" -> https://github.com/{repo}/releases/tag/{tag}"
    )


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    cmd, run_number = (argv[0] if argv else ""), (argv[1] if len(argv) > 1 else "")
    if cmd == "build" and (not run_number or run_number.isdigit()):
        ok, text = build_app(version=build_version(run_number) if run_number else None)
    elif cmd == "publish" and run_number.isdigit():
        ok, text = publish_release(build_version(run_number))
    else:
        ok, text = False, "Aufruf: python -m funkstonks.release build [<run>] | publish <run>"
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
