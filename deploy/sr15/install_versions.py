"""SR15-223. Conditional reads of both copies on the installed 214 API."""

import os
import shutil
import sys
from pathlib import Path

import install_resource as resource

release = resource.release
chat = resource.chat
check = release.require
prior = resource.destination
OUTPUT = "f41af530f13e524e16fd1e0f86ac124bc304af006355a88482f69b0fd7714cdc"
PATCH = "1a4bb3c8895dd1b71fd1952a8860626c668a27e56dae9cdfa8f2dc4ebe52d72d"
destination = prior.parent / ("kz-versions-" + OUTPUT[:10])
override = resource.override.with_name("99-versions.conf")
changed = ("seller_plugin/disk/tools.py", "seller_plugin/disk/service.py")


def state():
    check(
        release.digest(resource.override)
        == "836c2d1687a6d06e54b138526769c064b2e9fcab990cd4cd0fce15113dc1553e",
        "214 service path",
    )
    return resource.state()


def build(source, dest):
    patch = dest / "read_versions.patch"
    check(release.digest(patch) == PATCH, "patch drift")
    site = source / "site.sha256"
    check(release.digest(site) == resource.OUTPUT, "source manifest")
    manifest = site.read_text()
    app = dest / "app"
    shutil.copytree(
        source / "app", app, symlinks=True, ignore=shutil.ignore_patterns("__pycache__")
    )
    for name in changed:
        check((app / name).resolve() == app / name, "unexpected link")
    release.run(
        "patch", "-p1", "--batch", "--forward", "--fuzz=0", "-i", str(patch), cwd=app
    )
    for name in changed:
        module = app / name
        module.chmod(0o644)
        compile(module.read_bytes(), name, "exec")
        old = f"{release.digest(source / 'app' / name)}  {name}\n"
        check(manifest.count(old) == 1, "source module")
        manifest = manifest.replace(old, f"{release.digest(module)}  {name}\n")
    result = dest / "site.sha256"
    result.write_text(manifest)
    check(release.digest(result) == OUTPUT, "candidate manifest")
    shutil.copy2(source / "dependency.sha256", dest / "dependency.sha256")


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
    release.manifest(prior, resource.OUTPUT)
    chat.database()
    if sys.argv[1:] == ["--stage"]:
        build(prior, destination)
    release.manifest(destination, OUTPUT)
    for name in changed:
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
