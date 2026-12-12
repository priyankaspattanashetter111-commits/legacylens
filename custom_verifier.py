"""Safe custom Python verification workflow with AST subset validation and isolated execution."""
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
import tempfile
from datetime import datetime, timezone

from contract_meta import TOOL_VERSION, annotate_case_row
from custom_worker import ALLOWED_MODULES

ROOT = Path(__file__).resolve().parent
CUSTOM_WORKER = ROOT / "custom_worker.py"

MAX_SOURCE_BYTES = 32 * 1024
MAX_CASES = 25
EXECUTION_TIMEOUT_SECONDS = 3

FORBIDDEN_NAMES = frozenset({
    "__import__",
    "breakpoint",
    "compile",
    "ctypes",
    "delattr",
    "dir",
    "eval",
    "exec",
    "exit",
    "getattr",
    "globals",
    "hasattr",
    "help",
    "input",
    "locals",
    "memoryview",
    "object",
    "open",
    "os",
    "pathlib",
    "quit",
    "setattr",
    "shutil",
    "socket",
    "subprocess",
    "sys",
    "vars",
})

FORBIDDEN_METHODS = frozenset({
    "format_map",
})

FORBIDDEN_AST_NODES = (
    ast.AsyncFor,
    ast.AsyncFunctionDef,
    ast.AsyncWith,
    ast.Await,
    ast.ClassDef,
    ast.Global,
    ast.Nonlocal,
    ast.With,
)

ISOLATION_SPEC = {
    "mode": "restricted_subset_subprocess",
    "summary": (
        "Static AST pure-Python allowlist + isolated Python subprocess (-I -B), "
        "stripped environment, empty temp working directory, 3s timeout, restricted builtins, "
        "and OS process/memory limit (Win32 Job Object / POSIX rlimit)."
    ),
    "limits": {
        "max_source_bytes": MAX_SOURCE_BYTES,
        "max_cases": MAX_CASES,
        "timeout_seconds": EXECUTION_TIMEOUT_SECONDS,
        "memory_limit_mb": 128,
        "allowed_modules": sorted(ALLOWED_MODULES),
    },
    "limitations": (
        "Not a kernel-level container or AppContainer sandbox; intended for pure-Python "
        "functions in semi-trusted modernization workflows, not adversarial untrusted code."
    ),
}


def _sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def validate_file_meta(filename, source_text, label="Source"):
    if filename is not None:
        if not isinstance(filename, str) or not filename.strip():
            raise ValueError(f"{label} filename is invalid.")
        if not filename.strip().lower().endswith(".py"):
            raise ValueError(f"{label} file must have a .py extension.")
    if not isinstance(source_text, str) or not source_text.strip():
        raise ValueError(f"{label} Python code cannot be empty.")
    encoded = source_text.encode("utf-8", errors="strict")
    if len(encoded) > MAX_SOURCE_BYTES:
        raise ValueError(f"{label} exceeds the {MAX_SOURCE_BYTES // 1024} KB size limit.")
    return source_text


def validate_ast_subset(source_text, label="Source"):
    """Parse source_text and enforce the documented pure-Python safe subset."""
    try:
        tree = ast.parse(source_text)
    except SyntaxError as err:
        raise ValueError(f"{label} syntax error at line {err.lineno}: {err.msg}") from None

    for node in ast.walk(tree):
        if isinstance(node, FORBIDDEN_AST_NODES):
            raise ValueError(
                f"{label} uses unsupported construct '{type(node).__name__}'. "
                "Only synchronous top-level pure functions are supported."
            )
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top not in ALLOWED_MODULES:
                    raise ValueError(
                        f"{label} imports disallowed module '{alias.name}'. "
                        f"Allowed modules: {', '.join(sorted(ALLOWED_MODULES))}."
                    )
        elif isinstance(node, ast.ImportFrom):
            if node.level != 0 or not node.module:
                raise ValueError(f"{label} relative imports are not permitted.")
            top = node.module.split(".")[0]
            if top not in ALLOWED_MODULES:
                raise ValueError(
                    f"{label} imports from disallowed module '{node.module}'. "
                    f"Allowed modules: {', '.join(sorted(ALLOWED_MODULES))}."
                )
            for alias in node.names:
                if alias.name == "*" or alias.name.startswith("_"):
                    raise ValueError(f"{label} wildcard or private imports are not permitted.")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr in FORBIDDEN_METHODS:
                raise ValueError(
                    f"{label} accesses restricted attribute '{node.attr}'."
                )
        elif isinstance(node, ast.Name):
            if node.id.startswith("__") or node.id in FORBIDDEN_NAMES:
                raise ValueError(
                    f"{label} references restricted identifier '{node.id}'."
                )
    return tree


