#!/usr/bin/env python3
"""Read only the approved local Sellrum instructions, with no network or disk writes."""

import argparse
import hashlib
import json
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
EDITION = "2026-12-14"
MANIFEST = "docs/rules/manifest.json"
MANIFEST_SHA256 = "f3fb12a200835f1721aad02ce4e802c099d6308e776b5e209fce013b5d8870c9"
START = ("AGENTS.md", "PROJECT.md")
ACCEPTANCE = START + (
    "ACCEPTANCE.md",
    "docs/rules/masterskaya-core-work-01.txt",
    "docs/rules/masterskaya-core-dual-01.txt",
    "docs/rules/octoport-core-work-01.md",
)
REQUIRED = ACCEPTANCE + (
    "docs/WORKSPACE-CONTRACT.md",
    "docs/RELEASE-PLAN.md",
    "docs/RELEASE-RUNBOOK.md",
    "docs/PRIVATE-MCP.md",
)


def read_bytes(name):
    path = ROOT / name
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError(f"ожидается обычный файл в дереве проекта — {name}")
    return path.read_bytes()


def verified_sources():
    raw = read_bytes(MANIFEST)
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError(f"не совпадает SHA-256 перечня {MANIFEST}")
    data = json.loads(raw.decode("utf-8"))
    if data["edition"] != EDITION or tuple(data["files"]) != REQUIRED:
        raise ValueError("изменились редакция, состав или порядок источников")
    sources = {}
    for name in REQUIRED:
        value = read_bytes(name)
        actual = {"bytes": len(value), "sha256": hashlib.sha256(value).hexdigest()}
        if data["files"][name] != actual:
            raise ValueError(f"размер или SHA-256 не совпадает — {name}")
        text = value.decode("utf-8")
        if not text.strip():
            raise ValueError(f"пустой источник — {name}")
        sources[name] = text
    for name in ACCEPTANCE[1:]:
        if f"]({name})" not in sources["AGENTS.md"]:
            raise ValueError(f"нет обязательной ссылки — {name}")
    return sources


def main():
    parser = argparse.ArgumentParser(description="Сверить редакцию правил Sellrum и прочитать выбранные разделы.")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true", help="только результат проверки")
    mode.add_argument("--acceptance", action="store_true", help="включить приёмку и правила смежных проектов")
    mode.add_argument("--full", action="store_true", help="вывести все документы из перечня")
    args = parser.parse_args()
    try:
        sources = verified_sources()
    except (OSError, RuntimeError, ValueError, KeyError, TypeError) as error:
        print(f"Не удалось прочитать правила Plugin — {error}", file=sys.stderr)
        return 1
    sys.stdout.reconfigure(encoding="utf-8")
    if args.check:
        print(json.dumps({"edition": EDITION, "verified": list(sources), "manifest_sha256": MANIFEST_SHA256}))
        return 0
    selected = REQUIRED if args.full else ACCEPTANCE if args.acceptance else START
    print(f"Sellrum · {EDITION} · проверено источников — {len(sources)} · в выводе — {len(selected)}")
    for name in selected:
        print(f"\n=== {name} ===")
        sys.stdout.write(sources[name])
        if not sources[name].endswith("\n"):
            print()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
