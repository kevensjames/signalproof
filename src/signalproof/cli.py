"""Command-line interface for SignalProof."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import __version__
from .core import (
    SignalProofError,
    compare_profiles,
    dumps_profile,
    load_baseline,
    profile_csv,
)


def _rate(value: str) -> Decimal:
    try:
        rate = Decimal(value)
        valid = rate.is_finite() and Decimal("0") <= rate <= Decimal("1")
    except InvalidOperation as exc:
        raise argparse.ArgumentTypeError("must be a decimal between 0 and 1") from exc
    if not valid:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return rate


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="signalproof",
        description="Fail CI when a CSV quietly changes.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)

    profile = commands.add_parser("profile", help="create a deterministic CSV baseline")
    profile.add_argument("input", type=Path, help="CSV file to profile")
    profile.add_argument("--out", "--output", dest="output", type=Path)

    check = commands.add_parser("check", help="compare a CSV with a saved baseline")
    check.add_argument("input", type=Path, help="CSV file to check")
    check.add_argument("--baseline", type=Path, required=True)
    check.add_argument(
        "--null-rate-tolerance",
        "--max-null-increase",
        dest="max_null_increase",
        type=_rate,
        default=Decimal("0"),
        metavar="RATE",
        help="allowed absolute null-rate increase from 0 to 1 (default: 0)",
    )
    return parser


def _write_atomic(path: Path, content: str) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle = tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        )
        temporary = Path(handle.name)
        try:
            with handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, path)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    except OSError as exc:
        raise SignalProofError(f"cannot write baseline: {exc.strerror or exc}") from exc


def _same_path(left: Path, right: Path) -> bool:
    try:
        return left.resolve() == right.resolve()
    except (OSError, RuntimeError) as exc:
        raise SignalProofError("cannot resolve input or output path") from exc


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "profile":
            if args.output and _same_path(args.input, args.output):
                raise SignalProofError("output path cannot overwrite the input CSV")
            content = dumps_profile(profile_csv(args.input))
            if args.output:
                _write_atomic(args.output, content)
                print(f"SignalProof: baseline saved to {args.output}")
            else:
                print(content, end="")
            return 0

        baseline = load_baseline(args.baseline)
        current = profile_csv(args.input)
        findings = compare_profiles(baseline, current, args.max_null_increase)
        if not findings:
            print("SignalProof: PASS — no blocking drift")
            return 0

        noun = "change" if len(findings) == 1 else "changes"
        print(f"SignalProof: FAIL — {len(findings)} blocking {noun}\n")
        for finding in findings:
            print(f"[{finding.category}] {finding.message}")
        print("\nReview intentional changes before replacing the baseline.")
        return 1
    except SignalProofError as exc:
        print(f"SignalProof: ERROR — {exc}", file=sys.stderr)
        return 2
