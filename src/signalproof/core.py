"""Pure CSV profiling and drift comparison logic."""

from __future__ import annotations

import csv
import json
import re
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

FORMAT_VERSION = 1
TYPES = {"null", "boolean", "integer", "number", "date", "datetime", "string"}
INTEGER = re.compile(r"[+-]?\d+")
NUMBER = re.compile(r"[+-]?(?:(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)")
ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")
ISO_DATETIME = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}"
    r"(?::\d{2}(?:\.\d{1,6})?)?(?:Z|[+-]\d{2}:\d{2})?"
)


class SignalProofError(ValueError):
    """An input or baseline cannot be checked safely."""


@dataclass(frozen=True)
class Finding:
    category: str
    message: str


def _quoted(value: str) -> str:
    return json.dumps(value, ensure_ascii=True)


def _infer(value: str) -> str:
    value = value.strip()
    if not value:
        return "null"
    if value.lower() in {"true", "false"}:
        return "boolean"
    if INTEGER.fullmatch(value):
        return "integer"
    if NUMBER.fullmatch(value):
        try:
            if Decimal(value).is_finite():
                return "number"
        except InvalidOperation:
            pass
    if ISO_DATE.fullmatch(value):
        try:
            date.fromisoformat(value)
            return "date"
        except ValueError:
            pass
    if ISO_DATETIME.fullmatch(value):
        try:
            datetime.fromisoformat(value.replace("Z", "+00:00"))
            return "datetime"
        except ValueError:
            pass
    return "string"


def _merge(left: str, right: str) -> str:
    if left == "null":
        return right
    if right == "null" or left == right:
        return left
    if {left, right} == {"integer", "number"}:
        return "number"
    return "string"


def profile_csv(path: str | Path) -> dict[str, Any]:
    """Return a deterministic, value-free profile for a CSV file."""
    source = Path(path)
    try:
        with source.open("r", encoding="utf-8-sig", newline="") as stream:
            reader = csv.reader(stream, strict=True)
            try:
                headers = next(reader)
            except StopIteration as exc:
                raise SignalProofError("CSV is empty") from exc

            if not headers or any(not name.strip() for name in headers):
                raise SignalProofError("CSV headers must be non-blank")
            if len(set(headers)) != len(headers):
                raise SignalProofError("CSV headers must be unique")

            inferred = ["null"] * len(headers)
            null_counts = [0] * len(headers)
            row_count = 0
            for line_number, row in enumerate(reader, start=2):
                if len(row) != len(headers):
                    raise SignalProofError(
                        f"row {line_number} has {len(row)} fields; expected {len(headers)}"
                    )
                row_count += 1
                for index, value in enumerate(row):
                    kind = _infer(value)
                    if kind == "null":
                        null_counts[index] += 1
                    inferred[index] = _merge(inferred[index], kind)
    except UnicodeDecodeError as exc:
        raise SignalProofError("CSV must be valid UTF-8") from exc
    except csv.Error as exc:
        raise SignalProofError(f"malformed CSV: {exc}") from exc
    except OSError as exc:
        raise SignalProofError(f"cannot read CSV: {exc.strerror or exc}") from exc

    if row_count == 0:
        raise SignalProofError("CSV must contain at least one data row")

    return {
        "format_version": FORMAT_VERSION,
        "row_count": row_count,
        "columns": [
            {"name": name, "type": kind, "null_count": null_count}
            for name, kind, null_count in zip(headers, inferred, null_counts)
        ],
    }


