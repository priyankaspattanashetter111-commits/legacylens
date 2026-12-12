"""Evidence normalization and standalone printable HTML report generation."""
import html
import json


REQUIRED_RUN_KEYS = {"verdict", "run_id", "candidate", "results", "counts"}


def validate_evidence(payload):
    """Validate that a parsed evidence object has the required structure."""
    if not isinstance(payload, dict):
        raise ValueError("Evidence payload must be a JSON object.")
    missing = sorted(REQUIRED_RUN_KEYS - set(payload))
    if missing:
        raise ValueError(f"Malformed evidence: missing required keys {', '.join(missing)}.")
    if not isinstance(payload["results"], list):
        raise ValueError("Malformed evidence: 'results' must be a list.")
    if not isinstance(payload["counts"], dict) or "cases" not in payload["counts"]:
        raise ValueError("Malformed evidence: 'counts' must contain 'cases'.")
    if not isinstance(payload["candidate"], dict) or "name" not in payload["candidate"]:
        raise ValueError("Malformed evidence: 'candidate' must contain 'name'.")
    return payload


def _fmt_obs(obs):
    if not isinstance(obs, dict):
        return str(obs)
    if "error" in obs:
        msg = obs.get("message", "")
        return f"{obs['error']}: {msg}" if msg else str(obs["error"])
    val = obs.get("return")
    return val if isinstance(val, str) else json.dumps(val)


def _fmt_inputs(row):
    if "inputs" in row and isinstance(row["inputs"], dict):
        return ", ".join(f"{k}={json.dumps(v)}" for k, v in row["inputs"].items())
    return f'amount={json.dumps(row.get("amount"))}, quantity={json.dumps(row.get("quantity"))}'


