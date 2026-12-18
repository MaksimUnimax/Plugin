"""SR15-214. Build the private download route against the pinned KZ 212 tree."""

import os
import shutil
import sys
from pathlib import Path

import install_metadata as metadata

chat = metadata.chat
release = metadata.release
check = release.require
prior = metadata.destination
BASE = metadata.OUTPUT
OUTPUT = "71e1bd5e2f5abca3da0f1718ac64f25a182fa9a9dbbdcec10b854372759de43f"
PATCH = "56a696bb92d37cefa86ad43b4bfe4224aaa8b6a14112d89388a5051b5300cc15"
destination = prior.parent / ("kz-resource-" + OUTPUT[:10])
override = metadata.override.with_name("99-resource.conf")
added = "seller_plugin/disk/resource.py"
changed = (
    "seller_plugin/disk/service.py",
    "seller_plugin/disk/tools.py",
    "seller_plugin/logging_filters.py",
    "seller_plugin/urls.py",
)


def state():
    check(
        release.digest(metadata.override)
        == "5b8e563e4baf0a67d6f556f02cdda6ec4ebe06427c5b691cfb3a44917331dba4",
        "212 service path",
    )
    return metadata.state()


def build(source, dest):
    patch = dest / "resource.patch"
    check(release.digest(patch) == PATCH, "patch drift")
    check(release.digest(source / "site.sha256") == BASE, "source manifest")
    app = dest / "app"
    shutil.copytree(
        source / "app", app, symlinks=True, ignore=shutil.ignore_patterns("__pycache__")
    )
    check(not os.path.lexists(app / added), "unexpected existing resource route")
    for name in (*changed, added):
        check((app / name).resolve() == app / name, "unexpected link")
    release.run(
        "patch",
        "-p1",
        "--batch",
        "--forward",
        "--fuzz=0",
        "-i",
        str(patch),
        cwd=app,
    )
    manifest = (source / "site.sha256").read_text()
    for name in (*changed, added):
        path = app / name
        path.chmod(0o644)
        compile(path.read_bytes(), name, "exec")
        new = f"{release.digest(path)}  {name}\n"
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
    check(
        os.geteuid() == 0 and Path(__file__).resolve().parent == destination, "location"
    )
    check(sys.argv[1:] in (["--stage"], ["--apply"]), "expected --stage or --apply")
    release.backup = destination / "rollback"
    check(
        not os.path.lexists(override) and not os.path.lexists(release.backup),
        "already applied",
    )
    state()
    release.services(prior)
    release.manifest(prior, BASE)
    chat.database()
    if sys.argv[1:] == ["--stage"]:
        build(prior, destination)
        shutil.copy2(prior / "dependency.sha256", destination / "dependency.sha256")
    release.manifest(destination, OUTPUT)
    for name in (*changed, added):
        release.run(
            "runuser",
            "-u",
            "sellrum",
            "--",
            "test",
            "-r",
            str(destination / "app" / name),
        )
    print(
        "Preflight passed, schema 0023, no running ticks or active schedules",
        flush=True,
    )
    if sys.argv[1:] == ["--apply"]:
        chat.switch(prior, destination, override, had_widget=False, state=state)


if __name__ == "__main__":
    main()
