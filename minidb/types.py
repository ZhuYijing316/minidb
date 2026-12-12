"""Value types, coercion and comparison for minidb."""
import json

INT = "INT"
TEXT = "TEXT"
FLOAT = "FLOAT"
BOOL = "BOOL"
TYPES = (INT, TEXT, FLOAT, BOOL)

_ALIASES = {
    "INTEGER": INT, "I32": INT, "I64": INT,
    "STRING": TEXT, "VARCHAR": TEXT, "STR": TEXT,
    "REAL": FLOAT, "DOUBLE": FLOAT, "F64": FLOAT,
    "BOOLEAN": BOOL,
}


class DataError(Exception):
    pass


def normalize_type(name):
    u = name.upper()
    if u in TYPES:
        return u
    if u in _ALIASES:
        return _ALIASES[u]
    raise DataError(f"unknown type: {name}")


def coerce(value, typ):
    """Convert a parsed literal to the column's type."""
    if value is None:
        return None
    try:
        if typ == INT:
            if isinstance(value, bool):
                return int(value)
            return int(value)
        if typ == FLOAT:
            return float(value)
        if typ == BOOL:
            if isinstance(value, bool):
                return value
            if isinstance(value, (int, float)):
                return bool(value)
            return str(value).lower() in ("true", "1", "yes", "t")
        if typ == TEXT:
            return str(value)
    except (ValueError, TypeError) as exc:
        raise DataError(f"cannot coerce {value!r} to {typ}") from exc
    raise DataError(f"unsupported type {typ}")


def compare(a, b):
    """Three-way comparison with SQL-style NULL ordering (NULL sorts first)."""
    if a is None and b is None:
        return 0
    if a is None:
        return -1
    if b is None:
        return 1
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return (a > b) - (a < b)
    sa, sb = str(a), str(b)
    return (sa > sb) - (sa < sb)


def encode_record(record, columns):
    """Serialize a record to bytes in column order."""
    return json.dumps([record.get(c) for c in columns], ensure_ascii=False).encode("utf-8")


def decode_record(raw, columns):
    values = json.loads(raw.decode("utf-8"))
    return dict(zip(columns, values))
