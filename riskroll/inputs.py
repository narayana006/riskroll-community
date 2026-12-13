"""Strict validation helpers for JSON read from files and kubectl."""

from __future__ import annotations

import codecs
import hashlib
import json
from pathlib import Path


class InputError(ValueError):
    """An input could not be used."""


def mapping(value, field):
    if not isinstance(value, dict):
        raise InputError(f"{field} must be an object")
    return value


def array(value, field):
    if not isinstance(value, list):
        raise InputError(f"{field} must be an array")
    return value


def word(value, field):
    if not isinstance(value, str) or not value.strip():
        raise InputError(f"{field} must be a non-empty string")
    return value


def integer(value, field, low=0):
    if type(value) is not int or value < low or value > (1 << 63) - 1:
        raise InputError(f"{field} must be an integer from {low} to 2^63-1")
    return value


def complete_list(obj):
    """A Kubernetes page cannot establish the state of a whole collection."""
    meta = mapping(obj.get("metadata", {}), "list metadata")
    if meta.get("continue", "") != "" or integer(
        meta.get("remainingItemCount", 0), "remainingItemCount"
    ):
        raise InputError("incomplete Kubernetes list, provide all pages before evaluation")
    return array(obj.get("items"), "items")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InputError("duplicate JSON object key")
        result[key] = value
    return result


def _reject_constant(value):
    raise InputError(f"invalid JSON number {value}")


def decode(text, source):
    try:
        return json.loads(text, parse_constant=_reject_constant, object_pairs_hook=_unique_object)
    except (ValueError, RecursionError) as exc:
        raise InputError(f"{source}: {exc}") from exc


def read_json(path):
    try:
        data = Path(path).read_bytes()
        encoding = (
            "utf-16" if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else "utf-8-sig"
        )
        return decode(data.decode(encoding), path), hashlib.sha256(data).hexdigest()
    except (OSError, UnicodeError) as exc:
        raise InputError(f"{path}: {exc}") from exc
