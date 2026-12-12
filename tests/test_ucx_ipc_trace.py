"""Offline regressions for the UCX CUDA IPC trace reader."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ANALYZER = Path(__file__).resolve().parents[1] / "experiments/ucx-cuda-ipc/analyze_trace.py"
EXPORT = ("1 export result=0 address=0x1100 context=sender device=2 handle=aa11\n"
          "  exported_range base=0x1100 size=128 buffer_id=7\n")
NEXT = ("2 export result=0 address=0x1000 context=sender device=2 handle=bb22\n"
        "  exported_range base=0x1000 size=512 buffer_id=8\n")
OPEN = "1 open result=0 address=0x8000 context=reader device=0 handle=aa11\n"
ERROR = "2 open result=208 address=0x0 context=reader device=0 caller=example+0x1 handle=bb22\n"
CLOSE = "3 close result=0 address=0x8000 context=reader device=0 handle=\n"
RETRY = "4 open result=0 address=0x9000 context=reader device=0 handle=bb22\n"


class IpcTraceTests(unittest.TestCase):
    def analyze(self, events, exports=EXPORT + NEXT, extra="", invalid=False):
        with tempfile.TemporaryDirectory() as tmp:
            for i, content in enumerate((events, exports, extra)):
                if content:
                    (Path(tmp) / f"ipc-{i}.log").write_text(content)
            run = subprocess.run([sys.executable, "-B", ANALYZER, tmp], text=True, capture_output=True)
            if invalid:
                self.assertNotEqual(run.returncode, 0)
                self.assertFalse(run.stdout)
                return
            self.assertEqual(run.returncode, 0, run.stderr)
            for raw in (tmp, "aa11", "bb22", "0x8000", "example+0x1"):
                self.assertNotIn(raw, run.stdout)
            return json.loads(run.stdout)

    def test_success_and_unrecovered_failure_are_distinct(self):
        self.assertEqual(self.analyze(OPEN + CLOSE)["failures"], 0)
        result = self.analyze(OPEN + ERROR + CLOSE)
        self.assertEqual(result["failures"], 1)
        self.assertFalse(result["all_recovered"])
        self.assertIsNone(result["trace"][0]["retry_sequence"])

    def test_exporter_ranges_are_half_open(self):
        for size, overlap in ((512, True), (256, False)):
            with self.subTest(size=size):
                result = self.analyze(OPEN + ERROR + CLOSE + RETRY,
                                      EXPORT + NEXT.replace("512", str(size)))
                self.assertTrue(result["all_recovered"])
                self.assertEqual(result["trace"][0]["closed"], [
                    dict(overlap=overlap, starts_below=True, different_buffer=True, different_handle=True)
                ])

    def test_close_must_release_the_original_mapping(self):
        for close in (CLOSE.replace("result=0", "result=1"), CLOSE.replace("reader", "other"),
                      CLOSE.replace("device=0", "device=1"), CLOSE.replace("0x8000", "0xa000")):
            with self.subTest(close=close):
                result = self.analyze(OPEN + ERROR + close + RETRY)
                self.assertEqual(result["trace"][0]["closed"], [])

    def test_unrelated_next_attempts_are_not_retries(self):
        for attempt in (RETRY.replace("reader", "other"), RETRY.replace("device=0", "device=2"),
                        RETRY.replace("bb22", "cc33")):
            with self.subTest(attempt=attempt):
                result = self.analyze(OPEN + ERROR + attempt, extra=RETRY)
                self.assertFalse(result["all_recovered"])

    def test_duplicate_and_missing_export_evidence_is_unknown(self):
        for exporter, extra in ((EXPORT, ""), (EXPORT, NEXT), (EXPORT + NEXT, NEXT),
                                (EXPORT + NEXT.replace("size=512", "size=0"), "")):
            with self.subTest(exporter=exporter, extra=extra):
                result = self.analyze(OPEN + ERROR + CLOSE + RETRY, exporter, extra)
                self.assertEqual(result["trace"][0]["closed"], [{"overlap": None}])

    def test_second_exporter_without_range_still_makes_ownership_ambiguous(self):
        for record in (EXPORT, NEXT):
            incomplete = record.splitlines(keepends=True)[0]
            for first, second in ((incomplete, EXPORT + NEXT), (EXPORT + NEXT, incomplete)):
                with self.subTest(first=first, second=second):
                    result = self.analyze(OPEN + ERROR + CLOSE + RETRY, first, second)
                    self.assertTrue(result["all_recovered"])
                    self.assertEqual(result["trace"][0]["closed"], [{"overlap": None}])

    def test_repeated_failures_and_same_handle(self):
        err = ERROR.replace("bb22", "aa11")
        events = OPEN + err + err.replace("2 open", "3 open") + RETRY.replace("bb22", "aa11")
        result = self.analyze(events)
        self.assertEqual(result["same_handle_reimports"], 2)
        self.assertEqual([row["recovered"] for row in result["trace"]], [False, True])
        self.assertFalse(result["all_recovered"])

    def test_no_trace_and_malformed_records(self):
        for events in ("", "MAP example\n", OPEN + OPEN, "1 open missing result\n",
                       OPEN + "  exported_range base=0x100 size=42 buffer_id=1\n"):
            with self.subTest(events=events):
                self.analyze(events, invalid=True)
