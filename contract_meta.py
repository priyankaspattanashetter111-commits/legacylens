"""Contract rules, annotations, and deterministic explanations for LegacyLens."""
from decimal import Decimal, InvalidOperation

TOOL_VERSION = "2.0.0"
CONTRACT_VERSION = "1.0.0"

CONTRACT_RULES = [
    {
        "id": "RULE-INP-01",
        "category": "Input Parsing",
        "title": "Decimal string parsing and syntax validation",
        "requirement": (
            "Parse amount via Decimal(amount), accepting numeric strings with optional "
            "whitespace, leading zeros, or scientific notation, and raising "
            "InvalidOperation on malformed non-numeric text."
        ),
        "constraint": "amount: Decimal-parsable string",
        "exception_policy": "Raises decimal.InvalidOperation on ConversionSyntax.",
        "case_ids": ["EVE-06", "BOU-02", "BOU-03", "BOU-05"],
    },
    {
        "id": "RULE-INP-02",
        "category": "Input Constraints",
        "title": "Finite non-negative amount check",
        "requirement": (
            "Reject NaN, Infinity, and negative amounts with ValueError. "
            "Signed zero (-0.00) is non-negative in Decimal and remains accepted."
        ),
        "constraint": "value.is_finite() and value >= 0",
        "exception_policy": 'Raises ValueError("amount must be finite and non-negative").',
        "case_ids": ["EVE-03", "VAL-05", "VAL-06", "BOU-01", "BOU-04"],
    },
    {
        "id": "RULE-INP-03",
        "category": "Input Constraints",
        "title": "Strict positive integer quantity check",
        "requirement": (
            "Require quantity to have exact type int (excluding bool and str) and "
            "a value of at least 1."
        ),
        "constraint": "type(quantity) is int and quantity >= 1",
        "exception_policy": 'Raises ValueError("quantity must be a positive integer").',
        "case_ids": ["VAL-01", "VAL-02", "VAL-03", "VAL-04"],
    },
    {
        "id": "RULE-ARI-01",
        "category": "Arithmetic & Rounding",
        "title": "Exact Decimal multiplication with half-up cent rounding",
        "requirement": (
            "Multiply amount by quantity in base-10 Decimal and quantize to 0.01 "
            "using ROUND_HALF_UP so exact half-cent ties (.xx5) round away from zero."
        ),
        "constraint": "(value * quantity).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)",
        "exception_policy": "No arithmetic loss from binary floating-point representation.",
        "case_ids": ["ROU-01", "ROU-02", "ROU-03", "ROU-04", "ROU-05", "ROU-06", "BOU-06"],
    },
    {
        "id": "RULE-OUT-01",
        "category": "Output Format",
        "title": "Two-decimal fixed-point string representation",
        "requirement": (
            "Format the quantized subtotal as a string with exactly two fractional digits."
        ),
        "constraint": 'format(quantized, ".2f") -> str',
        "exception_policy": "Preserves trailing zeros (e.g., 84.00, 0.00) and signed zero (-0.00).",
        "case_ids": ["EVE-01", "EVE-02", "EVE-03", "EVE-04", "EVE-05", "BOU-04"],
    },
]

_CASE_RULE_MAP = {}
for _rule in CONTRACT_RULES:
    for _cid in _rule["case_ids"]:
        _CASE_RULE_MAP.setdefault(_cid, []).append(_rule["id"])


def observation_kind(obs):
    if not isinstance(obs, dict):
        return "unknown"
    return "exception" if "error" in obs else "return"


def observation_summary(obs):
    if not isinstance(obs, dict):
        return str(obs)
    if "error" in obs:
        msg = obs.get("message", "")
        return f"{obs['error']}: {msg}" if msg else str(obs["error"])
    val = obs.get("return")
    return repr(val) if not isinstance(val, str) else val


def numeric_difference(left_obs, right_obs):
    """Return absolute Decimal difference if both observations returned decimal strings."""
    if not (isinstance(left_obs, dict) and isinstance(right_obs, dict)):
        return None
    if "return" not in left_obs or "return" not in right_obs:
        return None
    left_val, right_val = left_obs["return"], right_obs["return"]
    if not isinstance(left_val, (str, int, float)) or not isinstance(right_val, (str, int, float)):
        return None
    if isinstance(left_val, bool) or isinstance(right_val, bool):
        return None
    try:
        diff = abs(Decimal(str(left_val)) - Decimal(str(right_val)))
        return str(diff)
    except (InvalidOperation, ValueError):
        return None


def explain_case_result(case_id, label, baseline, candidate, baseline_ok, expected=None):
    """Generate a clear, non-technical explanation for a verification case row."""
    if not baseline_ok:
        exp_txt = observation_summary(expected) if expected is not None else "expected contract output"
        base_txt = observation_summary(baseline)
        return (
            f"Baseline consistency failure: the original implementation returned {base_txt}, "
            f"which disagreed with either a repeated baseline run or the contract ({exp_txt})."
        )

    base_kind = observation_kind(baseline)
    cand_kind = observation_kind(candidate)
    if baseline == candidate:
        if base_kind == "exception":
            return (
                f"Matched: both versions rejected the invalid input with "
                f"{baseline.get('error')} ({baseline.get('message', '')})."
            )
        return (
            f"Matched: both versions produced the exact same output ({observation_summary(baseline)}) "
            f"for {label.lower()}."
        )

    if base_kind == "exception" and cand_kind == "return":
        return (
            f"Validation regression detected: the original code rejected this input with "
            f"{baseline.get('error')} (\"{baseline.get('message', '')}\"), but the candidate "
            f"accepted it and returned {observation_summary(candidate)}."
        )
    if base_kind == "return" and cand_kind == "exception":
        return (
            f"Unexpected failure detected: the original code returned {observation_summary(baseline)}, "
            f"but the candidate raised {candidate.get('error')} (\"{candidate.get('message', '')}\")."
        )
    if base_kind == "exception" and cand_kind == "exception":
        return (
            f"Exception mismatch: the original code raised {observation_summary(baseline)}, "
            f"whereas the candidate raised {observation_summary(candidate)}."
        )

    diff = numeric_difference(baseline, candidate)
    if diff is not None and diff != "0":
        return (
            f"Behavioral regression detected: the original code returned {observation_summary(baseline)}, "
            f"while the candidate returned {observation_summary(candidate)} (a difference of {diff})."
        )
    return (
        f"Output mismatch: the original code returned {observation_summary(baseline)}, "
        f"while the candidate returned {observation_summary(candidate)}."
    )


def annotate_case_row(row):
    """Add plain-English explanation, status category, difference, and rule IDs to a row."""
    case_id = row.get("id", "")
    baseline = row.get("baseline", {})
    candidate = row.get("candidate", {})
    baseline_ok = bool(row.get("baseline_ok", True))
    matches = bool(row.get("matches", False))
    has_exception = observation_kind(baseline) == "exception" or observation_kind(candidate) == "exception"
    status = "baseline_error" if not baseline_ok else "match" if matches else "mismatch"
    diff = None if matches else numeric_difference(baseline, candidate)
    explanation = explain_case_result(
        case_id=case_id,
        label=row.get("label", case_id or "case"),
        baseline=baseline,
        candidate=candidate,
        baseline_ok=baseline_ok,
        expected=row.get("expected"),
    )
    return {
        **row,
        "status": status,
        "has_exception": has_exception,
        "difference": diff,
        "rule_ids": _CASE_RULE_MAP.get(case_id, []),
        "explanation": explanation,
    }