def validate_profile(profile: Any) -> dict[str, Any]:
    """Validate the public baseline format and return it unchanged."""
    if not isinstance(profile, dict):
        raise SignalProofError("baseline must be a JSON object")
    version = profile.get("format_version")
    if type(version) is not int or version != FORMAT_VERSION:
        raise SignalProofError(f"unsupported baseline format_version; expected {FORMAT_VERSION}")
    row_count = profile.get("row_count")
    if type(row_count) is not int or row_count < 1:
        raise SignalProofError("baseline row_count must be a positive integer")
    columns = profile.get("columns")
    if not isinstance(columns, list) or not columns:
        raise SignalProofError("baseline columns must be a non-empty array")

    names: set[str] = set()
    for column in columns:
        if not isinstance(column, dict):
            raise SignalProofError("each baseline column must be an object")
        name = column.get("name")
        if not isinstance(name, str) or not name.strip():
            raise SignalProofError("baseline column names must be non-blank strings")
        if name in names:
            raise SignalProofError(f"duplicate baseline column {_quoted(name)}")
        names.add(name)
        if column.get("type") not in TYPES:
            raise SignalProofError(f"invalid type for baseline column {_quoted(name)}")
        null_count = column.get("null_count")
        if type(null_count) is not int or not 0 <= null_count <= row_count:
            raise SignalProofError(f"invalid null_count for baseline column {_quoted(name)}")
    return profile


def load_baseline(path: str | Path) -> dict[str, Any]:
    source = Path(path)
    try:
        profile = json.loads(source.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise SignalProofError("baseline must be valid UTF-8") from exc
    except json.JSONDecodeError as exc:
        raise SignalProofError(f"baseline is not valid JSON at line {exc.lineno}") from exc
    except (ValueError, RecursionError) as exc:
        raise SignalProofError("baseline is not valid JSON") from exc
    except OSError as exc:
        raise SignalProofError(f"cannot read baseline: {exc.strerror or exc}") from exc
    return validate_profile(profile)


def compare_profiles(
    baseline: dict[str, Any],
    current: dict[str, Any],
    max_null_increase: Decimal = Decimal("0"),
) -> list[Finding]:
    """Collect every blocking schema, type, and null-rate change."""
    validate_profile(baseline)
    validate_profile(current)
    if not max_null_increase.is_finite() or not Decimal("0") <= max_null_increase <= Decimal("1"):
        raise SignalProofError("max null increase must be between 0 and 1")

    expected = {column["name"]: column for column in baseline["columns"]}
    observed = {column["name"]: column for column in current["columns"]}
    findings: list[Finding] = []

    for name in expected:
        if name in observed:
            continue
        findings.append(Finding("SCHEMA", f"missing column {_quoted(name)}"))
    for name in observed:
        if name in expected:
            continue
        findings.append(Finding("SCHEMA", f"unexpected column {_quoted(name)}"))

    baseline_rows = baseline["row_count"]
    current_rows = current["row_count"]
    allowed_increase = Fraction(max_null_increase)
    for name in expected:
        if name not in observed:
            continue
        before = expected[name]
        after = observed[name]
        before_type = before["type"]
        after_type = after["type"]
        compatible = (
            before_type == after_type
            or (before_type == "number" and after_type == "integer")
            or before_type == "null"
            or after_type == "null"
        )
        if not compatible:
            findings.append(
                Finding("TYPE", f"{_quoted(name)}: {before_type} -> {after_type}")
            )

        before_rate = Fraction(before["null_count"], baseline_rows)
        after_rate = Fraction(after["null_count"], current_rows)
        increase = after_rate - before_rate
        if increase > allowed_increase:
            before_percent = Decimal(before["null_count"]) * 100 / Decimal(baseline_rows)
            after_percent = Decimal(after["null_count"]) * 100 / Decimal(current_rows)
            increase_percent = after_percent - before_percent
            allowed_percent = max_null_increase * 100
            findings.append(
                Finding(
                    "NULL",
                    f"{_quoted(name)}: {before_percent:.2f}% -> {after_percent:.2f}% "
                    f"(+{increase_percent:.2f} pp; max +{allowed_percent:.2f} pp)",
                )
            )
    return findings


def dumps_profile(profile: dict[str, Any]) -> str:
    validate_profile(profile)
    return json.dumps(profile, ensure_ascii=False, indent=2) + "\n"
