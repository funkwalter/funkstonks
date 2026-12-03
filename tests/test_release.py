"""Release: funkstonks/release.py builds the stand-alone version and turns it
into a GitHub release - here with PyInstaller and gh replaced by stub
runners, in a temp folder. Checked are the version scheme, the shared
PyInstaller options, the build identity, the archive layout with its
checksum, the order draft -> assets -> published, the pruning and the
structure of the workflow file; nothing is built or uploaded."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from _harness import check, finish  # noqa: E402

import app as m
from funkstonks.sync import _version_tuple


def write(root, rel, text):
    path = os.path.join(root, rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


def read(root, rel, binary=False):
    with open(os.path.join(root, rel), "rb" if binary else "r", encoding=None if binary else "utf-8") as f:
        return f.read()


class Builder:
    """Fake PyInstaller: records the command, leaves a dist folder behind and
    bundles the build identity like the real one would."""

    def __init__(self, root, ok=True):
        self.root, self.ok = root, ok
        self.calls = []
        self.build_info = self.build_info_path = None

    def __call__(self, cmd, cwd=None):
        self.calls.append(cmd)
        if not self.ok:
            return subprocess.CompletedProcess(cmd, 1)
        write(self.root, "dist/funkSTONKS/funkSTONKS.exe", "exe")
        write(self.root, "dist/funkSTONKS/_internal/static/js/app.js", "js")
        for arg in cmd:
            if arg.endswith(m.BUILD_INFO + (";." if sys.platform == "win32" else ":.")):
                # the file only exists during the call
                self.build_info_path = arg[:-2]
                self.build_info = json.loads(read("", self.build_info_path))
                write(self.root, "dist/funkSTONKS/_internal/" + m.BUILD_INFO, json.dumps(self.build_info))
        return subprocess.CompletedProcess(cmd, 0)


class Gh:
    """Fake gh: records every command, answers `release list` with the
    configured releases and fails at the configured step."""

    def __init__(self, listing=(), fail=None):
        self.listing, self.fail = list(listing), fail
        self.calls = []

    def __call__(self, cmd, cwd=None):
        self.calls.append(cmd)
        rc = 1 if cmd[2] == self.fail else 0
        out = json.dumps(self.listing) if cmd[2] == "list" else ""
        return subprocess.CompletedProcess(cmd, rc, out, "stub error" if rc else "")

    def steps(self):
        return [c[2] for c in self.calls]


def rel(tag, published="", draft=False):
    return {"tagName": tag, "isDraft": draft, "publishedAt": published}


def test_release():
    tmp = tempfile.mkdtemp()

    print("1) Version: APP_VERSION plus the run number")
    check("APP_VERSION is major.minor", re.fullmatch(r"\d+\.\d+", m.APP_VERSION) is not None, m.APP_VERSION)
    check("run number becomes the third part", m.build_version(7) == m.APP_VERSION + ".7", m.build_version(7))
    check("series taken from the first two numbers", m.build_version("3", "2.5.9") == "2.5.3")
    check(
        "first build is newer than 1.1.0 for the old release check",
        _version_tuple("v" + m.build_version(1)) > _version_tuple("1.1.0"),
    )
    check(
        "run 10 is newer than run 9 (numbers, not text)",
        _version_tuple("v" + m.build_version(10)) > _version_tuple("v" + m.build_version(9)),
    )

    print("2) One set of PyInstaller options for build.bat, build_mac.sh and CI")
    win, mac = m.pyinstaller_args("win32"), m.pyinstaller_args("darwin")
    check(
        "Windows: folder build without console, named funkSTONKS, with icon",
        win[:6] == ["--noconfirm", "--clean", "--onedir", "--noconsole", "--name", "funkSTONKS"]
        and "--icon" in win
        and win[-1] == "app.py",
        win,
    )
    check("Windows bundles templates and static", "templates;templates" in win and "static;static" in win, win)
    check("Mac: ':' as separator, no icon", "templates:templates" in mac and "--icon" not in mac, mac)
    info_arg = m.pyinstaller_args("win32", build_info=r"C:\t\build.json")
    check("build identity lands in the bundle root", r"C:\t\build.json;." in info_arg, info_arg)
    for script in ("build.bat", "build_mac.sh"):
        text = read(ROOT, script)
        check(
            f"{script} builds through release.py with the pinned requirements",
            "funkstonks.release build" in text and "requirements-build.txt" in text and "--onedir" not in text,
        )
    check(
        "PyInstaller version pinned",
        re.search(r"^pyinstaller==\d+\.\d+\.\d+$", read(ROOT, "requirements-build.txt"), re.M) is not None,
    )

    print("3) Build: local without identity, CI with identity and release files")
    root = os.path.join(tmp, "repo")
    write(root, "app.py", "print('x')\n")
    stub = Builder(root)
    ok, text = m.build_app(root=root, runner=stub)
    check("local build ok", ok and len(stub.calls) == 1, text)
    check(
        "PyInstaller called with the shared options",
        stub.calls[0] == [sys.executable, "-m", "PyInstaller", *m.pyinstaller_args()],
        stub.calls[0],
    )
    check(
        "local build: no identity, no update source, no release files",
        stub.build_info is None
        and not os.path.exists(os.path.join(root, "dist", "funkSTONKS", m.UPDATE_INFO))
        and not os.path.exists(os.path.join(root, m.RELEASE_DIR)),
    )
    stub = Builder(root)
    ok, text = m.build_app(root=root, version="1.2.7", runner=stub)
    check("version without update.json -> FEHLER, nothing built", not ok and "update.json" in text and not stub.calls)
    published = json.dumps({"repo": "owner/repo", "source": "abc123def456", "version": "1.2"})
    write(root, m.UPDATE_INFO, published)
    ok, text = m.build_app(root=root, version="1.2.7", runner=stub)
    check("CI build ok", ok and "1.2.7" in text, text)
    check(
        "bundle carries version and source hash",
        stub.build_info == {"version": "1.2.7", "source": "abc123def456"},
        stub.build_info,
    )
    check("temporary identity file removed", not os.path.exists(stub.build_info_path), stub.build_info_path)
    check("published update.json copied next to the EXE", read(root, "dist/funkSTONKS/" + m.UPDATE_INFO) == published)
    out = os.path.join(root, m.RELEASE_DIR)
    zip_name = m.RELEASE_ZIP.format(version="1.2.7")
    files = sorted(os.listdir(out))
    check("release files: ZIP, checksum, update.json", files == sorted([zip_name, zip_name + ".sha256", m.UPDATE_INFO]))
    check("exactly one file ends in .zip (1.1.0 takes the first)", sum(f.endswith(".zip") for f in files) == 1, files)
    with zipfile.ZipFile(os.path.join(out, zip_name)) as z:
        entries = sorted(z.namelist())
    check(
        "ZIP holds the folder funkSTONKS with exe, update.json and the identity",
        entries
        == [
            "funkSTONKS/_internal/build.json",
            "funkSTONKS/_internal/static/js/app.js",
            "funkSTONKS/funkSTONKS.exe",
            "funkSTONKS/update.json",
        ],
        entries,
    )
    digest = hashlib.sha256(read(out, zip_name, binary=True)).hexdigest()
    check("checksum file matches the ZIP", read(out, zip_name + ".sha256") == f"{digest}  {zip_name}\n")
    check("attached update.json is the published one", read(out, m.UPDATE_INFO) == published)
    ok, text = m.build_app(root=root, version="1.2.8", runner=Builder(root))
    check(
        "next build replaces the release files",
        ok and len(os.listdir(out)) == 3 and m.RELEASE_ZIP.format(version="1.2.8") in os.listdir(out),
        os.listdir(out),
    )
    ok, text = m.build_app(root=root, version="1.2.9", runner=Builder(root, ok=False))
    check("failed build -> FEHLER, no release files", not ok and text.startswith("FEHLER") and not os.path.exists(out))

    print("4) Publish: draft, assets, published as latest, old builds pruned")
    m.build_app(root=root, version="1.2.8", runner=Builder(root))
    sha = "f" * 40
    env = {"GITHUB_REPOSITORY": "Owner/Repo", "GITHUB_SHA": sha}
    gh = Gh()
    ok, text = m.publish_release("1.2.8", root=root, runner=gh, env={**env, "GITHUB_REPOSITORY": "other/fork"})
    check("another repo than update.json names -> FEHLER, gh untouched", not ok and not gh.calls, text)
    ok, text = m.publish_release("1.2.8", root=root, runner=gh, env={"GITHUB_REPOSITORY": "owner/repo"})
    check("outside a workflow (no commit) -> FEHLER, gh untouched", not ok and not gh.calls, text)
    ok, text = m.publish_release("1.2.8", root=tmp, runner=gh, env=env)
    check("nothing built -> FEHLER, gh untouched", not ok and "ZIP" in text and not gh.calls, text)
    listing = [
        rel("v1.0.0", "2026-10-16T10:00:00Z"),
        rel("v1.1.0", "2026-11-02T10:00:00Z"),
        rel("v1.2.5", "2026-12-01T10:00:00Z"),
        rel("v1.2.6", "2026-12-02T10:00:00Z"),
        rel("v1.2.4", draft=True),  # left by a cancelled run
        rel("v1.2.8", draft=True),  # left by an earlier attempt of this run
        rel("notes", draft=True),  # written by hand
    ]
    write(
        root,
        m.PATCH_NOTES,
        "# Was ist neu\n\n## 3. Dezember 2026\n\n- Erstes.\n- Zweites.\n\n## 1. Dezember 2026\n\n- Altes.\n",
    )
    gh = Gh(listing)
    ok, text = m.publish_release("1.2.8", root=root, runner=gh, env=env)
    check("published", ok and "v1.2.8" in text and "owner/repo/releases/tag/v1.2.8" in text, text)
    check(
        "order: list, stale draft away, draft, assets, publish, prune",
        gh.steps() == ["list", "delete", "create", "upload", "edit", "delete", "delete", "delete"],
        gh.steps(),
    )
    check(
        "every call names the repo",
        all(c[:2] == ["gh", "release"] and c[-2:] == ["--repo", "owner/repo"] for c in gh.calls),
    )
    create, upload, edit = gh.calls[2], gh.calls[3], gh.calls[4]
    check(
        "created as a draft on the built commit",
        create[3] == "v1.2.8" and "--draft" in create and create[create.index("--target") + 1] == sha,
        create,
    )
    notes = create[create.index("--notes") + 1]
    check(
        "release text starts with what is new (newest section only)",
        notes.startswith("- Erstes.\n- Zweites.\n\n") and "Altes" not in notes,
        notes,
    )
    check("then how to start it, with the SmartScreen hint", "funkSTONKS.exe" in notes and "SmartScreen" in notes)
    check(
        "three assets uploaded before publishing",
        sorted(os.path.basename(f) for f in upload[4:-2])
        == sorted(["funkSTONKS-v1.2.8-windows.zip", "funkSTONKS-v1.2.8-windows.zip.sha256", m.UPDATE_INFO]),
        upload,
    )
    check("published and marked as latest", edit[3:6] == ["v1.2.8", "--draft=false", "--latest"], edit)
    deleted = {c[3]: c[4:-2] for c in gh.calls[5:]}
    check(
        "the last three builds stay: 1.0.0 and 1.1.0 go with their tags, the stale draft without",
        deleted == {"v1.2.4": ["--yes"], "v1.0.0": ["--yes", "--cleanup-tag"], "v1.1.0": ["--yes", "--cleanup-tag"]},
        deleted,
    )
    check("3 removed reported", "3 alte entfernt" in text, text)
    gh = Gh([rel("v1.2.8", "2026-12-03T10:00:00Z")])
    ok, text = m.publish_release("1.2.8", root=root, runner=gh, env=env)
    check("tag already published -> FEHLER, nothing created", not ok and gh.steps() == ["list"], text)
    gh = Gh([rel("v1.3.1", "2026-12-03T10:00:00Z")])
    ok, text = m.publish_release("1.2.8", root=root, runner=gh, env=env)
    check("not newer than a published build -> FEHLER names APP_VERSION", not ok and "APP_VERSION" in text, text)
    gh = Gh(fail="upload")
    ok, text = m.publish_release("1.2.8", root=root, runner=gh, env=env)
    check(
        "failed upload -> FEHLER, the draft is never published",
        not ok and "upload" in text and gh.steps() == ["list", "create", "upload"],
        gh.steps(),
    )
    gh = Gh(fail="list")
    ok, text = m.publish_release("1.2.8", root=root, runner=gh, env=env)
    check("gh not usable -> FEHLER, nothing created", not ok and gh.steps() == ["list"], text)
    many = [rel(f"v1.2.{i}", f"2026-12-{i:02d}T10:00:00Z") for i in range(1, 7)]
    old = [r["tagName"] for r in m.releases_to_delete(many, "v1.2.7")]
    check("six older builds: four go, the newest two stay", old == ["v1.2.1", "v1.2.2", "v1.2.3", "v1.2.4"], old)
    check("fewer than three builds: nothing goes", m.releases_to_delete(many[:2], "v1.2.7") == [])
    check("KEEP_RELEASES is 3", m.KEEP_RELEASES == 3)

    print("5) Workflow: public repo only, thin steps")
    wf = read(ROOT, ".github/workflows/build.yml")
    check(
        "workflow and build requirements are published",
        ".github" in m.SHARE_INCLUDE and "requirements-build.txt" in m.SHARE_INCLUDE,
    )
    check("runs on pushes to the public branch only", f"branches: [{m.PUBLIC_BRANCH}]" in wf and "tags:" not in wf)
    guard = "if: ${{ toJSON(github.event.repository.private) == 'false' }}"
    check("every job is skipped in a private repo", wf.count(guard) == wf.count("runs-on:") == 2, wf.count(guard))
    check("the release waits for the test suite", "needs: test" in wf and "tests/run_all.py" in wf)
    check("only the release job may write", wf.count("contents: write") == 1 and "contents: read" in wf)
    check(
        "steps call release.py with the run number",
        "funkstonks.release build ${{ github.run_number }}" in wf
        and "funkstonks.release publish ${{ github.run_number }}" in wf,
    )
    check("no account or repo name in the workflow", "github.com/" not in wf and "repos/" not in wf)
    check("release.bat is gone (one way to release)", not os.path.exists(os.path.join(ROOT, "release.bat")))

    print("6) Patch notes: one file for the repo, the release text and the help page")
    sections = m.patch_notes(ROOT)
    check(
        "public patch notes exist, every section has a date and entries",
        sections and all(s["title"] and s["items"] for s in sections),
        sections[:1],
    )
    check("limit and a missing file", len(m.patch_notes(ROOT, 1)) == 1 and m.patch_notes(tmp) == [])
    check("published with the snapshot", m.PATCH_NOTES in m.SHARE_INCLUDE)
    check(
        "bundled into the EXE",
        m.PATCH_NOTES + ";." in m.pyinstaller_args("win32") and m.PATCH_NOTES + ":." in m.pyinstaller_args("darwin"),
    )
    check("README points to them", m.PATCH_NOTES in read(ROOT, "README.md"))
    readme = read(ROOT, "README.md")
    named = [
        n
        for n in (
            "run.bat",
            "run.command",
            "PATCHNOTES.md",
            ".github/workflows/build.yml",
            "tests/run_all.py",
            "app.py",
        )
        if n in readme
    ]
    check(
        "every file the README names exists",
        len(named) == 6 and all(os.path.exists(os.path.join(ROOT, n)) for n in named),
        named,
    )
    check("README stays short", len(readme.splitlines()) <= 45, len(readme.splitlines()))
    check("without patch notes the release text is the start hint alone", m.release_notes(tmp) == m.RELEASE_NOTES)
    from _ui_common import setup

    _m, c, _tmp = setup()
    page = c.get("/hilfe").get_data(as_text=True)
    check(
        "help page shows the newest section",
        'id="neu"' in page
        and sections[0]["title"] in page
        and len(re.findall(r"<h3>", page.split('id="neu"')[1])) == min(3, len(sections)),
    )
    finish()