def build_html_report(run):
    """Render a self-contained, printable HTML verification evidence report."""
    run = validate_evidence(run)
    cand = run["candidate"]
    counts = run["counts"]
    verdict = run.get("verdict", "unknown")
    verdict_labels = {
        "review_ready": ("Ready for Review", "verdict-good"),
        "blocked": ("Patch Blocked", "verdict-bad"),
        "review_required": ("Baseline Needs Review", "verdict-warn"),
    }
    verdict_text, verdict_cls = verdict_labels.get(verdict, (verdict, "verdict-warn"))

    esc = html.escape
    counterexamples = run.get("counterexamples") or (
        [run["counterexample"]] if run.get("counterexample") else []
    )

    ce_html = ""
    if counterexamples:
        items = []
        for ce in counterexamples:
            diff_note = f"<p><strong>Difference:</strong> <code>{esc(str(ce['difference']))}</code></p>" if ce.get("difference") else ""
            items.append(
                f"<div class='ce-card'>"
                f"<h4>{esc(str(ce.get('id', '')))} &mdash; {esc(str(ce.get('label', 'Case')))}</h4>"
                f"<p><strong>Inputs:</strong> <code>{esc(_fmt_inputs(ce))}</code></p>"
                f"<div class='ce-grid'>"
                f"<div><span>Baseline</span><code>{esc(_fmt_obs(ce.get('baseline')))}</code></div>"
                f"<div><span>Candidate</span><code>{esc(_fmt_obs(ce.get('candidate')))}</code></div>"
                f"</div>"
                f"{diff_note}"
                f"<p class='explain'>{esc(str(ce.get('explanation', '')))}</p>"
                f"</div>"
            )
        ce_html = f"<section><h2>Counterexamples ({len(counterexamples)})</h2>{''.join(items)}</section>"

    rows_html = []
    for row in run["results"]:
        matched = bool(row.get("matches"))
        row_cls = "row-ok" if matched else "row-bad"
        status_txt = "Match" if matched else ("Baseline Issue" if not row.get("baseline_ok", True) else "Changed")
        rows_html.append(
            f"<tr class='{row_cls}'>"
            f"<td><code>{esc(str(row.get('id', '-')))}</code></td>"
            f"<td>{esc(str(row.get('label', '-')))}</td>"
            f"<td><code>{esc(_fmt_inputs(row))}</code></td>"
            f"<td><code>{esc(_fmt_obs(row.get('baseline')))}</code></td>"
            f"<td><code>{esc(_fmt_obs(row.get('candidate')))}</code></td>"
            f"<td><span class='badge {row_cls}'>{esc(status_txt)}</span></td>"
            f"<td>{esc(str(row.get('explanation', '')))}</td>"
            f"</tr>"
        )

    diff_text = cand.get("diff", "") or "(No source differences detected)"
    exec_meta = run.get("execution", {})

    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>LegacyLens Evidence Report &mdash; {esc(str(run.get('run_id', '')))}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ font-family: "Segoe UI", system-ui, sans-serif; color: #18211d; background: #f4f6ef; margin: 0; padding: 28px; line-height: 1.5; }}
    .page {{ max-width: 1100px; margin: 0 auto; background: #fff; border: 1px solid #dce2db; border-radius: 10px; padding: 28px 32px; }}
    header {{ display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; border-bottom: 1px solid #dce2db; padding-bottom: 18px; margin-bottom: 20px; }}
    h1 {{ margin: 0 0 4px; font-size: 24px; }}
    h2 {{ font-size: 16px; margin: 24px 0 10px; color: #214836; border-bottom: 1px solid #e9ece6; padding-bottom: 6px; }}
    .meta-sub {{ color: #56635b; font-size: 13px; margin: 0; }}
    .verdict-pill {{ padding: 8px 14px; border-radius: 6px; font-weight: 700; font-size: 14px; white-space: nowrap; }}
    .verdict-good {{ background: #edf6e9; color: #245331; border: 1px solid #cce2c8; }}
    .verdict-bad {{ background: #fdf0e9; color: #702f20; border: 1px solid #efd0c4; }}
    .verdict-warn {{ background: #fff4de; color: #634621; border: 1px solid #e5d2a9; }}
    .kpi-grid {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 18px; }}
    .kpi {{ background: #f8faf6; border: 1px solid #dce2db; border-radius: 8px; padding: 12px; }}
    .kpi small {{ display: block; color: #56635b; font-size: 11px; text-transform: uppercase; letter-spacing: .5px; }}
    .kpi strong {{ display: block; font-size: 22px; font-family: Consolas, monospace; margin-top: 2px; }}
    .hash-grid {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; font-size: 12px; background: #f8faf6; border: 1px solid #dce2db; border-radius: 8px; padding: 12px 14px; }}
    .hash-grid code {{ font-family: Consolas, monospace; word-break: break-all; color: #214836; }}
    .ce-card {{ border: 1px solid #efd0c4; background: #fff9f7; border-radius: 8px; padding: 12px 14px; margin-bottom: 10px; }}
    .ce-card h4 {{ margin: 0 0 6px; color: #702f20; }}
    .ce-grid {{ display: grid; grid-template-columns: 1fr 1fr; gap: 10px; margin: 8px 0; }}
    .ce-grid > div {{ background: #fff; border: 1px solid #e5d7d1; border-radius: 6px; padding: 8px 10px; }}
    .ce-grid span {{ display: block; font-size: 11px; color: #56635b; }}
    .explain {{ margin: 6px 0 0; font-size: 13px; color: #35483a; }}
    pre {{ background: #18241e; color: #e8efe7; padding: 14px; border-radius: 8px; overflow-x: auto; font: 12px/1.5 Consolas, monospace; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12px; margin-top: 8px; }}
    th, td {{ border-bottom: 1px solid #e9ece6; padding: 8px 9px; text-align: left; vertical-align: top; }}
    th {{ background: #f3f5ef; color: #435448; }}
    tr.row-bad td {{ background: #fff4ef; }}
    .badge {{ display: inline-block; padding: 2px 7px; border-radius: 4px; font-size: 11px; font-weight: 600; }}
    .badge.row-ok {{ background: #edf6e9; color: #245331; }}
    .badge.row-bad {{ background: #fbeae4; color: #833c2c; }}
    code {{ font-family: Consolas, monospace; }}
    .note {{ margin-top: 20px; font-size: 11px; color: #56635b; border-top: 1px solid #e9ece6; padding-top: 12px; }}
    @media print {{ body {{ background: #fff; padding: 0; }} .page {{ border: 0; padding: 0; }} }}
  </style>
</head>
<body>
  <div class="page">
    <header>
      <div>
        <h1>LegacyLens Verification Evidence Report</h1>
        <p class="meta-sub">Candidate: <strong>{esc(str(cand.get('name', '')))}</strong> &middot; Run ID: <code>{esc(str(run.get('run_id', '')))}</code> &middot; Timestamp: {esc(str(run.get('timestamp', 'N/A')))}</p>
      </div>
      <div class="verdict-pill {verdict_cls}">{esc(verdict_text)}</div>
    </header>
    <div class="kpi-grid">
      <div class="kpi"><small>Total Cases</small><strong>{esc(str(counts.get('cases', 0)))}</strong></div>
      <div class="kpi"><small>Matching Cases</small><strong>{esc(str(counts.get('matches', 0)))}</strong></div>
      <div class="kpi"><small>Changed Cases</small><strong>{esc(str(counts.get('mismatches', 0)))}</strong></div>
      <div class="kpi"><small>Exception Cases</small><strong>{esc(str(counts.get('exceptions', 0)))}</strong></div>
    </div>
    <section>
      <h2>Cryptographic Content Fingerprints &amp; Metadata</h2>
      <div class="hash-grid">
        <div><strong>Baseline SHA-256:</strong><br><code>{esc(str(cand.get('baseline_hash', 'N/A')))}</code></div>
        <div><strong>Candidate SHA-256:</strong><br><code>{esc(str(cand.get('candidate_hash', 'N/A')))}</code></div>
        <div><strong>Contract SHA-256:</strong><br><code>{esc(str(run.get('contract_hash', 'N/A')))}</code></div>
        <div><strong>Runtime &amp; Tool Version:</strong><br><code>{esc(str(run.get('runtime', 'N/A')))} / LegacyLens {esc(str(run.get('tool_version', '2.0.0')))}</code></div>
      </div>
      <p class="meta-sub" style="margin-top:8px;">Note: SHA-256 digests identify exact file/contract contents; they do not by themselves prove semantic correctness or author trustworthiness. Execution mode: <code>{esc(str(exec_meta.get('isolation_mode', 'bundled_subprocess')))}</code>.</p>
    </section>
    {ce_html}
    <section>
      <h2>Source Patch Diff</h2>
      <pre>{esc(diff_text)}</pre>
    </section>
    <section>
      <h2>Test Case Matrix</h2>
      <table>
        <thead><tr><th>ID</th><th>Case</th><th>Inputs</th><th>Baseline</th><th>Candidate</th><th>Status</th><th>Explanation</th></tr></thead>
        <tbody>{''.join(rows_html)}</tbody>
      </table>
    </section>
    <p class="note">Generated deterministically by LegacyLens {esc(str(run.get('tool_version', '2.0.0')))}. Evidence reflects only the evaluated test cases.</p>
  </div>
</body>
</html>"""
