"""SR15-241. Accept ZIP attachments on the 238 API. No migration or quota change."""
import os
from pathlib import Path
import shutil
import sys

import install_zip as previous

release, chat, check = previous.release, previous.chat, previous.check
prior = previous.destination
OUTPUT = "45fef19639d02ee0ac35f4d0ee8fc20d77ea534683a1d1060f3aa48fb99d3633"
PATCH = "44b860ce4371938302c303a8a679d181f20c01481ad6ed9519836490e17f4b3d"
destination = prior.parent / ("kz-zip-input-" + OUTPUT[:10])
override = previous.override.with_name("99-zz-zip-input.conf")
added = "seller_plugin/disk/archive.py"
modules = ("seller_plugin/native_attachment.py", "seller_plugin/disk/tools.py", added)


def state():
    check(
        release.digest(previous.override)
        == "fe00a2f481dbd973f9dc8e2ebd179dcaf48cb7f1821dfc71ce5507dab5afd629",
        "238 service path",
    )
    return previous.state()


def build(source, dest):
    patch = dest / "import_zip.patch"
    check(release.digest(patch) == PATCH, "patch drift")
    site = source / "site.sha256"
    check(release.digest(site) == previous.OUTPUT, "source manifest")
    manifest = site.read_text()
    app = dest / "app"
    shutil.copytree(source / "app", app, symlinks=True,
                    ignore=shutil.ignore_patterns("__pycache__"))
    check(not os.path.lexists(app / added), "unexpected ZIP module")
    for name in modules:
        check((app / name).resolve() == app / name, "unexpected link")
    release.run("patch", "-p1", "--batch", "--forward", "--fuzz=0", "--no-backup-if-mismatch", "-i", str(patch), cwd=app)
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
    release.manifest(prior, previous.OUTPUT)
    previous.quiet()
    if sys.argv[1:] == ["--stage"]:
        build(prior, destination)
        shutil.copy2(prior / "dependency.sha256", destination / "dependency.sha256")
    release.manifest(destination, OUTPUT)
    for name in modules:
        release.run("runuser", "-u", "sellrum", "--", "test", "-r", str(destination / "app" / name))
    print("Verified 238 and 241, schema 0023, no active schedules or running ticks", flush=True)
    if sys.argv[1:] == ["--apply"]:
        previous.quiet()
        chat.switch(prior, destination, override, had_widget=False, state=state)


if __name__ == "__main__":
    main()
