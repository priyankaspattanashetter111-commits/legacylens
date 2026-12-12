"""Run the LegacyLens local demonstration with Python 3.10+."""
import argparse
import ast
from datetime import datetime, timezone
import difflib
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import secrets
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse
from urllib.request import Request, urlopen
import webbrowser

from contract_meta import (
    CONTRACT_RULES,
    CONTRACT_VERSION,
    TOOL_VERSION,
    annotate_case_row,
)
from custom_verifier import (
    ISOLATION_SPEC,
    inspect_functions,
    verify_custom,
)
from report_builder import build_html_report, validate_evidence

ROOT = Path(__file__).resolve().parent
INVOICE = ROOT / "invoice"
HISTORY_FILE = ROOT / ".legacylens_history.json"
MAX_HISTORY_ENTRIES = 50

RECIPES = {
    "float_rounding": {
        "name": "Float optimization", "category": "Arithmetic",
        "summary": "Replace exact Decimal arithmetic with native floats.",
    },
    "modern": {
        "name": "Typed Decimal refactor", "category": "Maintainability",
        "summary": "Add type hints and extract the cent constant.",
    },
    "validation": {
        "name": "Relaxed quantity check", "category": "Validation",
        "summary": "Allow zero quantity through the input check.",
    },
}
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
    "/style.css": ("style.css", "text/css; charset=utf-8"),
}

ARCHITECTURE_SPEC = [
    {
        "id": "ui",
        "step": 1,
        "title": "Frontend Workbench",
        "module": "ui/index.html, ui/app.js, ui/style.css",
        "role": "Multi-view developer UI (Overview, Workbench, Results Explorer, Contract, Custom Verify, History, Architecture).",
        "inputs": "User actions, candidate selection, probe inputs, custom .py files",
        "outputs": "HTTP JSON requests to local server; interactive diffs and evidence exports",
        "boundary": "Strict CSP (default-src 'self'); no API keys or arbitrary execution in browser.",
    },
    {
        "id": "server",
        "step": 2,
        "title": "Python HTTP Server",
        "module": "legacylens.py (Handler, ThreadingHTTPServer)",
        "role": "Serves static UI assets, validates JSON payloads and Same-Origin headers, routes verification & AI planning APIs.",
        "inputs": "Local HTTP requests on 127.0.0.1",
        "outputs": "JSON responses, HTML evidence reports, 400/403/404/503 error envelopes",
        "boundary": "Binds localhost only; enforces Origin check and per-route payload size limits.",
    },
    {
        "id": "baseline",
        "step": 3,
        "title": "Baseline Execution (x2)",
        "module": "legacylens.py -> execute('legacy', cases) + invoice/worker.py",
        "role": "Runs legacy.py twice in fresh isolated Python subprocesses (-I -B) to verify deterministic reference stability.",
        "inputs": "24 frozen cases via stdin JSON",
        "outputs": "Two observation lists ({return} or {error, message})",
        "boundary": "Stripped child environment; 5s timeout; no planner credentials passed to child.",
    },
    {
        "id": "candidate",
        "step": 4,
        "title": "Candidate Execution",
        "module": "legacylens.py -> execute(recipe) / custom_verifier.py",
        "role": "Runs the proposed modification against identical inputs in its own isolated Python subprocess.",
        "inputs": "Same 24 frozen cases (or validated custom inputs)",
        "outputs": "Candidate observation list",
        "boundary": "Custom mode enforces AST pure-Python allowlist, temp cwd, restricted builtins, and OS memory/process limits.",
    },
    {
        "id": "contract",
        "step": 5,
        "title": "Test Contract",
        "module": "invoice/contract.json + contract_meta.py",
        "role": "Frozen 24-case behavioral specification across Everyday, Rounding, Validation, and Boundaries.",
        "inputs": "Immutable JSON test suite + SHA-256 content digest",
        "outputs": "Expected outputs/exceptions and rule-to-test traceability",
        "boundary": "Custom verification runs never modify or overwrite the frozen invoice contract.",
    },
    {
        "id": "compare",
        "step": 6,
        "title": "Result Comparison",
        "module": "legacylens.py -> verify() + contract_meta.py",
        "role": "Compares baseline run 1 == baseline run 2 == contract expected, then compares baseline == candidate per case.",
        "inputs": "Baseline, repeated baseline, candidate, and contract observations",
        "outputs": "Annotated row results, numeric diffs, exception counts, and counterexamples",
        "boundary": "Deterministic exact comparison of return values, exception types, and messages.",
    },
    {
        "id": "gate",
        "step": 7,
        "title": "Behavior Gate",
        "module": "legacylens.py -> verify() verdict policy",
        "role": "Authoritative deterministic gate deciding review_required, blocked, or review_ready.",
        "inputs": "baseline_failures and mismatches counts",
        "outputs": "Final authoritative verdict (AI never overrides the gate)",
        "boundary": "Any baseline instability -> review_required; any behavioral mismatch -> blocked.",
    },
    {
        "id": "evidence",
        "step": 8,
        "title": "Evidence Generation",
        "module": "report_builder.py + .legacylens_history.json",
        "role": "Produces cryptographic SHA-256 content fingerprints, JSON evidence, printable HTML reports, and persisted run history.",
        "inputs": "Complete verification run object",
        "outputs": "Downloadable JSON, self-contained HTML report, and persisted history log",
        "boundary": "SHA-256 hashes identify exact file/contract content; evidence reflects evaluated cases only.",
    },
]


