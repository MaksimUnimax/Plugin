"""SR15-238. Add native ZIP ranges to the 223 API without changing the schema."""
import os
from pathlib import Path
import shutil
import sys

import install_versions as versions

release, chat, check = versions.release, versions.chat, versions.check
prior = versions.destination
OUTPUT = "22b50f5b7215741dcf1e81eb8a5a072203a92b854994079cf3a3e08fd0213396"
PATCH = "62c4da26f194939f8fb7032f5aeb6d517d3593cd2f2eb3d61e3607dc0c1372c2"
destination = prior.parent / ("kz-zip-" + OUTPUT[:10])
override = versions.override.with_name("99-zip.conf")
added = "seller_plugin/disk/export.py"
modules = (*versions.changed, "seller_plugin/disk/files.py", added)


def state():
    check(
        release.digest(versions.override)
        == "11dc2973be7de6d554af19490727aad11ddd7ef506ab14d7319bb567af5951b0",
        "223 service path",
    )
    return versions.state()


def quiet():
    # This release has a separate owner condition: leave any ongoing Dot run alone.
    recent = release.run("journalctl", "--quiet", "--no-pager", "-o", "cat",
                         "--since", "120 seconds ago", "-u", release.api)
    check("CallToolRequest" not in recent and "action=" not in recent, "recent MCP activity")
    chat.database()


def build(source, dest):
    patch = dest / "export_zip.patch"
    check(release.digest(patch) == PATCH, "patch drift")
    site = source / "site.sha256"
    check(release.digest(site) == versions.OUTPUT, "source manifest")
    manifest = site.read_text()
    app = dest / "app"
    shutil.copytree(source / "app", app, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    check(not os.path.lexists(app / added), "unexpected ZIP module")
    for name in modules:
        check((app / name).resolve() == app / name, "unexpected link")
    release.run("patch", "-p1", "--batch", "--forward", "--fuzz=0", "-i", str(patch), cwd=app)
    for name in modules:
        module = app / name
        module.chmod(0o644)
        compile(module.read_bytes(), name, "exec")
        new = f"{release.digest(module)}  {name}\n"
        if name == added:
            manifest += new
        else:
            old = f"{release.digest(source / 'app' / name)}  {name}\n"
            check(manifest.count(old) == 1, "source module")
            manifest = manifest.replace(old, new)
    result = dest / "site.sha256"
    result.write_text(manifest)
    check(release.digest(result) == OUTPUT, "candidate manifest")


def main():
    os.umask(0o077)
    check(os.geteuid() == 0 and Path(__file__).resolve().parent == destination, "location")
    check(sys.argv[1:] in (["--stage"], ["--apply"]), "expected --stage or --apply")
    release.backup = destination / "rollback"
    check(not os.path.lexists(override) and not os.path.lexists(release.backup), "already applied")
    state()
    release.services(prior)
    release.manifest(prior, versions.OUTPUT)
    quiet()
    if sys.argv[1:] == ["--stage"]:
        build(prior, destination)
        shutil.copy2(prior / "dependency.sha256", destination / "dependency.sha256")
    release.manifest(destination, OUTPUT)
    for name in modules:
        release.run("runuser", "-u", "sellrum", "--", "test", "-r", str(destination / "app" / name))
    print("Verified 223 and 238, schema 0023, no active schedules or running ticks", flush=True)
    if sys.argv[1:] == ["--apply"]:
        quiet()
        chat.switch(prior, destination, override, had_widget=False, state=state)


if __name__ == "__main__":
    main()
