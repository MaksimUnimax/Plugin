"""Build and inspect the portable Sellrum ZIP. The private development plugin is not modified."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import struct
from urllib.parse import urlparse
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "packaging/sellrum"
FILES = ["plugin.json", "mcp.json", "assets/sellrum.png"]
PREFIX = "https://agent-plugins.org/schemas/1.0.0/"


def require(ok, message):
    if not ok:
        raise ValueError(message)


def string(value, maximum):
    return isinstance(value, str) and value.strip() and len(value) <= maximum


def check(archive):
    with ZipFile(archive) as z:
        require(z.namelist() == FILES and z.testzip() is None, "ZIP inventory or CRC")
        for path in FILES:
            require(z.read(path) == (PACKAGE / path).read_bytes(), path)
        manifest = json.loads(z.read("plugin.json"))
        remote = json.loads(z.read("mcp.json"))
        icon = z.read(FILES[2])
    require(manifest["$schema"] == PREFIX + "plugin.schema.json" and
            remote["$schema"] == PREFIX + "mcp.schema.json", "schema")
    require(manifest["name"] == "sellrum", "name")
    ext = manifest["extensions"]["com.openai"]
    require("apps" not in ext and "apps" not in manifest, "private binding")
    require(set(remote["mcpServers"]) == {"sellrum"}, "server count")
    server = remote["mcpServers"]["sellrum"]
    require(server["type"] == "streamable-http" and server["url"] == "https://sellrum.kz/mcp", "transport")
    auth = server["extensions"]["com.openai"]["auth"]
    require(auth["type"] == "oauth" and auth["client"] == {"mode": "dcr"}
            and set(auth["defaultScopes"]) == {"offline_access", "sellrum"}, "authorization")
    listing = ext["interface"]
    for field, limit in [("displayName", 30), ("shortDescription", 30), ("longDescription", 4000)]:
        require(string(listing[field], limit), field)
    require(listing["category"] == "Business & Operations", "category")
    prompts = listing["defaultPrompt"]
    require(len(prompts) == len(set(prompts)) <= 3 and
            all(string(p, 128) and "\n" not in p and "@" not in p for p in prompts), "prompts")
    for field, suffix in (("websiteURL", "/"), ("supportURL", "/support/"),
                          ("privacyPolicyURL", "/privacy/"), ("termsOfServiceURL", "/terms/")):
        require(listing[field] == "https://sellrum.kz" + suffix, field)
    require(listing["logo"] == listing["composerIcon"] == "./" + FILES[2], "icon path")
    w, h = struct.unpack(">II", icon[16:24])
    require(icon.startswith(b"\x89PNG\r\n\x1a\n") and 256 <= w == h <= 4096 and
            len(icon) <= 5 * 1024**2, "icon PNG")
    review = ext["review"]
    require(not {"reviewer_instructions", "test_credentials"}.intersection(review), "private fields")
    with (ROOT / "packaging/catalog-241.tsv").open() as stream:
        tools = dict(list(csv.reader(stream, delimiter="\t"))[1:])
    require(len(tools) == 37 and all(v in ("100","010","000","011") for v in tools.values()), "catalog")
    seen = set()
    for kind, count in (("positive", 5), ("negative", 3)):
        cases = review["test_cases"][kind]
        require(len(cases) == count, kind)
        for item in cases:
            require(string(item["description"], 4000) and string(item["prompt"], 4000), "case text")
            require(item["prompt"] not in seen, "duplicate prompt")
            seen.add(item["prompt"])
            if kind == "positive":
                require(string(item["expected_behavior"], 4000), "expectation")
                for name in item["tools_triggered"].split(", "):
                    require(name in tools, name)
    pub = ext["publication"]
    require(pub.get("countries") == [], "owner requested all available countries")
    require(pub["release_notes"] and isinstance(review["commerce"], bool), "review metadata")
    require(set(pub["translations"]) == {"ru-KZ", "kk-KZ"}, "locales")
    for locale, v in pub["translations"].items():
        require(string(v["subtitle"], 30) and string(v["description"], 4000), locale)
    missing = []
    if not string(listing.get("developerName"), 80):
        missing.append("developerName")
    demo = urlparse(review.get("demo_recording_url", ""))
    if demo.scheme != "https" or not demo.hostname or demo.username is not None:
        missing.append("demo_recording_url")
    print("Archive content and metadata verified. Remote review cases not executed.")
    print("Missing package information:", ", ".join(missing) or "none")
    print(archive.name, archive.stat().st_size, hashlib.sha256(archive.read_bytes()).hexdigest())
    return missing


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--draft", action="store_true", help="permit incomplete review information")
    args = parser.parse_args()
    require(not args.output.resolve().is_relative_to(PACKAGE), "output inside plugin")
    require(sorted(str(p.relative_to(PACKAGE)) for p in PACKAGE.rglob("*")
                   if not p.is_dir()) == sorted(FILES), "source inventory")
    require(not any(p.is_symlink() for p in PACKAGE.rglob("*")), "symlink")
    with ZipFile(args.output, "x", compression=ZIP_DEFLATED) as z:
        for path in FILES:
            item = ZipInfo(path)
            item.external_attr = 0o100644 << 16
            z.writestr(item, (PACKAGE / path).read_bytes(), compress_type=ZIP_DEFLATED)
    try:
        missing = check(args.output)
        require(not missing or args.draft, "incomplete review metadata")
    except Exception:
        args.output.unlink()
        raise


if __name__ == "__main__":
    main()
