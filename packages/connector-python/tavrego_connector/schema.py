"""The declarative JSON Schema subset used by Tavrego's version 1 action descriptors.

Validation is bounded and non-coercing. Remote references, executable validators and
unsupported keywords are refused when an action is declared.
"""

import calendar
import re
from urllib.parse import urlsplit

from . import jsondata

KEYWORDS = {"$schema", "type", "properties", "required", "additionalProperties", "items", "minItems", "maxItems",
            "minLength", "maxLength", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum",
            "enum", "const", "description", "title", "default", "pattern", "format", "unit", "anyOf", "oneOf"}
TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
LENGTHS = ("minLength", "maxLength", "minItems", "maxItems")
BOUNDS = ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum")
FORMATS = {"string": {"uuid", "date-time", "date", "email", "uri"}, "integer": {"int32", "int64"}, "number": {"float", "double"}}
GROUPS = {"object": ("properties", "required", "additionalProperties"), "array": ("items", "minItems", "maxItems"),
          "string": ("minLength", "maxLength", "pattern"), "number": (*BOUNDS, "unit")}
PATTERN = re.compile(r"\^[a-zA-Z0-9_-]*\[[a-zA-Z0-9_-]+\]\{[0-9]{1,3}(?:,[0-9]{1,3})?\}\$")
DATE = r"(?P<year>[0-9]{4})-(?P<month>[0-9]{2})-(?P<day>[0-9]{2})"
CLOCK = r"(?:[01][0-9]|2[0-3]):[0-5][0-9]"
EMAIL = re.compile(r"(?:[A-Za-z0-9_'+-]+\.)*[A-Za-z0-9_'+-]*[A-Za-z0-9_+-]@(?:[A-Za-z0-9][A-Za-z0-9-]*\.)+[A-Za-z]{2,}")


class SchemaError(ValueError):
    pass


def _require(valid, message):
    if not valid:
        raise SchemaError(message)


def object_schema(properties: dict) -> dict:
    """An object schema with every property required and no other properties."""
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def compile_schema(schema) -> dict:
    """A detached JSON snapshot after checking limits, types and keywords."""
    _require(jsondata.bounded(schema), "Schema must contain bounded JSON data.")
    encoded = jsondata.canonical(schema)
    _require(len(encoded.encode("utf-8")) <= 8192 and "\x00" not in encoded and "\\u0000" not in encoded,
             "Schema exceeds 8 KiB or contains a NUL character.")
    snapshot = jsondata.parse(encoded)
    nodes = [0]
    _check(snapshot, 0, nodes)
    return snapshot


def _check(node, depth, nodes):
    nodes[0] += 1
    _require(nodes[0] <= 200 and depth <= 8 and isinstance(node, dict), "Schemas need JSON objects with at most 200 nodes and eight levels.")
    _require(set(node) <= KEYWORDS, "Unsupported schema keyword.")
    _require("$schema" not in node or node["$schema"] == "https://json-schema.org/draft/2020-12/schema", "Use JSON Schema 2020-12.")
    kind = node.get("type")
    unions = [key for key in ("anyOf", "oneOf") if key in node]
    if unions:
        branches = node[unions[0]]
        _require(len(unions) == 1 and "type" not in node and isinstance(branches, list) and 1 <= len(branches) <= 4,
                 "Use one union with one to four branches and no sibling type.")
        for branch in branches:
            _check(branch, depth + 1, nodes)
    else:
        _require(isinstance(kind, str) and kind in TYPES, "Declare a supported JSON Schema type.")
    _check_typed(node, kind)
    if kind == "object":
        properties = node.get("properties")
        _require(isinstance(properties, dict) and len(properties) <= 50 and node.get("additionalProperties") is False,
                 "Objects need at most 50 declared properties and additionalProperties: false.")
        for name, child in properties.items():
            _require((name == "" or jsondata.text(name, 100)) and name not in ("__proto__", "constructor", "prototype"),
                     "Unsupported property name.")
            _check(child, depth + 1, nodes)
        if "required" in node:
            required = node["required"]
            _require(isinstance(required, list) and len(required) <= 50, "Required must list declared property names.")
            _require(all(isinstance(name, str) and name in properties for name in required) and len(set(required)) == len(required),
                     "Required must list distinct declared property names.")
    if kind == "array":
        _check(node.get("items"), depth + 1, nodes)
    if "enum" in node:
        _require(isinstance(node["enum"], list) and 1 <= len(node["enum"]) <= 50, "Enum needs one to 50 JSON scalars.")
        _require(all(_scalar(value) for value in node["enum"]), "Enum values must be JSON scalars.")
    if "const" in node:
        _require(_scalar(node["const"]), "Const must be a JSON scalar.")
    for keyword in ("description", "title"):
        _require(keyword not in node or isinstance(node[keyword], str), "Schema annotations must be strings.")
    if "default" in node:
        # What the application uses when the field is left out. Validation never fills it in.
        _require(node["default"] is not None and _scalar(node["default"]) and accepts(node, node["default"]),
                 "Default must be a string, number or boolean that matches its own schema.")


def _scalar(value):
    return value is None or isinstance(value, (bool, str)) or jsondata.is_number(value)


