from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

from signalproof.cli import main
from signalproof.core import SignalProofError, compare_profiles, dumps_profile, profile_csv


class SignalProofTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def csv(self, name: str, content: str) -> Path:
        path = self.root / name
        path.write_text(content, encoding="utf-8", newline="")
        return path

    def test_profiles_types_and_nulls_without_values(self) -> None:
        source = self.csv(
            "orders.csv",
            "id,active,amount,day,created,note\n"
            "1,true,10.5,2026-09-01,2026-09-01T12:30:00,classified-value\n"
            "2,false,,2026-09-02,2026-09-02T12:30:00,ok\n",
        )
        profile = profile_csv(source)
        self.assertEqual(profile["row_count"], 2)
        self.assertEqual(
            [column["type"] for column in profile["columns"]],
            ["integer", "boolean", "number", "date", "datetime", "string"],
        )
        self.assertEqual(profile["columns"][2]["null_count"], 1)
        self.assertNotIn("classified-value", dumps_profile(profile))

    def test_identical_profile_is_deterministic_and_passes(self) -> None:
        source = self.csv("clean.csv", "id,amount\n1,2.5\n2,3.5\n")
        first = dumps_profile(profile_csv(source))
        second = dumps_profile(profile_csv(source))
        self.assertEqual(first, second)
        baseline = self.root / "baseline.json"
        baseline.write_text(first, encoding="utf-8")
        output = io.StringIO()
        with redirect_stdout(output):
            code = main(["check", str(source), "--baseline", str(baseline)])
        self.assertEqual(code, 0)
        self.assertIn("PASS", output.getvalue())

    def test_collects_schema_type_and_null_drift(self) -> None:
        before = profile_csv(self.csv("before.csv", "id,email,amount\n1,a@x.dev,2.5\n"))
        after = profile_csv(self.csv("after.csv", "id,amount,new\n2,broken,true\n"))
        findings = compare_profiles(before, after)
        self.assertEqual([finding.category for finding in findings], ["SCHEMA", "SCHEMA", "TYPE"])

    def test_number_to_integer_and_equal_null_tolerance_pass(self) -> None:
        before = profile_csv(self.csv("before.csv", "value,email\n1.5,a\n2.5,b\n"))
        after = profile_csv(self.csv("after.csv", "value,email\n1,a\n2,\n"))
        self.assertEqual(compare_profiles(before, after, Decimal("0.5")), [])
        self.assertEqual(len(compare_profiles(before, after, Decimal("0.49"))), 1)

    def test_invalid_csv_inputs_return_input_error(self) -> None:
        cases = {
            "empty.csv": "",
            "header.csv": "a,b\n",
            "blank.csv": "a, \n1,2\n",
            "duplicate.csv": "a,a\n1,2\n",
            "ragged.csv": "a,b\n1\n",
            "quoted.csv": 'a,b\n"unterminated,2\n',
        }
        for name, content in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(SignalProofError):
                    profile_csv(self.csv(name, content))

        invalid_utf8 = self.root / "invalid.csv"
        invalid_utf8.write_bytes(b"a\n\xff\n")
        with self.assertRaises(SignalProofError):
            profile_csv(invalid_utf8)

    def test_bom_and_crlf_are_supported(self) -> None:
        source = self.root / "bom.csv"
        source.write_bytes(b"\xef\xbb\xbfid,ok\r\n1,true\r\n")
        profile = profile_csv(source)
        self.assertEqual(profile["columns"][0]["name"], "id")
        self.assertEqual(profile["columns"][1]["type"], "boolean")

    def test_datetime_syntax_is_version_stable(self) -> None:
        conventional = profile_csv(
            self.csv("conventional.csv", "created\n2026-09-10T12:30:45Z\n")
        )
        compact = profile_csv(self.csv("compact.csv", "created\n20111104T000523\n"))
        self.assertEqual(conventional["columns"][0]["type"], "datetime")
        self.assertEqual(compact["columns"][0]["type"], "string")

    def test_bad_baseline_and_missing_file_exit_two(self) -> None:
        source = self.csv("data.csv", "id\n1\n")
        bad = self.root / "bad.json"
        bad.write_text(json.dumps({"format_version": 99}), encoding="utf-8")
        for arguments in (
            ["check", str(source), "--baseline", str(bad)],
            ["check", str(self.root / "missing.csv"), "--baseline", str(bad)],
        ):
            error = io.StringIO()
            with redirect_stderr(error):
                code = main(arguments)
            self.assertEqual(code, 2)
            self.assertIn("ERROR", error.getvalue())

        huge = self.root / "huge.json"
        huge.write_text(
            '{"format_version":1,"row_count":' + ("9" * 5000) + ',"columns":[]}',
            encoding="utf-8",
        )
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["check", str(source), "--baseline", str(huge)]), 2)

    def test_profile_writes_atomically_and_refuses_input_overwrite(self) -> None:
        source = self.csv("data.csv", "id\n1\n")
        baseline = self.root / "nested" / "baseline.json"
        with redirect_stdout(io.StringIO()):
            self.assertEqual(main(["profile", str(source), "--out", str(baseline)]), 0)
        self.assertEqual(json.loads(baseline.read_text())["row_count"], 1)
        with redirect_stderr(io.StringIO()):
            self.assertEqual(main(["profile", str(source), "--out", str(source)]), 2)

    def test_non_finite_tolerance_is_a_usage_error(self) -> None:
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as raised:
            main(
                [
                    "check",
                    "data.csv",
                    "--baseline",
                    "baseline.json",
                    "--null-rate-tolerance",
                    "NaN",
                ]
            )
        self.assertEqual(raised.exception.code, 2)

    def test_unresolvable_output_path_is_an_input_error(self) -> None:
        source = self.csv("data.csv", "id\n1\n")
        output = self.root / "baseline.json"
        with patch.object(Path, "resolve", side_effect=RuntimeError("symlink loop")):
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["profile", str(source), "--out", str(output)]), 2)


if __name__ == "__main__":
    unittest.main()
