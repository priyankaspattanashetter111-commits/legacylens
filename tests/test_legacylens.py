"""Comprehensive unit, security, and HTTP integration tests for LegacyLens."""
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import contract_meta
import custom_verifier
import legacylens
import report_builder


class CoreVerificationTests(unittest.TestCase):
    def test_contract_has_24_frozen_cases(self):
        cases, contract_hash = legacylens.load_contract()
        self.assertEqual(len(cases), 24)
        self.assertEqual(len(contract_hash), 64)
        ids = [c["id"] for c in cases]
        self.assertEqual(len(set(ids)), 24)
        for group in ("Everyday", "Rounding", "Validation", "Boundaries"):
            self.assertEqual(sum(1 for c in cases if c["group"] == group), 6)

    def test_three_bundled_scenarios_and_verdicts(self):
        float_run = legacylens.verify("float_rounding")
        modern_run = legacylens.verify("modern")
        val_run = legacylens.verify("validation")

        self.assertEqual(float_run["verdict"], "blocked")
        self.assertEqual(float_run["counts"], {
            "cases": 24, "matches": 22, "mismatches": 2, "exceptions": 8, "baseline_failures": 0
        })
        self.assertEqual(float_run["counterexample"]["id"], "ROU-01")
        self.assertEqual(float_run["counterexample"]["difference"], "0.01")
        self.assertEqual([c["id"] for c in float_run["counterexamples"]], ["ROU-01", "ROU-04"])

        self.assertEqual(modern_run["verdict"], "review_ready")
        self.assertEqual(modern_run["counts"]["matches"], 24)
        self.assertEqual(modern_run["counts"]["mismatches"], 0)
        self.assertIsNone(modern_run["counterexample"])

        self.assertEqual(val_run["verdict"], "blocked")
        self.assertEqual(val_run["counts"]["matches"], 23)
        self.assertEqual(val_run["counts"]["mismatches"], 1)
        self.assertEqual(val_run["counterexample"]["id"], "VAL-01")
        self.assertEqual(val_run["counterexample"]["baseline"]["error"], "ValueError")
        self.assertEqual(val_run["counterexample"]["candidate"], {"return": "0.00"})
        self.assertIn("Validation regression", val_run["counterexample"]["explanation"])

    def test_all_contract_rules_map_to_existing_cases(self):
        cases, _ = legacylens.load_contract()
        valid_ids = {c["id"] for c in cases}
        for rule in contract_meta.CONTRACT_RULES:
            self.assertTrue(rule["case_ids"])
            for cid in rule["case_ids"]:
                self.assertIn(cid, valid_ids)

    def test_baseline_instability_triggers_review_required(self):
        cases, _ = legacylens.load_contract()
        real_baseline = [c["expected"] for c in cases]
        flaky_repeat = list(real_baseline)
        flaky_repeat[0] = {"return": "999.99"}

        with mock.patch.object(
            legacylens,
            "execute",
            side_effect=[real_baseline, flaky_repeat, real_baseline],
        ):
            run = legacylens.verify("modern")

        self.assertEqual(run["verdict"], "review_required")
        self.assertEqual(run["counts"]["baseline_failures"], 1)
        self.assertIn("Baseline consistency failure", run["results"][0]["explanation"])

    def test_probe_edge_cases_and_validation(self):
        # Decimal rounding edge cases
        tie = legacylens.probe("float_rounding", "1.005", 1)
        self.assertFalse(tie["matches"])
        self.assertEqual(tie["baseline"], {"return": "1.01"})
        self.assertEqual(tie["candidate"], {"return": "1.00"})
        self.assertEqual(tie["difference"], "0.01")

        # Zero quantity validation mismatch
        zero_qty = legacylens.probe("validation", "12.00", 0)
        self.assertFalse(zero_qty["matches"])
        self.assertEqual(zero_qty["baseline"]["error"], "ValueError")
        self.assertEqual(zero_qty["candidate"], {"return": "0.00"})

        # Negative amount & non-finite values on safe refactor
        neg_amt = legacylens.probe("modern", "-5.00", 1)
        self.assertTrue(neg_amt["matches"])
        self.assertEqual(neg_amt["baseline"]["error"], "ValueError")

        nan_amt = legacylens.probe("modern", "NaN", 1)
        self.assertTrue(nan_amt["matches"])
        self.assertEqual(nan_amt["baseline"]["error"], "ValueError")

        inf_amt = legacylens.probe("modern", "Infinity", 1)
        self.assertTrue(inf_amt["matches"])
        self.assertEqual(inf_amt["baseline"]["error"], "ValueError")

        # Probe argument validation
        with self.assertRaises(ValueError):
            legacylens.probe("modern", "", 1)
        with self.assertRaises(ValueError):
            legacylens.probe("modern", "10.00", True)
        with self.assertRaises(ValueError):
            legacylens.probe("modern", "10.00", 2_000_000)