def digest(data):
    return hashlib.sha256(data).hexdigest()


def load_contract():
    raw = (INVOICE / "contract.json").read_bytes()
    return json.loads(raw), digest(raw)


def source(module):
    return (INVOICE / f"{module}.py").read_text(encoding="utf-8")


def plan(recipe):
    if recipe not in RECIPES:
        raise ValueError("Choose a bundled candidate.")
    before = source("legacy")
    after = source(recipe)
    original = ast.parse(before)
    proposed = ast.parse(after)
    for tree in (original, proposed):
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
        if len(functions) != 1 or functions[0].name != "invoice":
            raise ValueError("Candidate must preserve the invoice entry point.")
        if [arg.arg for arg in functions[0].args.args] != ["amount", "quantity"]:
            raise ValueError("Candidate must preserve invoice arguments.")
    return {
        **RECIPES[recipe],
        "id": recipe,
        "baseline_hash": digest(before.encode()),
        "candidate_hash": digest(after.encode()),
        "baseline_source": before,
        "candidate_source": after,
        "diff": "".join(difflib.unified_diff(
            before.splitlines(keepends=True), after.splitlines(keepends=True),
            fromfile="a/invoice.py", tofile="b/invoice.py",
        )),
    }


def execute(module, cases):
    # Only checked-in modules run here. The child gets no planner credentials.
    environment = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
                   if key in os.environ}
    completed = subprocess.run(
        [sys.executable, "-I", "-B", str(INVOICE / "worker.py"), module],
        input=json.dumps(cases), cwd=INVOICE, env=environment,
        encoding="utf-8", capture_output=True, timeout=5, check=True,
    )
    observed = json.loads(completed.stdout)
    if not isinstance(observed, list) or len(observed) != len(cases):
        raise ValueError("Runner returned an incomplete observation set.")
    return observed


