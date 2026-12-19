"""Fail-closed evaluator for the JSON Schema 2020-12 subset used by contracts/generated/*.schema.json.

The server provides no jsonschema package, so the contract tests evaluate the generated schemas
with this evaluator; when jsonschema is importable the tests also cross-check against it.
Any keyword outside SUPPORTED raises SchemaError instead of being silently ignored.
"""

import re
from typing import Any, Dict, List

ANNOTATIONS = {"$schema", "$id", "$comment", "title", "description"}
SUPPORTED = ANNOTATIONS | {
    "type", "const", "enum", "not", "allOf", "anyOf", "if", "then",
    "required", "properties", "additionalProperties", "items", "contains", "minItems", "maxItems",
    "pattern", "minLength", "minimum", "maximum",
}


class SchemaError(ValueError):
    pass


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _type_ok(v: Any, t: str) -> bool:
    if t == "object":
        return isinstance(v, dict)
    if t == "array":
        return isinstance(v, list)
    if t == "string":
        return isinstance(v, str)
    if t == "boolean":
        return isinstance(v, bool)
    if t == "null":
        return v is None
    if t == "number":
        return _is_number(v)
    if t == "integer":
        return _is_number(v) and float(v).is_integer()
    raise SchemaError("unsupported type %r" % t)


def json_equal(a: Any, b: Any) -> bool:
    """JSON value equality: booleans never equal numbers; 1 == 1.0."""
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if _is_number(a) and _is_number(b):
        return a == b
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(json_equal(a[k], b[k]) for k in a)
    return type(a) is type(b) and a == b


def errors(schema: Dict[str, Any], inst: Any, path: str = "$") -> List[str]:
    if not isinstance(schema, dict):
        raise SchemaError("schema at %s is not an object" % path)
    unknown = set(schema) - SUPPORTED
    if unknown:
        raise SchemaError("unsupported keyword(s) %s at %s" % (sorted(unknown), path))
    out: List[str] = []
    if "type" in schema and not _type_ok(inst, schema["type"]):
        return ["%s: expected %s" % (path, schema["type"])]
    if "const" in schema and not json_equal(inst, schema["const"]):
        out.append("%s: %r != const %r" % (path, inst, schema["const"]))
    if "enum" in schema and not any(json_equal(inst, e) for e in schema["enum"]):
        out.append("%s: %r not in enum" % (path, inst))
    if "not" in schema and not errors(schema["not"], inst, path):
        out.append("%s: matches 'not' schema" % path)
    for sub in schema.get("allOf", []):
        out += errors(sub, inst, path)
    if "anyOf" in schema and all(errors(sub, inst, path) for sub in schema["anyOf"]):
        out.append("%s: no anyOf branch matches" % path)
    if "if" in schema and not errors(schema["if"], inst, path) and "then" in schema:
        out += errors(schema["then"], inst, path)
    if isinstance(inst, dict):
        for k in schema.get("required", []):
            if k not in inst:
                out.append("%s: missing required %r" % (path, k))
        for k, sub in schema.get("properties", {}).items():
            if k in inst:
                out += errors(sub, inst[k], "%s.%s" % (path, k))
        if "additionalProperties" in schema:
            if not isinstance(schema["additionalProperties"], dict):
                raise SchemaError("boolean additionalProperties unsupported at %s" % path)
            for k in inst:
                if k not in schema.get("properties", {}):
                    out += errors(schema["additionalProperties"], inst[k], "%s.%s" % (path, k))
    if isinstance(inst, list):
        if "items" in schema:
            for i, v in enumerate(inst):
                out += errors(schema["items"], v, "%s[%d]" % (path, i))
        if "contains" in schema and all(errors(schema["contains"], v, path) for v in inst):
            out.append("%s: no item matches 'contains'" % path)
        if "minItems" in schema and len(inst) < schema["minItems"]:
            out.append("%s: fewer than %d items" % (path, schema["minItems"]))
        if "maxItems" in schema and len(inst) > schema["maxItems"]:
            out.append("%s: more than %d items" % (path, schema["maxItems"]))
    if isinstance(inst, str):
        if "pattern" in schema and re.search(schema["pattern"], inst) is None:
            out.append("%s: %r does not match %r" % (path, inst, schema["pattern"]))
        if "minLength" in schema and len(inst) < schema["minLength"]:
            out.append("%s: shorter than %d" % (path, schema["minLength"]))
    if _is_number(inst) and "minimum" in schema and inst < schema["minimum"]:
        out.append("%s: %r < minimum %r" % (path, inst, schema["minimum"]))
    if _is_number(inst) and "maximum" in schema and inst > schema["maximum"]:
        out.append("%s: %r > maximum %r" % (path, inst, schema["maximum"]))
    return out


def is_valid(schema: Dict[str, Any], inst: Any) -> bool:
    return not errors(schema, inst)


def check_schema_keywords(schema: Any, path: str = "$") -> None:
    """Raise SchemaError if any (nested) schema uses an unsupported keyword."""
    if not isinstance(schema, dict):
        raise SchemaError("schema at %s is not an object" % path)
    unknown = set(schema) - SUPPORTED
    if unknown:
        raise SchemaError("unsupported keyword(s) %s at %s" % (sorted(unknown), path))
    for key in ("not", "if", "then", "items", "contains", "additionalProperties"):
        if key in schema:
            check_schema_keywords(schema[key], "%s/%s" % (path, key))
    for key in ("allOf", "anyOf"):
        for i, sub in enumerate(schema.get(key, [])):
            check_schema_keywords(sub, "%s/%s/%d" % (path, key, i))
    for k, sub in schema.get("properties", {}).items():
        check_schema_keywords(sub, "%s/properties/%s" % (path, k))