def _check_typed(node, kind):
    for expected, keywords in GROUPS.items():
        _require(not set(keywords) & node.keys() or expected == kind or (expected == "number" and kind == "integer"),
                 "A schema keyword does not apply to the declared type.")
    for keyword in LENGTHS:
        _require(keyword not in node or (jsondata.is_integer(node[keyword]) and 0 <= node[keyword] <= 65_536),
                 "Schema lengths must be whole numbers from 0 to 65536.")
    for keyword in BOUNDS:
        _require(keyword not in node or jsondata.is_number(node[keyword]), "Numeric bounds must be finite numbers.")
    if "pattern" in node:
        _require(isinstance(node["pattern"], str) and PATTERN.fullmatch(node["pattern"]) is not None,
                 "Use one anchored character class with a bounded length.")
    if "format" in node:
        _require(node["format"] in FORMATS.get(kind, ()), "Unsupported schema format.")
    if "unit" in node:
        _require(jsondata.text(node["unit"], 20) and jsondata.trim(node["unit"]) == node["unit"]
                 and re.search(r"[\x00-\x1f\x7f-\x9f]", node["unit"]) is None,
                 "Unit must be 1 to 20 characters without leading, trailing or control characters.")


def accepts(schema: dict, value) -> bool:
    return problem(schema, value) is None


def problem(schema: dict, value):
    """Where a value breaks its schema, as {"rule", "field"}: a schema keyword and a declared path, never a value.

    None when the value matches. An undeclared property is reported at its parent, because its name is data.
    """
    if not jsondata.bounded(value):
        return {"rule": "limits"}
    found = _problem(schema, value, "")
    if found is None:
        return None
    path, rule = found
    return {"rule": rule, "field": path} if len(path) <= 120 and re.fullmatch("(?:/[a-zA-Z0-9_-]+)+", path) else {"rule": rule}


def _equal(value, other):
    if jsondata.is_number(value) and jsondata.is_number(other):
        return float(value) == float(other)
    return type(value) is type(other) and value == other


def _problem(schema, value, path):
    union = schema.get("anyOf", schema.get("oneOf"))
    if union is not None:
        matches = sum(1 for branch in union if _problem(branch, value, path) is None)
        if matches == 0 or ("oneOf" in schema and matches != 1):
            return path, "oneOf" if "oneOf" in schema else "anyOf"
    if "const" in schema and not _equal(value, schema["const"]):
        return path, "const"
    if "enum" in schema and not any(_equal(value, item) for item in schema["enum"]):
        return path, "enum"
    kind = schema.get("type")
    if not _is_type(kind, value):
        return path, "type"
    if kind == "object":
        for name in schema.get("required", ()):
            if name not in value:
                return f"{path}/{name}", "required"
        for name, item in value.items():
            if name not in schema["properties"]:
                return path, "additionalProperties"
            found = _problem(schema["properties"][name], item, f"{path}/{name}")
            if found:
                return found
    elif kind == "array":
        if len(value) < schema.get("minItems", 0):
            return path, "minItems"
        if len(value) > schema.get("maxItems", 1000):
            return path, "maxItems"
        for index, item in enumerate(value):
            found = _problem(schema["items"], item, f"{path}/{index}")
            if found:
                return found
    elif kind == "string":
        if len(value) < schema.get("minLength", 0):
            return path, "minLength"
        if len(value) > schema.get("maxLength", 65_536):
            return path, "maxLength"
        if "pattern" in schema and re.fullmatch(schema["pattern"][1:-1], value) is None:
            return path, "pattern"
        if not _format(schema.get("format"), value):
            return path, "format"
    elif kind in ("number", "integer"):
        rule = _bounds(schema, value)
        if rule:
            return path, rule
    return None


def _is_type(kind, value):
    if kind == "object":
        return isinstance(value, dict)
    if kind == "array":
        return isinstance(value, list)
    if kind == "string":
        return isinstance(value, str)
    if kind == "number":
        return jsondata.is_number(value)
    if kind == "integer":
        return jsondata.is_integer(value)
    if kind == "boolean":
        return isinstance(value, bool)
    if kind == "null":
        return value is None
    return True  # The union was evaluated above.


def _bounds(schema, value):
    """The first broken bound, or None."""
    value = float(value)
    fmt = schema.get("format")
    if "minimum" in schema and value < schema["minimum"]:
        return "minimum"
    if "maximum" in schema and value > schema["maximum"]:
        return "maximum"
    if "exclusiveMinimum" in schema and value <= schema["exclusiveMinimum"]:
        return "exclusiveMinimum"
    if "exclusiveMaximum" in schema and value >= schema["exclusiveMaximum"]:
        return "exclusiveMaximum"
    if (fmt == "int32" and not -2_147_483_648 <= value <= 2_147_483_647) or (fmt == "int64" and abs(value) > jsondata.SAFE_INTEGER):
        return "format"
    return None


def _date(value, suffix=""):
    match = re.fullmatch(DATE + suffix, value)
    if not match:
        return False
    year, month, day = int(match["year"]), int(match["month"]), int(match["day"])
    # Year 0000 follows the same leap-year rule as 2000.
    return 1 <= month <= 12 and 1 <= day <= calendar.monthrange(year or 2000, month)[1]


def _format(fmt, value):
    if fmt == "uuid":
        return jsondata.uuid(value)
    if fmt == "date":
        return _date(value)
    if fmt == "date-time":
        return len(value) <= 35 and _date(value, "T" + CLOCK + r":[0-5][0-9](?:\.[0-9]+)?(?:Z|[+-]" + CLOCK + ")")
    if fmt == "email":
        return len(value.encode("utf-8")) <= 254 and EMAIL.fullmatch(value) is not None
    if fmt == "uri":
        return _uri(value)
    return True


def _uri(value):
    """An absolute URL with a scheme, as the WHATWG URL parser accepts it for this subset."""
    if not jsondata.text(value, 2048) or re.search("[\x00-\x1f]|" + jsondata.JS_WHITESPACE, value):
        return False
    if not re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*:", value):
        return False
    try:
        parts = urlsplit(value)
        parts.port  # noqa: B018 - raises for an invalid or out-of-range port
    except ValueError:
        return False
    return True