def verify(recipe):
    candidate = plan(recipe)
    cases, contract_hash = load_contract()
    baseline = execute("legacy", cases)
    repeated = execute("legacy", cases)
    proposed = execute(recipe, cases)
    rows = []
    for case, left, second, right in zip(cases, baseline, repeated, proposed, strict=True):
        baseline_ok = left == second == case["expected"]
        raw_row = {
            **case,
            "baseline": left,
            "candidate": right,
            "baseline_ok": baseline_ok,
            "matches": baseline_ok and left == right,
        }
        rows.append(annotate_case_row(raw_row))
    baseline_failures = sum(not row["baseline_ok"] for row in rows)
    mismatches = sum(row["baseline_ok"] and row["baseline"] != row["candidate"] for row in rows)
    exceptions = sum(row["has_exception"] for row in rows)
    verdict = "review_required" if baseline_failures else "blocked" if mismatches else "review_ready"
    counterexamples = [
        row for row in rows if row["baseline_ok"] and row["baseline"] != row["candidate"]
    ]
    return {
        "schema": 1,
        "mode": "bundled",
        "tool_version": TOOL_VERSION,
        "contract_version": CONTRACT_VERSION,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "verdict": verdict,
        "run_id": secrets.token_hex(4),
        "runtime": f"{platform.python_implementation()} {platform.python_version()}",
        "contract_hash": contract_hash,
        "candidate": candidate,
        "execution": {
            "isolation_mode": "bundled_subprocess",
            "baseline_replays": 2,
            "timeout_seconds": 5,
            "subprocess_flags": ["-I", "-B"],
        },
        "results": rows,
        "counts": {
            "cases": len(rows),
            "matches": sum(row["matches"] for row in rows),
            "mismatches": mismatches,
            "exceptions": exceptions,
            "baseline_failures": baseline_failures,
        },
        "counterexample": counterexamples[0] if counterexamples else None,
        "counterexamples": counterexamples,
    }


def probe(recipe, amount, quantity):
    plan(recipe)
    if not isinstance(amount, str) or not 1 <= len(amount) <= 40:
        raise ValueError("Enter an amount of 1 to 40 characters.")
    if type(quantity) is not int or abs(quantity) > 1_000_000:
        raise ValueError("Enter a whole quantity between -1000000 and 1000000.")
    cases = [{"amount": amount, "quantity": quantity}]
    before, = execute("legacy", cases)
    after, = execute(recipe, cases)
    annotated = annotate_case_row({
        "id": "PROBE",
        "label": "Exploratory probe",
        "amount": amount,
        "quantity": quantity,
        "baseline": before,
        "candidate": after,
        "baseline_ok": True,
        "matches": before == after,
    })
    return {
        "baseline": before,
        "candidate": after,
        "matches": before == after,
        "difference": annotated["difference"],
        "explanation": annotated["explanation"],
    }


def load_history(history_path=HISTORY_FILE):
    """Load persisted run history safely, ignoring malformed entries."""
    path = Path(history_path)
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, list):
            return []
        valid = []
        for item in raw:
            try:
                valid.append(validate_evidence(item))
            except ValueError:
                continue
        return valid[:MAX_HISTORY_ENTRIES]
    except (OSError, json.JSONDecodeError, ValueError):
        return []


def save_history_run(run, history_path=HISTORY_FILE):
    """Persist a verified run to the local JSON history file."""
    path = Path(history_path)
    runs = [item for item in load_history(path) if item.get("run_id") != run.get("run_id")]
    runs.insert(0, run)
    runs = runs[:MAX_HISTORY_ENTRIES]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(runs, indent=2), encoding="utf-8")
    tmp.replace(path)
    return runs


def clear_history(history_path=HISTORY_FILE):
    path = Path(history_path)
    if path.exists():
        path.unlink()


def find_history_run(run_id, history_path=HISTORY_FILE):
    for item in load_history(history_path):
        if item.get("run_id") == run_id:
            return item
    return None


def _gemini_configured():
    api_key = os.environ.get("GEMINI_API_KEY")
    model = os.environ.get("GEMINI_MODEL", "")
    return bool(api_key and re.fullmatch(r"gemini-[a-zA-Z0-9.-]+", model))