def inspect_functions(source_text, label="Source"):
    """Validate AST subset and return metadata for top-level functions."""
    tree = validate_ast_subset(source_text, label=label)
    functions = []
    for node in tree.body:
        if isinstance(node, ast.FunctionDef):
            if node.name.startswith("_"):
                continue
            if node.args.vararg or node.args.kwarg or node.args.kwonlyargs:
                raise ValueError(
                    f"{label} function '{node.name}' uses *args, **kwargs, or keyword-only "
                    "parameters, which are not supported in the custom verifier."
                )
            params = [arg.arg for arg in node.args.args]
            defaults_count = len(node.args.defaults)
            functions.append({
                "name": node.name,
                "params": params,
                "min_args": len(params) - defaults_count,
                "max_args": len(params),
                "lineno": node.lineno,
            })
    if not functions:
        raise ValueError(f"{label} must define at least one public top-level function.")
    return functions


def parse_custom_cases(raw_cases, min_args, max_args):
    """Validate and normalize custom test cases."""
    if not isinstance(raw_cases, list) or not raw_cases:
        raise ValueError("Provide at least one test case.")
    if len(raw_cases) > MAX_CASES:
        raise ValueError(f"Custom verification supports at most {MAX_CASES} test cases per run.")

    normalized = []
    for idx, item in enumerate(raw_cases, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"Test case #{idx} must be a JSON object.")
        args = item.get("args")
        if not isinstance(args, list):
            raise ValueError(f"Test case #{idx} must contain an 'args' list.")
        if not (min_args <= len(args) <= max_args):
            raise ValueError(
                f"Test case #{idx} passes {len(args)} argument(s), expected "
                f"between {min_args} and {max_args}."
            )
        label = str(item.get("label") or f"Custom case #{idx}").strip()[:80]
        case_id = str(item.get("id") or f"CUS-{idx:02d}").strip()[:20]
        normalized.append({
            "id": case_id,
            "group": "Custom",
            "label": label,
            "args": args,
            "inputs": {f"arg{i + 1}": v for i, v in enumerate(args)},
        })
    return normalized


def _run_isolated(source_text, func_name, cases):
    """Execute validated source in an isolated subprocess with empty temp cwd."""
    environment = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
        if key in os.environ
    }
    payload = json.dumps({
        "source": source_text,
        "function": func_name,
        "cases": cases,
    })
    with tempfile.TemporaryDirectory(prefix="legacylens_custom_") as tmp_dir:
        try:
            completed = subprocess.run(
                [sys.executable, "-I", "-B", str(CUSTOM_WORKER)],
                input=payload,
                cwd=tmp_dir,
                env=environment,
                encoding="utf-8",
                capture_output=True,
                timeout=EXECUTION_TIMEOUT_SECONDS,
                check=True,
            )
        except subprocess.TimeoutExpired:
            raise ValueError(
                f"Custom execution timed out after {EXECUTION_TIMEOUT_SECONDS}s."
            ) from None
        except subprocess.CalledProcessError as err:
            detail = (err.stderr or "").strip().splitlines()
            reason = detail[-1] if detail else "Isolated runner failed."
            raise ValueError(f"Custom runner error: {reason}") from None

    observed = json.loads(completed.stdout)
    if not isinstance(observed, list) or len(observed) != len(cases):
        raise ValueError("Custom runner returned an incomplete observation set.")
    return observed


