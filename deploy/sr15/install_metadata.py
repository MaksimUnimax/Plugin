"""SR15-212. Only the file tool descriptors and download metadata validation change."""

import os
import shutil
import sys
from pathlib import Path

import install_chat as chat

release = chat.release
check = release.require
prior = chat.target
BASE = "0341fd89c15b55ab0e6d75bb668cd531af93945afa250f5a816b239b1519c3fa"
OUTPUT = "dcab4dc81f7a745b8920056c4f68689b0d3667f8f4e470ff2c70010357ad6f4b"
destination = prior.parent / ("kz-metadata-" + OUTPUT[:10])
override = chat.override.with_name("99-metadata.conf")
module = Path("seller_plugin/disk/tools.py")


def state():
    check(
        release.digest(chat.override)
        == "02ed6cf34c0aa669e9ed9c2508da9a77528152b509e599fb4d2d623c12b997ab",
        "211 service path",
    )
    return chat.config_state()


def build(source, dest):
    app = dest / "app"
    shutil.copytree(
        source / "app", app, symlinks=True, ignore=shutil.ignore_patterns("__pycache__")
    )
    path = app / module
    check(path.resolve() == path and path.is_file(), "module path")
    before = release.digest(path)
    patch = dest / "metadata.patch"
    check(
        release.digest(patch)
        == "a301275bc6dc4b18fb00fa95aa70e9a242d4faa4f5300580e6ce221e7c2ea4c7",
        "patch drift",
    )
    release.run(
        "patch",
        "--batch",
        "--forward",
        "--fuzz=0",
        str(path),
        "-i",
        str(patch),
        cwd=app,
    )
    path.chmod(0o644)
    compile(path.read_bytes(), str(module), "exec")
    old = (source / "site.sha256").read_text()
    row = f"{before}  {module}\n"
    check(old.count(row) == 1, "prior module")
    result = dest / "site.sha256"
    result.write_text(old.replace(row, f"{release.digest(path)}  {module}\n"))
    check(release.digest(result) == OUTPUT, "unexpected manifest")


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
    if sys.argv[1] == "--stage":
        build(prior, destination)
        shutil.copy2(prior / "dependency.sha256", destination / "dependency.sha256")
    release.manifest(destination, OUTPUT)
    release.run(
        "runuser",
        "-u",
        "sellrum",
        "--",
        "test",
        "-r",
        str(destination / "app" / module),
    )
    print(
        "Preflight passed, schema 0023, no running ticks or active schedules",
        flush=True,
    )
    if sys.argv[1] == "--apply":
        chat.switch(prior, destination, override, had_widget=False, state=state)


if __name__ == "__main__":
    main()