def gemini_plan(goal):
    api_key = os.environ.get("GEMINI_API_KEY")
    model = os.environ.get("GEMINI_MODEL", "")
    if not api_key or not re.fullmatch(r"gemini-[a-zA-Z0-9.-]+", model):
        raise ValueError("Set GEMINI_API_KEY and GEMINI_MODEL before starting the server.")
    if goal not in ("readability", "arithmetic", "validation"):
        raise ValueError("Select a modernization goal.")
    candidates = {key: value["summary"] for key, value in RECIPES.items()}
    signature = ast.unparse(ast.parse(source("legacy")).body[-1].args)
    prompt = (
        f"Select one bundled recipe for goal {goal!r}. "
        f"The legacy entry point is invoice({signature}). Available recipes: {candidates}. "
        "Return only a recipe ID. The application will independently run the behavior gate."
    )
    request = Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": {
                "type": "object", "properties": {"recipe": {"type": "string", "enum": list(RECIPES)}},
                "required": ["recipe"], "additionalProperties": False,
            }},
        }).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
    )
    try:
        with urlopen(request, timeout=15) as response:
            answer = json.load(response)["candidates"][0]["content"]["parts"][0]["text"]
        proposal = json.loads(answer)
        if not isinstance(proposal, dict) or set(proposal) != {"recipe"}:
            raise ValueError("Invalid planner response.")
        selected = plan(proposal["recipe"])
    except (OSError, KeyError, IndexError, TypeError, ValueError):
        raise ValueError("Gemini did not return a valid recipe. Choose a bundled recipe to continue.") from None
    return {"id": selected["id"], "model": model}


def deterministic_review_notes(run):
    """Build deterministic, non-AI review notes strictly from observed run data."""
    run = validate_evidence(run)
    cand = run["candidate"]
    counts = run["counts"]
    verdict = run["verdict"]
    counterexamples = run.get("counterexamples") or (
        [run["counterexample"]] if run.get("counterexample") else []
    )
    if verdict == "review_ready":
        summary = (
            f"All {counts['cases']} evaluated cases matched between baseline and candidate "
            f"({cand.get('name')})."
        )
        observed = "No behavioral mismatches or baseline disagreements were observed in the tested cases."
        risks = [
            "Passing the frozen cases proves equivalence only on tested inputs, not untested edge cases.",
            "Inspect the unified diff to verify code clarity, types, and maintainability.",
        ]
        questions = [
            "Are there production input shapes outside the 24 frozen cases that should be probed?",
            "Do type annotations match callers' runtime expectations?",
        ]
    elif verdict == "review_required":
        summary = f"Baseline instability detected in {counts.get('baseline_failures', 0)} case(s)."
        observed = "The original baseline disagreed with either a repeated execution or the frozen contract."
        risks = ["Candidate verification cannot be trusted until the reference baseline is stable."]
        questions = ["Why did the baseline execution differ from the frozen contract or repeat run?"]
    else:
        first = counterexamples[0] if counterexamples else {}
        summary = (
            f"Blocked: {counts.get('mismatches', 0)} of {counts.get('cases', 0)} case(s) "
            f"changed behavior in {cand.get('name')}."
        )
        observed = first.get("explanation") or "Observed output or exception differed from baseline."
        risks = [
            "Downstream consumers relying on exact baseline output or validation errors will break.",
        ]
        questions = [
            "Is the behavioral change intentional (requiring a contract update) or an unintended regression?",
            "Can exact Decimal arithmetic and validation guards be preserved while meeting the refactor goal?",
        ]
    return {
        "source": "deterministic_summary",
        "authoritative": False,
        "verdict_note": "Deterministic Behavior Gate remains authoritative.",
        "patch_summary": cand.get("summary") or cand.get("name"),
        "observed_findings": observed,
        "regression_explanation": summary,
        "potential_risks": risks,
        "suggested_tests": [
            "Probe boundary inputs near half-cent ties (e.g., 1.005, 2.675) and zero/negative quantities.",
        ],
        "review_questions": questions,
    }