class EvidenceAndHistoryTests(unittest.TestCase):
    def test_malformed_evidence_rejected(self):
        for bad in (None, "str", {}, {"verdict": "blocked"}, {"verdict": "blocked", "run_id": "1", "candidate": {}, "results": "not-list", "counts": {}}):
            with self.assertRaises(ValueError):
                report_builder.validate_evidence(bad)

    def test_html_report_escapes_html_and_contains_fields(self):
        run = legacylens.verify("float_rounding")
        run["candidate"]["name"] = "Test <script>alert(1)</script>"
        html_out = report_builder.build_html_report(run)
        self.assertNotIn("<script>alert(1)</script>", html_out)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_out)
        self.assertIn(run["contract_hash"], html_out)
        self.assertIn("ROU-01", html_out)

    def test_corrupted_history_file_handled_gracefully(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_hist = Path(tmp) / "history.json"
            bad_hist.write_text("{not valid json!!!", encoding="utf-8")
            self.assertEqual(legacylens.load_history(bad_hist), [])

            bad_hist.write_text(json.dumps([{"invalid": True}, legacylens.verify("modern")]), encoding="utf-8")
            loaded = legacylens.load_history(bad_hist)
            self.assertEqual(len(loaded), 1)
            self.assertEqual(loaded[0]["verdict"], "review_ready")


class CustomVerifierSecurityAndExecutionTests(unittest.TestCase):
    def test_rejects_invalid_file_types_and_sizes(self):
        with self.assertRaises(ValueError):
            custom_verifier.validate_file_meta("script.txt", "def f(x): return x")
        with self.assertRaises(ValueError):
            custom_verifier.validate_file_meta("ok.py", "")
        with self.assertRaises(ValueError):
            custom_verifier.validate_file_meta("big.py", "x = 1\n" * 10000)

    def test_ast_blocks_unsafe_constructs(self):
        unsafe_snippets = [
            "import os\ndef f(x): return os.getcwd()",
            "from subprocess import run\ndef f(x): return x",
            "def f(x): return open('secret.txt').read()",
            "def f(x): return eval('1+1')",
            "def f(x): return exec('pass')",
            "def f(x): return __import__('os')",
            "def f(x): return getattr(x, '__class__')",
            "def f(x): return ().__class__.__bases__[0].__subclasses__()",
            "class Hack:\n    pass\ndef f(x): return x",
            "def f(x):\n    with x as y:\n        return y",
        ]
        for snippet in unsafe_snippets:
            with self.subTest(snippet=snippet):
                with self.assertRaises(ValueError):
                    custom_verifier.inspect_functions(snippet)

    def test_custom_verify_detects_regression_and_safe_refactor(self):
        base = (
            "from decimal import Decimal, ROUND_HALF_UP\n"
            "def calc(p, q):\n"
            "    return format((Decimal(p) * q).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP), '.2f')\n"
        )
        bad_cand = (
            "def calc(p, q):\n"
            "    return format(float(p) * q, '.2f')\n"
        )
        good_cand = (
            "from decimal import Decimal, ROUND_HALF_UP\n"
            "def calc(p: str, q: int) -> str:\n"
            "    cents = Decimal('0.01')\n"
            "    return format((Decimal(p) * q).quantize(cents, rounding=ROUND_HALF_UP), '.2f')\n"
        )
        cases = [
            {"id": "C-1", "label": "Tie", "args": ["1.005", 1]},
            {"id": "C-2", "label": "Normal", "args": ["2.50", 2]},
        ]
        blocked = custom_verifier.verify_custom(
            base, bad_cand, "calc", cases, "orig.py", "bad.py"
        )
        self.assertEqual(blocked["verdict"], "blocked")
        self.assertEqual(blocked["counts"]["mismatches"], 1)
        self.assertEqual(blocked["counterexample"]["id"], "C-1")

        passed = custom_verifier.verify_custom(
            base, good_cand, "calc", cases, "orig.py", "good.py"
        )
        self.assertEqual(passed["verdict"], "review_ready")
        self.assertEqual(passed["counts"]["matches"], 2)

        # Frozen contract remains untouched
        frozen_cases, _ = legacylens.load_contract()
        self.assertEqual(len(frozen_cases), 24)

    def test_custom_verify_exception_mismatch(self):
        base = "def check(x):\n    if x < 0:\n        raise ValueError('neg')\n    return x\n"
        cand = "def check(x):\n    if x < 0:\n        raise TypeError('neg')\n    return x\n"
        run = custom_verifier.verify_custom(
            base, cand, "check", [{"label": "Neg", "args": [-1]}]
        )
        self.assertEqual(run["verdict"], "blocked")
        self.assertIn("Exception mismatch", run["counterexample"]["explanation"])

    def test_custom_verify_enforces_timeout(self):
        base = "def spin(n):\n    return n\n"
        hang = "def spin(n):\n    while True:\n        pass\n"
        with mock.patch.object(custom_verifier, "EXECUTION_TIMEOUT_SECONDS", 1):
            with self.assertRaises(ValueError) as ctx:
                custom_verifier.verify_custom(base, hang, "spin", [{"args": [1]}])
        self.assertIn("timed out", str(ctx.exception).lower())


class HttpServerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp_dir = tempfile.TemporaryDirectory()
        cls.orig_history = legacylens.HISTORY_FILE
        legacylens.HISTORY_FILE = Path(cls.tmp_dir.name) / "test_history.json"
        cls.server = legacylens.ThreadingHTTPServer(("127.0.0.1", 0), legacylens.Handler)
        cls.port = cls.server.server_port
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        legacylens.HISTORY_FILE = cls.orig_history
        cls.tmp_dir.cleanup()

    def _get(self, path):
        with urlopen(self.base_url + path, timeout=5) as resp:
            return resp.status, resp.headers, resp.read().decode("utf-8")

    def _post(self, path, body, origin=None):
        headers = {"Content-Type": "application/json"}
        if origin is not None:
            headers["Origin"] = origin
        req = Request(
            self.base_url + path,
            data=json.dumps(body).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_static_assets_and_workspace(self):
        for route in ("/", "/app.js", "/style.css"):
            status, headers, _ = self._get(route)
            self.assertEqual(status, 200)
            self.assertIn("Content-Security-Policy", headers)

        status, _, body = self._get("/api/workspace")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(len(data["plans"]), 3)
        self.assertEqual(len(data["cases"]), 24)
        self.assertEqual(len(data["architecture"]), 8)

    def test_verify_history_report_explain_and_custom_flow(self):
        status, run = self._post("/api/verify", {"recipe": "float_rounding"})
        self.assertEqual(status, 200)
        self.assertEqual(run["verdict"], "blocked")
        run_id = run["run_id"]

        # Persisted in history & HTML report endpoint works
        status, _, hist_body = self._get("/api/history")
        self.assertEqual(status, 200)
        self.assertTrue(any(r["run_id"] == run_id for r in json.loads(hist_body)["runs"]))

        status, _, html_body = self._get(f"/api/report/{run_id}.html")
        self.assertEqual(status, 200)
        self.assertIn("LegacyLens Verification Evidence Report", html_body)

        # AI Explain without API key degrades gracefully and never alters verdict
        with mock.patch.dict(os.environ, {}, clear=True):
            status, notes = self._post("/api/explain", {"run": run})
        self.assertEqual(status, 200)
        self.assertFalse(notes["authoritative"])
        self.assertFalse(notes["ai_enabled"])

        # Custom inspect & verify via HTTP
        base = "def dbl(x):\n    return x * 2\n"
        cand = "def dbl(x: int) -> int:\n    return x + x\n"
        status, insp = self._post("/api/custom/inspect", {"baseline_source": base, "candidate_source": cand})
        self.assertEqual(status, 200)
        self.assertEqual(insp["compatible_functions"][0]["name"], "dbl")

        status, cus_run = self._post("/api/custom/verify", {
            "baseline_source": base,
            "candidate_source": cand,
            "function_name": "dbl",
            "cases": [{"args": [5], "label": "Five"}],
        })
        self.assertEqual(status, 200)
        self.assertEqual(cus_run["verdict"], "review_ready")

    def test_security_and_error_responses(self):
        # Cross-origin blocked with 403
        with self.assertRaises(HTTPError) as ctx:
            self._post("/api/verify", {"recipe": "modern"}, origin="http://evil.example")
        self.assertEqual(ctx.exception.code, 403)

        # Unknown route 404
        with self.assertRaises(HTTPError) as ctx:
            self._get("/api/does-not-exist")
        self.assertEqual(ctx.exception.code, 404)

        # Bad recipe 400
        with self.assertRaises(HTTPError) as ctx:
            self._post("/api/verify", {"recipe": "unknown_recipe"})
        self.assertEqual(ctx.exception.code, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)