def verify_custom(
    baseline_source,
    candidate_source,
    function_name,
    raw_cases,
    baseline_filename=None,
    candidate_filename=None,
    candidate_name=None,
):
    """Validate and compare two custom Python files in isolated subprocesses."""
    baseline_source = validate_file_meta(baseline_filename, baseline_source, label="Baseline")
    candidate_source = validate_file_meta(candidate_filename, candidate_source, label="Candidate")

    base_funcs = {f["name"]: f for f in inspect_functions(baseline_source, label="Baseline")}
    cand_funcs = {f["name"]: f for f in inspect_functions(candidate_source, label="Candidate")}

    if not function_name or function_name not in base_funcs:
        raise ValueError(f"Function '{function_name}' was not found in the baseline file.")
    if function_name not in cand_funcs:
        raise ValueError(f"Function '{function_name}' was not found in the candidate file.")

    base_fn = base_funcs[function_name]
    cand_fn = cand_funcs[function_name]
    if base_fn["max_args"] != cand_fn["max_args"] or base_fn["min_args"] != cand_fn["min_args"]:
        raise ValueError(
            f"Function '{function_name}' parameter signature changed incompatibly "
            f"(baseline expects {base_fn['min_args']}..{base_fn['max_args']} args, "
            f"candidate expects {cand_fn['min_args']}..{cand_fn['max_args']} args)."
        )

    cases = parse_custom_cases(raw_cases, base_fn["min_args"], base_fn["max_args"])

    baseline_run1 = _run_isolated(baseline_source, function_name, cases)
    baseline_run2 = _run_isolated(baseline_source, function_name, cases)
    candidate_run = _run_isolated(candidate_source, function_name, cases)

    rows = []
    for case, left, second, right in zip(cases, baseline_run1, baseline_run2, candidate_run, strict=True):
        baseline_ok = left == second
        matches = baseline_ok and left == right
        raw_row = {
            **case,
            "inputs": dict(zip(base_fn["params"], case["args"])) if len(case["args"]) == len(base_fn["params"]) else case["inputs"],
            "baseline": left,
            "candidate": right,
            "baseline_ok": baseline_ok,
            "matches": matches,
        }
        rows.append(annotate_case_row(raw_row))

    baseline_failures = sum(not r["baseline_ok"] for r in rows)
    mismatches = sum(r["baseline_ok"] and not r["matches"] for r in rows)
    exceptions = sum(r["has_exception"] for r in rows)
    verdict = "review_required" if baseline_failures else "blocked" if mismatches else "review_ready"

    base_file_label = baseline_filename or "original.py"
    cand_file_label = candidate_filename or "modified.py"
    diff_text = "".join(difflib.unified_diff(
        baseline_source.splitlines(keepends=True),
        candidate_source.splitlines(keepends=True),
        fromfile=f"a/{base_file_label}",
        tofile=f"b/{cand_file_label}",
    ))
    contract_payload = json.dumps(cases, sort_keys=True).encode("utf-8")
    counterexamples = [r for r in rows if r["baseline_ok"] and not r["matches"]]

    return {
        "schema": 2,
        "mode": "custom",
        "tool_version": TOOL_VERSION,
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "verdict": verdict,
        "run_id": secrets.token_hex(4),
        "runtime": f"{platform.python_implementation()} {platform.python_version()}",
        "contract_hash": hashlib.sha256(contract_payload).hexdigest(),
        "candidate": {
            "id": f"custom:{function_name}",
            "name": (candidate_name or f"Custom: {function_name}()").strip()[:80],
            "category": "Custom Python",
            "summary": f"Isolated comparison of {function_name}({', '.join(base_fn['params'])})",
            "function": function_name,
            "baseline_filename": base_file_label,
            "candidate_filename": cand_file_label,
            "baseline_hash": _sha256_text(baseline_source),
            "candidate_hash": _sha256_text(candidate_source),
            "diff": diff_text,
        },
        "execution": {
            "isolation_mode": ISOLATION_SPEC["mode"],
            "baseline_replays": 2,
            "timeout_seconds": EXECUTION_TIMEOUT_SECONDS,
            "memory_limit_mb": 128,
            "subprocess_flags": ["-I", "-B"],
        },
        "results": rows,
        "counts": {
            "cases": len(rows),
            "matches": sum(r["matches"] for r in rows),
            "mismatches": mismatches,
            "exceptions": exceptions,
            "baseline_failures": baseline_failures,
        },
        "counterexample": counterexamples[0] if counterexamples else None,
        "counterexamples": counterexamples,
    }