def gemini_explain(run):
    """Request non-authoritative review insights from Gemini when configured, with deterministic fallback."""
    run = validate_evidence(run)
    fallback = deterministic_review_notes(run)
    if not _gemini_configured():
        return {
            **fallback,
            "ai_enabled": False,
            "model": None,
            "notice": "Gemini API is not configured (set GEMINI_API_KEY and GEMINI_MODEL). Showing deterministic review notes.",
        }

    api_key = os.environ["GEMINI_API_KEY"]
    model = os.environ["GEMINI_MODEL"]
    cand = run["candidate"]
    counterexamples = (run.get("counterexamples") or [])[:5]
    brief_ce = [
        {
            "id": ce.get("id"),
            "label": ce.get("label"),
            "baseline": ce.get("baseline"),
            "candidate": ce.get("candidate"),
            "explanation": ce.get("explanation"),
        }
        for ce in counterexamples
    ]
    prompt = (
        "You are assisting a software maintainer reviewing a code modernization verification run. "
        "Important rules: Do NOT alter or override the verdict. Clearly distinguish observed failures "
        "from potential risks. Do NOT invent test results.\n"
        f"Candidate: {cand.get('name')} | Verdict: {run['verdict']} | Counts: {run['counts']}\n"
        f"Diff:\n{cand.get('diff', '')[:3000]}\n"
        f"Observed counterexamples: {json.dumps(brief_ce)}\n"
        "Return JSON with keys: patch_summary, regression_explanation, potential_risks (array of strings), "
        "suggested_tests (array of strings), review_questions (array of strings)."
    )
    schema = {
        "type": "object",
        "properties": {
            "patch_summary": {"type": "string"},
            "regression_explanation": {"type": "string"},
            "potential_risks": {"type": "array", "items": {"type": "string"}},
            "suggested_tests": {"type": "array", "items": {"type": "string"}},
            "review_questions": {"type": "array", "items": {"type": "string"}},
        },
        "required": [
            "patch_summary",
            "regression_explanation",
            "potential_risks",
            "suggested_tests",
            "review_questions",
        ],
        "additionalProperties": False,
    }
    request = Request(
        f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
        data=json.dumps({
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseJsonSchema": schema},
        }).encode(),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
    )
    try:
        with urlopen(request, timeout=15) as response:
            answer = json.load(response)["candidates"][0]["content"]["parts"][0]["text"]
        parsed = json.loads(answer)
        return {
            "source": "gemini_suggestion",
            "ai_enabled": True,
            "model": model,
            "authoritative": False,
            "verdict_note": "AI Suggestion (non-authoritative). Deterministic Behavior Gate remains authoritative.",
            "observed_findings": fallback["observed_findings"],
            **parsed,
        }
    except (OSError, KeyError, IndexError, TypeError, ValueError):
        return {
            **fallback,
            "ai_enabled": False,
            "model": model,
            "notice": "Gemini suggestion request failed; showing deterministic review notes instead.",
        }


