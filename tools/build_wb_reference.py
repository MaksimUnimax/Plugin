"""Compile reviewed API metadata from a pinned, offline OpenAPI mirror (PyYAML)."""
from hashlib import sha256
import json
from pathlib import Path
import sys
import yaml
from jsonschema import Draft202012Validator

HERE = Path(__file__).resolve().parent
REVIEW = json.loads((HERE / "wb_read_review.json").read_text())
TARGET = HERE.parent / "sellrum_core" / "api_specs" / "wb.json"
SCALARS = {"type", "minimum", "maximum", "minLength", "maxLength", "minItems",
           "maxItems", "enum", "format", "pattern", "uniqueItems", "multipleOf"}


def deref(doc, node):
    seen = set()
    while "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/components/") or ref in seen:
            raise ValueError(ref)
        seen.add(ref)
        node = doc
        for part in ref[2:].split("/"):
            node = node[part]
    return node


def clean(doc, raw, depth=0):
    if depth > 16:
        raise ValueError("recursive input")
    schema = deref(doc, raw)
    out = {k: v for k, v in schema.items() if k in SCALARS}
    for op in ("allOf", "oneOf", "anyOf"):
        if op in schema:
            out[op] = [clean(doc, part, depth+1) for part in schema[op] if op != "allOf" or set(part) != {"description"}]
    if "properties" in schema:
        out["type"] = "object"
        out["properties"] = {k: clean(doc, v, depth+1) for k, v in schema["properties"].items()}
        if "allOf" not in schema:
            out["additionalProperties"] = False
        if schema.get("required"):
            out["required"] = schema["required"]
    if "items" in schema:
        out["items"] = clean(doc, schema["items"], depth+1)
    if not out:
        raise ValueError("missing input type")
    if schema.get("nullable"):
        return {"anyOf": [out, {"type": "null"}]}
    return out


def describe(doc, group, op, verb):
    props, required, query, csv = {}, [], [], []
    for arg in group.get("parameters", []) + op.get("parameters", []):
        arg = deref(doc, arg)
        if arg["in"] not in ("path", "query"):
            raise ValueError("unsupported transport")
        name = arg["name"]
        if name in props:
            raise ValueError("ambiguous argument")
        props[name] = clean(doc, arg["schema"])
        if arg.get("required") or arg["in"] == "path":
            required.append(name)
        if arg["in"] == "query":
            query.append(name)
            if arg.get("explode") is False and props[name].get("type") == "array":
                csv.append(name)
    body = deref(doc, op.get("requestBody", {}))
    if verb == "POST":
        props["body"] = clean(doc, body["content"]["application/json"]["schema"])
        if body.get("required", True):
            required.append("body")
    elif body:
        raise ValueError("unexpected body")
    schema = dict(type="object", properties=props, additionalProperties=False, required=required)
    Draft202012Validator.check_schema(schema)
    response = deref(doc, op["responses"]["200"])
    if not any(t.startswith("application/json") for t in response.get("content", {})):
        raise ValueError("non-JSON response")
    return dict(input=schema, query=query, csv=csv, effect="read",
                allows_empty="204" in op["responses"])


def compile_catalog(directory):
    catalog, seen = [], set()
    for part, digest in REVIEW["sha256"].items():
        raw = (directory / (part + ".yaml")).read_bytes()
        if sha256(raw).hexdigest() != digest:
            raise ValueError("Unreviewed OpenAPI change: " + part)
        doc = yaml.load(raw, Loader=getattr(yaml, "CSafeLoader", yaml.SafeLoader))
        for path, group in doc["paths"].items():
            for method, op in group.items():
                if method not in {"get", "post", "put", "patch", "delete"}:
                    continue
                verb = method.upper()
                operation = verb + " " + path
                if operation in seen:
                    raise ValueError(operation)
                seen.add(operation)
                urls = op.get("servers") or group.get("servers") or doc["servers"]
                url = urls[0]["url"]
                if not url.startswith("https://") or not url.endswith(".wildberries.ru"):
                    raise ValueError(url)
                row = dict(method=verb, path=path, host=url[8:], name=op["summary"].strip(),
                           section=part, operation=operation, effect="unclassified")
                if op.get("deprecated"):
                    row["unavailable"] = "deprecated"
                elif operation in REVIEW["reads"]:
                    if verb not in ("GET", "POST"):
                        raise ValueError(operation)
                    row.update(describe(doc, group, op, verb))
                catalog.append(row)
    if not set(REVIEW["reads"]).issubset(seen):
        raise ValueError("Missing method")
    return catalog


if __name__ == "__main__":
    entries = compile_catalog(Path(sys.argv[1]))
    TARGET.write_text("[\n" + ",\n".join(json.dumps(op, ensure_ascii=False, separators=(",", ":"))
                                         for op in entries) + "\n]\n")
    print("operations", len(entries), "read schemas", sum("input" in op for op in entries))
