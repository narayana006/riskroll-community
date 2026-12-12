"""Strict validation helpers for JSON read from files and kubectl."""

from __future__ import annotations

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


def _reject_constant(value):
    raise InputError(f"invalid JSON number {value}")


def decode(text, source):
    try:
        return json.loads(text, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as exc:
        raise InputError(f"{source}: {exc}") from exc


def read_json(path):
    try:
        return decode(Path(path).read_text(encoding="utf-8-sig"), path)
    except (OSError, UnicodeError) as exc:
        raise InputError(f"{path}: {exc}") from exc
