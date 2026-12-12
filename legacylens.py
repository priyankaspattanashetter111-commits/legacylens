"""Run the LegacyLens local demonstration with Python 3.10+."""
import argparse
import ast
import difflib
import hashlib
import json
import os
from pathlib import Path
import platform
import secrets
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.request import Request, urlopen
import re
import webbrowser

ROOT = Path(__file__).resolve().parent
INVOICE = ROOT / "invoice"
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
        rows.append({**case, "baseline": left, "candidate": right,
                     "baseline_ok": baseline_ok, "matches": baseline_ok and left == right})
    baseline_failures = sum(not row["baseline_ok"] for row in rows)
    mismatches = sum(row["baseline_ok"] and row["baseline"] != row["candidate"] for row in rows)
    verdict = "review_required" if baseline_failures else "blocked" if mismatches else "review_ready"
    return {
        "schema": 1, "verdict": verdict, "run_id": secrets.token_hex(4),
        "runtime": f"{platform.python_implementation()} {platform.python_version()}",
        "contract_hash": contract_hash, "candidate": candidate, "results": rows,
        "counts": {"cases": len(rows), "matches": sum(row["matches"] for row in rows),
                   "mismatches": mismatches, "baseline_failures": baseline_failures},
        "counterexample": next((row for row in rows if row["baseline_ok"] and
                               row["baseline"] != row["candidate"]), None),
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
    return {"baseline": before, "candidate": after, "matches": before == after}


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


class Handler(BaseHTTPRequestHandler):
    def send(self, status, payload, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; object-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def respond(self, status, value):
        self.send(status, json.dumps(value).encode(), "application/json; charset=utf-8")

    def do_GET(self):
        if self.path in ASSETS:
            filename, mime = ASSETS[self.path]
            self.send(200, (ROOT / "ui" / filename).read_bytes(), mime)
        elif self.path == "/api/workspace":
            cases, contract_hash = load_contract()
            self.respond(200, {"plans": [plan(recipe) for recipe in RECIPES],
                               "cases": cases, "contract_hash": contract_hash,
                               "gemini": bool(os.environ.get("GEMINI_API_KEY") and
                                              os.environ.get("GEMINI_MODEL"))})
        else:
            self.respond(404, {"error": "This page does not exist."})

    def do_POST(self):
        routes = {
            "/api/verify": lambda data: verify(data["recipe"]),
            "/api/probe": lambda data: probe(data["recipe"], data["amount"], data["quantity"]),
            "/api/plan": lambda data: gemini_plan(data["goal"]),
        }
        if self.path not in routes:
            self.respond(404, {"error": "This action does not exist."})
            return
        origin = self.headers.get("Origin")
        expected_origin = f"http://127.0.0.1:{self.server.server_port}"
        if origin and origin != expected_origin:
            self.respond(403, {"error": "Open the workbench from its local address."})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096 or self.headers.get_content_type() != "application/json":
                raise ValueError("Expected a small JSON object.")
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError("Expected a JSON object.")
            self.respond(200, routes[self.path](data))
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