class Handler(BaseHTTPRequestHandler):
    def send(self, status, payload, content_type, allow_inline_style=False):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        csp = (
            "default-src 'none'; style-src 'unsafe-inline'; object-src 'none'; frame-ancestors 'none'"
            if allow_inline_style
            else "default-src 'self'; object-src 'none'; frame-ancestors 'none'"
        )
        self.send_header("Content-Security-Policy", csp)
        self.end_headers()
        self.wfile.write(payload)

    def respond(self, status, value):
        self.send(status, json.dumps(value).encode(), "application/json; charset=utf-8")

    def log_message(self, format, *args):
        pass

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ASSETS:
            filename, mime = ASSETS[path]
            self.send(200, (ROOT / "ui" / filename).read_bytes(), mime)
        elif path == "/api/workspace":
            cases, contract_hash = load_contract()
            self.respond(200, {
                "tool_version": TOOL_VERSION,
                "contract_version": CONTRACT_VERSION,
                "runtime": f"{platform.python_implementation()} {platform.python_version()}",
                "plans": [plan(recipe) for recipe in RECIPES],
                "cases": cases,
                "contract_hash": contract_hash,
                "contract_rules": CONTRACT_RULES,
                "gemini": _gemini_configured(),
                "history": load_history(),
                "custom_spec": ISOLATION_SPEC,
                "architecture": ARCHITECTURE_SPEC,
            })
        elif path == "/api/history":
            self.respond(200, {"runs": load_history()})
        elif path.startswith("/api/history/"):
            run_id = path.removeprefix("/api/history/")
            run = find_history_run(run_id)
            if not run:
                self.respond(404, {"error": "Run not found in history."})
                return
            self.respond(200, run)
        elif path.startswith("/api/report/") and path.endswith(".html"):
            run_id = path.removeprefix("/api/report/").removesuffix(".html")
            run = find_history_run(run_id)
            if not run:
                self.respond(404, {"error": "Report not found."})
                return
            html_doc = build_html_report(run).encode("utf-8")
            self.send(200, html_doc, "text/html; charset=utf-8", allow_inline_style=True)
        else:
            self.respond(404, {"error": "This page does not exist."})

    def do_POST(self):
        path = urlparse(self.path).path

        def handle_verify(data):
            run = verify(data["recipe"])
            save_history_run(run)
            return run

        def handle_custom_verify(data):
            run = verify_custom(
                baseline_source=data["baseline_source"],
                candidate_source=data["candidate_source"],
                function_name=data["function_name"],
                raw_cases=data["cases"],
                baseline_filename=data.get("baseline_filename"),
                candidate_filename=data.get("candidate_filename"),
                candidate_name=data.get("candidate_name"),
            )
            save_history_run(run)
            return run

        def handle_custom_inspect(data):
            base_src = data.get("baseline_source", "")
            cand_src = data.get("candidate_source", "")
            base_funcs = inspect_functions(base_src, label="Baseline")
            cand_funcs = inspect_functions(cand_src, label="Candidate")
            cand_map = {fn["name"]: fn for fn in cand_funcs}
            common = []
            for fn in base_funcs:
                other = cand_map.get(fn["name"])
                if other and other["min_args"] == fn["min_args"] and other["max_args"] == fn["max_args"]:
                    common.append(fn)
            return {
                "baseline_functions": base_funcs,
                "candidate_functions": cand_funcs,
                "compatible_functions": common,
            }

        def handle_clear_history(_data):
            clear_history()
            return {"cleared": True}

        def handle_report_html(data):
            html_doc = build_html_report(data["run"])
            return {"html": html_doc}

        routes = {
            "/api/verify": (4096, handle_verify),
            "/api/probe": (4096, lambda data: probe(data["recipe"], data["amount"], data["quantity"])),
            "/api/plan": (4096, lambda data: gemini_plan(data["goal"])),
            "/api/explain": (262144, lambda data: gemini_explain(data["run"])),
            "/api/custom/inspect": (131072, handle_custom_inspect),
            "/api/custom/verify": (262144, handle_custom_verify),
            "/api/history/clear": (1024, handle_clear_history),
            "/api/report": (262144, handle_report_html),
        }
        if path not in routes:
            self.respond(404, {"error": "This action does not exist."})
            return
        origin = self.headers.get("Origin")
        expected_origin = f"http://127.0.0.1:{self.server.server_port}"
        if origin and origin != expected_origin:
            self.respond(403, {"error": "Open the workbench from its local address."})
            return
        max_len, handler = routes[path]
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= max_len or self.headers.get_content_type() != "application/json":
                raise ValueError("Invalid JSON request size or content type.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object.")
            self.respond(200, handler(data))
        except subprocess.TimeoutExpired:
            self.respond(504, {"error": "Verification runner timed out."})
        except (ValueError, KeyError, TypeError) as error:
            self.respond(400, {"error": str(error)})
        except (OSError, subprocess.SubprocessError):
            self.respond(503, {"error": "Runner failed. Check the terminal and retry."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    options = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", options.port), Handler) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"LegacyLens is ready at {url} (Ctrl+C to stop)", flush=True)
        if not options.no_browser:
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
