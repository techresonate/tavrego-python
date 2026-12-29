"""Canonical JSON and the runtime's size and shape limits for action data.

Canonical JSON sorts object keys by UTF-16 code units, preserves array order and encodes
strings and numbers exactly as ECMAScript ``JSON.stringify`` does, so bindings and action
fingerprints match the Node.js runtime byte for byte.
"""

import hashlib
import json
import math
import re

MAX_BYTES = 65_536
SAFE_INTEGER = 9_007_199_254_740_991
JS_WHITESPACE = "[\u0009-\u000d    -     　﻿]"
_SURROGATE = re.compile("[\ud800-\udfff]")
_UUID = re.compile(r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}", re.IGNORECASE)
_HEX = re.compile(r"[a-f0-9]{64}")


def is_number(value) -> bool:
    return (type(value) is int) or (type(value) is float and math.isfinite(value))


def is_integer(value) -> bool:
    return is_number(value) and float(value).is_integer()


def _string(value: str) -> str:
    # JSON.stringify keeps Unicode and escapes lone surrogates (well-formed JSON.stringify).
    return _SURROGATE.sub(lambda match: "\\u%04x" % ord(match.group()), json.dumps(value, ensure_ascii=False))


def _number(value) -> str:
    value = float(value)
    if not math.isfinite(value):
        return "null"
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    mantissa, _, exponent = repr(abs(value)).partition("e")
    whole, _, fraction = mantissa.partition(".")
    digits = (whole + fraction).lstrip("0")
    point = len(whole) + int(exponent or 0) - (len(whole + fraction) - len((whole + fraction).lstrip("0")))
    digits = digits.rstrip("0") or "0"
    k, n = len(digits), point
    if k <= n <= 21:
        return sign + digits + "0" * (n - k)
    if 0 < n <= 21:
        return sign + digits[:n] + "." + digits[n:]
    if -6 < n <= 0:
        return sign + "0." + "0" * -n + digits
    e = n - 1
    exp = ("+" if e >= 0 else "-") + str(abs(e))
    return sign + (digits if k == 1 else digits[0] + "." + digits[1:]) + "e" + exp


def _utf16(key: str) -> bytes:
    return key.encode("utf-16-be", "surrogatepass")


def canonical(value) -> str:
    if value is None or value is True or value is False:
        return json.dumps(value)
    if is_number(value) or type(value) is float:
        return _number(value)
    if isinstance(value, str):
        return _string(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(canonical(item) for item in value) + "]"
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise TypeError("JSON object keys must be strings.")
        return "{" + ",".join(_string(key) + ":" + canonical(value[key]) for key in sorted(value, key=_utf16)) + "}"
    raise TypeError("Use JSON scalars, lists or dicts.")


def encode(value) -> bytes:
    return canonical(value).encode("utf-8", "surrogatepass")


def fingerprint(value) -> str:
    return hashlib.sha256(encode(value)).hexdigest()


def _integer(text: str):
    number = int(text)
    # JavaScript reads every number as binary64.
    return number if abs(number) <= SAFE_INTEGER else float(number)


def _reject(constant):
    raise ValueError(f"Invalid JSON constant {constant}.")


def parse(raw):
    """Parse JSON as JavaScript's JSON.parse sees it (binary64 numbers, no NaN or Infinity)."""
    value = json.loads(raw, parse_int=_integer, parse_constant=_reject)
    return _normalize(value)


def _normalize(value):
    if type(value) is float and value.is_integer() and abs(value) <= SAFE_INTEGER:
        return int(value)
    if isinstance(value, list):
        return [_normalize(item) for item in value]
    if isinstance(value, dict):
        return {key: _normalize(item) for key, item in value.items()}
    return value


def copy(value):
    """A detached deep copy with the numbers the JavaScript sender sees."""
    return parse(canonical(value))


def bounded(value) -> bool:
    nodes = 0

    def walk(item, depth):
        nonlocal nodes
        nodes += 1
        if nodes > 10_000 or depth > 16:
            return False
        if isinstance(item, (list, tuple)):
            return len(item) <= 1000 and all(walk(child, depth + 1) for child in item)
        if isinstance(item, dict):
            return (len(item) <= 100 and all(isinstance(key, str) and valid_utf8(key) for key in item)
                    and all(walk(child, depth + 1) for child in item.values()))
        if isinstance(item, str):
            return valid_utf8(item) and len(item.encode("utf-8")) <= MAX_BYTES
        return item is None or isinstance(item, bool) or is_number(item)

    try:
        return walk(value, 0) and len(encode(value)) <= MAX_BYTES
    except (TypeError, RecursionError):
        return False


def valid_utf8(text: str) -> bool:
    return _SURROGATE.search(text) is None


def text(value, maximum: int) -> bool:
    """A non-empty string of at most `maximum` UTF-16 code units."""
    return isinstance(value, str) and value != "" and valid_utf8(value) and len(_utf16(value)) <= 2 * maximum


def trim(value: str) -> str:
    return re.sub(f"^{JS_WHITESPACE}+|{JS_WHITESPACE}+$", "", value)


def uuid(value) -> bool:
    return isinstance(value, str) and _UUID.fullmatch(value) is not None


def hex64(value) -> bool:
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def keys(value, required, optional=()) -> bool:
    return isinstance(value, dict) and set(required) <= value.keys() <= set(required) | set(optional)


def valid_id(value) -> bool:
    """Principal identifiers: non-empty UTF-8 text of at most 200 UTF-16 code units, no NUL."""
    return isinstance(value, str) and value != "" and "\x00" not in value and valid_utf8(value) and len(_utf16(value)) <= 400
