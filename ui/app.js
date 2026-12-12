"use strict";

const el = (id) => document.getElementById(id);

const state = {
  workspace: null,
  candidate: null,
  results: new Map(),
  history: [],
  tab: "diff",
  filter: false,
  busy: false,
  activeExplorerRunId: null,
  resFilter: "all",
  resSearch: "",
  expandedCases: new Set(),
  contractGroup: "all",
  archSelected: "ui",
  demoActive: false,
  demoStep: 0,
  customRun: null,
};

const VERDICTS = {
  blocked: ["×", "Patch blocked", "Behavioral regression detected against baseline.", ""],
  review_ready: ["✓", "Ready for review", "All evaluated cases matched the baseline.", "good"],
  review_required: ["!", "Baseline needs review", "Reference execution disagreed with repeat run or contract.", "wait"],
};

const DEMO_STEPS = [
  {
    title: "Step 1 of 5: Unsafe Float Optimization (Blocked)",
    desc: "Select Float optimization and run the 24-case contract. LegacyLens detects a half-cent rounding regression at invoice(\"1.005\", 1).",
    actionLabel: "Run Float Optimization",
    run: async () => {
      show("workbench");
      selectPlanById("float_rounding");
      await runVerification();
    },
  },
  {
    title: "Step 2 of 5: Typed Decimal Refactor (Ready for Review)",
    desc: "Switch to Typed Decimal refactor, which adds type hints and extracts CENT = Decimal('0.01'). All 24 cases match.",
    actionLabel: "Run Typed Refactor",
    run: async () => {
      show("workbench");
      selectPlanById("modern");
      await runVerification();
    },
  },
  {
    title: "Step 3 of 5: Relaxed Quantity Check (Validation Regression)",
    desc: "Run Relaxed quantity check (quantity < 0). LegacyLens blocks the patch at VAL-01 because zero quantity returns '0.00' instead of ValueError.",
    actionLabel: "Run Validation Check",
    run: async () => {
      show("workbench");
      selectPlanById("validation");
      await runVerification();
    },
  },
  {
    title: "Step 4 of 5: Inspect Counterexamples & Evidence",
    desc: "Explore every test case in Results Explorer, filter changed rows, expand counterexamples, and export JSON or printable HTML evidence.",
    actionLabel: "Open Results Explorer",
    run: async () => {
      const blocked = state.history.find((r) => r.verdict === "blocked") || state.history[0];
      if (blocked) state.activeExplorerRunId = blocked.run_id;
      state.resFilter = "changed";
      show("results");
    },
  },
  {
    title: "Step 5 of 5: Custom Python Isolated Verification",
    desc: "Test custom pure-Python files in an AST-validated isolated child process without altering the frozen invoice contract.",
    actionLabel: "Open Custom Verify",
    run: async () => {
      loadCustomSample(true);
      show("custom");
    },
  },
];

const CUSTOM_SAMPLES = {
  regression: {
    baseName: "discount_legacy.py",
    candName: "discount_float_bug.py",
    base: `from decimal import Decimal, ROUND_HALF_UP

def apply_discount(price: str, percent: int) -> str:
    if type(percent) is not int or percent < 0 or percent > 100:
        raise ValueError("percent must be an integer between 0 and 100")
    amount = Decimal(price)
    if not amount.is_finite() or amount < 0:
        raise ValueError("price must be non-negative")
    factor = Decimal(100 - percent) / Decimal(100)
    return format((amount * factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")
`,
    cand: `def apply_discount(price: str, percent: int) -> str:
    if type(percent) is not int or percent < 0 or percent > 100:
        raise ValueError("percent must be an integer between 0 and 100")
    amount = float(price)
    if amount < 0:
        raise ValueError("price must be non-negative")
    return format(amount * (100 - percent) / 100.0, ".2f")
`,
    cases: [
      { id: "DSC-01", label: "Standard 10% discount", args: ["100.00", 10] },
      { id: "DSC-02", label: "Half-cent rounding tie", args: ["10.05", 50] },
      { id: "DSC-03", label: "Invalid negative percent", args: ["20.00", -5] },
      { id: "DSC-04", label: "Zero percent discount", args: ["19.99", 0] },
    ],
  },
  safe: {
    baseName: "discount_legacy.py",
    candName: "discount_typed.py",
    base: `from decimal import Decimal, ROUND_HALF_UP

def apply_discount(price: str, percent: int) -> str:
    if type(percent) is not int or percent < 0 or percent > 100:
        raise ValueError("percent must be an integer between 0 and 100")
    amount = Decimal(price)
    if not amount.is_finite() or amount < 0:
        raise ValueError("price must be non-negative")
    factor = Decimal(100 - percent) / Decimal(100)
    return format((amount * factor).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), ".2f")
`,
    cand: `from decimal import Decimal, ROUND_HALF_UP

CENT = Decimal("0.01")
HUNDRED = Decimal(100)

def apply_discount(price: str, percent: int) -> str:
    """Compute rounded discounted total using exact Decimal arithmetic."""
    if type(percent) is not int or not (0 <= percent <= 100):
        raise ValueError("percent must be an integer between 0 and 100")
    amount = Decimal(price)
    if not amount.is_finite() or amount < 0:
        raise ValueError("price must be non-negative")
    discounted = amount * (HUNDRED - Decimal(percent)) / HUNDRED
    return format(discounted.quantize(CENT, rounding=ROUND_HALF_UP), ".2f")
`,
    cases: [
      { id: "DSC-01", label: "Standard 10% discount", args: ["100.00", 10] },
      { id: "DSC-02", label: "Half-cent rounding tie", args: ["10.05", 50] },
      { id: "DSC-03", label: "Invalid negative percent", args: ["20.00", -5] },
      { id: "DSC-04", label: "Zero percent discount", args: ["19.99", 0] },
    ],
  },
};

function node(tag, className, content) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (content !== undefined) element.textContent = content;
  return element;
}

function badgeForVerdict(verdict) {
  if (verdict === "review_ready") return node("span", "badge-good", "✓ Ready for review");
  if (verdict === "blocked") return node("span", "badge-bad", "× Patch blocked");
  return node("span", "badge-warn", "! Baseline review");
}

async function request(path, body) {
  const response = await fetch(
    path,
    body === undefined
      ? {}
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        }
  );
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || "Request failed.");
  return value;
}

function notify(message = "") {
  el("notice").textContent = message;
  el("notice").hidden = !message;
}

function download(filename, value, mime) {
  const url = URL.createObjectURL(new Blob([value], { type: mime }));
  const link = node("a");
  link.href = url;
  link.download = filename;
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function formatTime(isoString) {
  if (!isoString) return "—";
  const d = new Date(isoString);
  if (Number.isNaN(d.getTime())) return isoString;
  return d.toLocaleString([], {
    year: "numeric",
    month: "short",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

function outputText(observation) {
  if (!observation) return "—";
  if (observation.error) return `${observation.error}: ${observation.message || ""}`.trim();
  const v = observation.return;
  if (v && typeof v === "object" && v.__type__) return `${v.__type__}(${v.repr})`;
  return typeof v === "string" ? v : JSON.stringify(v);
}

function formatInputs(row) {
  if (row.inputs && typeof row.inputs === "object") {
    return Object.entries(row.inputs)
      .map(([k, v]) => `${k}=${JSON.stringify(v)}`)
      .join(", ");
  }
  if (Array.isArray(row.args)) return row.args.map((v) => JSON.stringify(v)).join(", ");
  return `amount=${JSON.stringify(row.amount)}, quantity=${JSON.stringify(row.quantity)}`;
}

/* View Switching */
function show(view) {
  document.querySelectorAll("[data-view]").forEach((button) => {
    const selected = button.dataset.view === view;
    button.classList.toggle("active", selected);
    if (selected) {
      button.setAttribute("aria-current", "page");
      el("breadcrumb").textContent = button.lastChild.textContent;
    } else {
      button.removeAttribute("aria-current");
    }
    el(button.dataset.view + "-view").hidden = !selected;
  });
  if (view === "overview") renderOverview();
  if (view === "results") renderResultsExplorer();
  if (view === "history") renderHistory();
  if (view === "architecture") renderArchitecture();
}

function selectPlanById(id) {
  if (!state.workspace) return;
  const found = state.workspace.plans.find((p) => p.id === id);
  if (found) select(found);
}

/* Syntax Highlighter (CSP-safe DOM nodes) */
const PY_KEYWORDS = new Set([
  "def", "return", "if", "elif", "else", "for", "while", "in", "is", "not", "and",
  "or", "from", "import", "as", "raise", "try", "except", "pass", "break", "continue",
  "True", "False", "None",
]);
const PY_BUILTINS = new Set([
  "Decimal", "ROUND_HALF_UP", "ValueError", "TypeError", "InvalidOperation",
  "float", "int", "str", "bool", "type", "format", "abs", "len", "round",
]);

function appendHighlightedPython(codeEl, text) {
  const tokenRe = /(#.*$)|("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"])*"|'(?:\\.|[^'])*')|\b(\d+(?:\.\d+)?)\b|\b([A-Za-z_][A-Za-z0-9_]*)\b/gm;
  let lastIdx = 0;
  let match;
  while ((match = tokenRe.exec(text)) !== null) {
    if (match.index > lastIdx) {
      codeEl.append(document.createTextNode(text.slice(lastIdx, match.index)));
    }
    const [full, comment, str, num, ident] = match;
    if (comment) codeEl.append(node("span", "tok-com", comment));
    else if (str) codeEl.append(node("span", "tok-str", str));
    else if (num) codeEl.append(node("span", "tok-num", num));
    else if (ident) {
      if (PY_KEYWORDS.has(ident)) codeEl.append(node("span", "tok-kw", ident));
      else if (PY_BUILTINS.has(ident)) codeEl.append(node("span", "tok-bi", ident));
      else codeEl.append(document.createTextNode(ident));
    }
    lastIdx = match.index + full.length;
  }
  if (lastIdx < text.length) {
    codeEl.append(document.createTextNode(text.slice(lastIdx)));
  }
}

function renderDiffInto(container, diffText, statsEl) {
  if (!diffText || !diffText.trim()) {
    container.replaceChildren(node("div", "panel-body muted-text", "No line differences between baseline and candidate."));
    if (statsEl) statsEl.textContent = "+0 / -0";
    return;
  }
  const lines = [];
  let baseline = 0;
  let candidate = 0;
  let added = 0;
  let removed = 0;
  const rawLines = diffText.trimEnd().split("\n").slice(2);
  for (const line of rawLines) {
    const range = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    const kind = range ? "hunk" : line[0] === "+" ? "add" : line[0] === "-" ? "del" : "";
    if (range) {
      baseline = Number(range[1]);
      candidate = Number(range[2]);
    }
    if (kind === "add") added++;
    if (kind === "del") removed++;

    const row = node("div", "diff-line " + kind);
    row.append(
      node("span", "line-no", range || kind === "add" ? "" : baseline++),
      node("span", "line-no", range || kind === "del" ? "" : candidate++),
      node("span", "diff-marker", range ? " " : kind === "add" ? "+" : kind === "del" ? "-" : " ")
    );
    const codeEl = node("code");
    const body = range ? line : line.slice(1);
    if (range) codeEl.textContent = line;
    else appendHighlightedPython(codeEl, body);
    row.append(codeEl);
    lines.push(row);
  }
  container.replaceChildren(...lines);
  container.scrollTop = 0;
  if (statsEl) statsEl.textContent = `+${added} / -${removed}`;
}

function jumpToFirstDiffChange() {
  state.tab = "diff";
  document.querySelectorAll("[data-tab]").forEach((tab) => {
    tab.setAttribute("aria-pressed", tab.dataset.tab === "diff");
    el(tab.dataset.tab + "-pane").hidden = tab.dataset.tab !== "diff";
  });
  const target = el("diff").querySelector(".diff-line.add, .diff-line.del");
  if (target) {
    el("diff").querySelectorAll(".highlight").forEach((n) => n.classList.remove("highlight"));
    target.classList.add("highlight");
    target.scrollIntoView({ block: "center", behavior: "smooth" });
  }
}

/* SVG Breakdown Bar (CSP-safe) */
function createBreakdownChart(counts) {
  const total = Math.max(1, counts.cases || 1);
  const matches = counts.matches || 0;
  const mismatches = counts.mismatches || 0;
  const baseFails = counts.baseline_failures || 0;

  const wrap = node("div");
  const svgNS = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(svgNS, "svg");
  svg.setAttribute("viewBox", "0 0 400 22");
  svg.setAttribute("class", "chart-svg");
  svg.setAttribute("role", "img");
  svg.setAttribute("aria-label", `${matches} matching, ${mismatches} changed, ${baseFails} baseline failures out of ${total}`);

  const wMatch = (matches / total) * 400;
  const wMis = (mismatches / total) * 400;
  const wBase = (baseFails / total) * 400;

  const mkRect = (x, w, fill) => {
    const r = document.createElementNS(svgNS, "rect");
    r.setAttribute("x", String(x));
    r.setAttribute("y", "2");
    r.setAttribute("width", String(Math.max(0, w)));
    r.setAttribute("height", "18");
    r.setAttribute("rx", "3");
    r.setAttribute("fill", fill);
    return r;
  };
  const bg = mkRect(0, 400, "#e9ece6");
  svg.append(bg);
  let cursor = 0;
  if (wMatch > 0) {
    svg.append(mkRect(cursor, wMatch, "#2d6a45"));
    cursor += wMatch;
  }
  if (wMis > 0) {
    svg.append(mkRect(cursor, wMis, "#b8432b"));
    cursor += wMis;
  }
  if (wBase > 0) {
    svg.append(mkRect(cursor, wBase, "#c48421"));
  }
  wrap.append(svg);

  const legend = node("div", "row-controls mt-8");
  legend.append(
    node("span", "badge-good", `Match: ${matches}`),
    node("span", "badge-bad", `Changed: ${mismatches}`)
  );
  if (baseFails > 0) legend.append(node("span", "badge-warn", `Baseline issues: ${baseFails}`));
  wrap.append(legend);
  return wrap;
}

/* Overview View */
function renderOverview() {
  if (!state.workspace) return;
  const runs = state.history;
  const latest = runs[0] || null;

  el("ov-total-runs").textContent = String(runs.length);
  el("ov-total-cases").textContent = String(state.workspace.cases.length);
  el("ov-contract-hash").textContent = `SHA-256 ${state.workspace.contract_hash.slice(0, 12)}…`;

  if (latest) {
    el("ov-status").textContent = VERDICTS[latest.verdict][1];
    el("ov-status-sub").textContent = `${latest.candidate.name} · ${formatTime(latest.timestamp)}`;
    el("ov-latest-ratio").textContent = `${latest.counts.matches} / ${latest.counts.mismatches}`;
    el("ov-latest-cand").textContent = `${latest.counts.cases} cases · ${latest.counts.exceptions || 0} exceptions`;
    el("ov-open-results").disabled = false;

    const chartWrap = node("div");
    chartWrap.append(
      node("p", "muted-text mb-16", `Run ${latest.run_id} (${latest.candidate.name})`),
      createBreakdownChart(latest.counts)
    );
    if (latest.counterexample) {
      const ceBox = node("div", "witness mt-12");
      ceBox.append(
        node("strong", "", `First counterexample: ${latest.counterexample.id} (${latest.counterexample.label})`),
        node("p", "muted-text mt-4", latest.counterexample.explanation || "")
      );
      chartWrap.append(ceBox);
    }
    el("ov-chart-area").replaceChildren(chartWrap);
  } else {
    el("ov-status").textContent = "Ready to verify";
    el("ov-status-sub").textContent = "No verification runs recorded yet";
    el("ov-latest-ratio").textContent = "—";
    el("ov-latest-cand").textContent = "Run a scenario in Workbench to populate";
    el("ov-open-results").disabled = true;
    const empty = node("div", "empty");
    empty.append(
      node("span", "", "◎"),
      node("h3", "", "No runs yet"),
      node("p", "", "Start with Float optimization to observe how the Behavior Gate blocks a rounding regression.")
    );
    el("ov-chart-area").replaceChildren(empty);
  }

  const scenNodes = state.workspace.plans.map((plan) => {
    const row = node("div", "scenario-item");
    const left = node("div");
    left.append(node("strong", "", plan.name), node("p", "", `${plan.category} · ${plan.summary}`));
    const right = node("div", "history-actions");
    const lastForPlan = runs.find((r) => r.mode !== "custom" && r.candidate.id === plan.id);
    if (lastForPlan) right.append(badgeForVerdict(lastForPlan.verdict));
    const btn = node("button", "secondary small-btn", "Verify →");
    btn.addEventListener("click", () => {
      select(plan);
      show("workbench");
      runVerification();
    });
    right.append(btn);
    row.append(left, right);
    return row;
  });
  el("ov-scenarios").replaceChildren(...scenNodes);

  if (!runs.length) {
    el("ov-recent").replaceChildren(node("div", "history-row muted-text", "No verification activity yet. Use Quick Verify or Guided Demo above."));
  } else {
    const recent = runs.slice(0, 5).map((run) => {
      const row = node("div", "history-row");
      const left = node("div");
      left.append(
        node("strong", "", `${run.candidate.name} (${run.run_id})`),
        node("p", "", `${formatTime(run.timestamp)} · ${run.counts.matches}/${run.counts.cases} matched`)
      );
      const right = node("div", "history-actions");
      right.append(badgeForVerdict(run.verdict));
      const openBtn = node("button", "secondary small-btn", "Inspect");
      openBtn.addEventListener("click", () => openRunInExplorer(run));
      right.append(openBtn);
      row.append(left, right);
      return row;
    });
    el("ov-recent").replaceChildren(...recent);
  }
}

/* Candidate selection & Workbench */
function renderCandidateCards() {
  if (!state.workspace) return;
  const cards = state.workspace.plans.map((plan) => {
    const button = node("button", "candidate");
    button.type = "button";
    button.dataset.candidate = plan.id;
    button.setAttribute("aria-pressed", String(state.candidate && state.candidate.id === plan.id));
    const category = node("span", "category", plan.category);
    const radio = node("span", "radio");
    radio.setAttribute("aria-hidden", "true");
    category.append(radio);
    button.append(category, node("strong", "", plan.name), node("small", "", plan.summary));

    const run = state.results.get(plan.id) || state.history.find((r) => r.mode !== "custom" && r.candidate.id === plan.id);
    if (run) {
      const row = node("div", "cand-status-row");
      row.append(badgeForVerdict(run.verdict));
      button.append(row);
    }
    button.addEventListener("click", () => select(plan));
    return button;
  });
  el("candidates").replaceChildren(...cards);
}

function setPipelineState(stageState) {
  const steps = el("wb-pipeline").querySelectorAll(".pipe-step");
  steps.forEach((step) => {
    step.classList.remove("running", "done", "fail");
    const status = stageState[step.dataset.pipe];
    if (status) step.classList.add(status);
  });
}

function select(candidate) {
  state.candidate = candidate;
  state.filter = false;
  notify();
  el("patch-download").disabled = false;
  el("diff-target-name").textContent = `invoice/${candidate.id}.py`;
  el("wb-selected-hash").textContent = `Baseline ${candidate.baseline_hash.slice(0, 8)} → Candidate ${candidate.candidate_hash.slice(0, 8)}`;
  renderCandidateCards();
  renderDiffInto(el("diff"), candidate.diff, el("diff-stats"));
  renderResult();
}

function compareCards(before, after) {
  const comparison = node("div", "compare");
  const changed = JSON.stringify(before) !== JSON.stringify(after);
  for (const [label, observation] of [["Baseline (legacy)", before], ["Candidate", after]]) {
    const card = node("div", label === "Candidate" && changed ? "changed" : "");
    card.append(node("small", "", label), node("strong", "", outputText(observation)));
    if (observation && observation.message && observation.error) {
      card.append(node("small", "detail", observation.message));
    }
    comparison.append(card);
  }
  return comparison;
}

function quickMatrixTable(rows) {
  const table = node("table");
  const head = table.createTHead().insertRow();
  for (const text of ["ID", "Case", "Baseline", "Candidate", "Status"]) {
    const th = node("th", "", text);
    th.scope = "col";
    head.append(th);
  }
  const body = table.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    if (!row.matches) tr.className = "changed";
    tr.insertCell().append(node("code", "", row.id || "-"));
    tr.insertCell().append(node("strong", "", row.label));
    tr.insertCell().append(node("code", "", outputText(row.baseline)));
    tr.insertCell().append(node("code", "", outputText(row.candidate)));
    tr.insertCell().append(
      row.matches
        ? node("span", "badge-good", "Match")
        : node("span", "badge-bad", row.baseline_ok ? "Changed" : "Baseline!")
    );
  }
  return table;
}

function renderResult() {
  if (!state.candidate) return;
  const run = state.results.get(state.candidate.id);
  const hasRun = Boolean(run);

  el("evidence").disabled = !hasRun;
  el("report-html").disabled = !hasRun;
  el("report-print").disabled = !hasRun;
  el("explain-btn").disabled = !hasRun || state.busy;
  el("wb-to-explorer").disabled = !hasRun;
  el("run").disabled = state.busy;
  el("replay-count").textContent = hasRun ? `(${run.counts.cases})` : "";
  el("footer-runtime").textContent = hasRun ? `${run.runtime} · Run ${run.run_id}` : "Python / local runner";

  const result = el("result");
  result.replaceChildren();

  if (state.busy) {
    setPipelineState({ ast: "done", base1: "running", base2: "running", cand: "running", gate: "" });
  } else if (hasRun) {
    const gateClass = run.verdict === "review_ready" ? "done" : "fail";
    setPipelineState({
      ast: "done",
      base1: run.counts.baseline_failures ? "fail" : "done",
      base2: run.counts.baseline_failures ? "fail" : "done",
      cand: "done",
      gate: gateClass,
    });
  } else {
    setPipelineState({});
  }

  if (!hasRun) {
    const empty = node("div", "empty");
    empty.append(
      node("span", "", "◎"),
      node("h3", "", "Ready to replay"),
      node("p", "", "Click Run verification to evaluate all 24 frozen invoice cases in separate Python processes.")
    );
    result.append(empty);
    el("ai-assist-body").replaceChildren(
      node("p", "muted-text", "Run verification to inspect deterministic review notes or optional Gemini explanations.")
    );
    renderMatrix();
    return;
  }

  const [icon, title, detail, tone] = VERDICTS[run.verdict];
  const banner = node("div", "verdict " + tone);
  const caption = node("div");
  caption.append(node("strong", "", title), node("p", "", detail));
  banner.append(node("strong", "", icon), caption);

  const metrics = node("div", "metrics");
  const c = run.counts;
  for (const [label, value] of [
    ["Total", c.cases],
    ["Matching", c.matches],
    [c.baseline_failures ? "Baseline Err" : "Changed", c.baseline_failures || c.mismatches],
    ["Exceptions", c.exceptions ?? 0],
  ]) {
    const item = node("div");
    item.append(node("strong", "", String(value)), node("small", "", label));
    metrics.append(item);
  }

  result.append(banner, metrics, createBreakdownChart(c));

  const witness = node("div", "witness");
  const example = run.counterexample;
  if (example) {
    witness.append(
      node("h3", "", `First Counterexample: ${example.id} · ${example.label}`),
      node("p", "", example.explanation || ""),
      node("code", "", `invoice(${JSON.stringify(example.amount)}, ${example.quantity})`),
      compareCards(example.baseline, example.candidate)
    );
    if (example.difference) {
      witness.append(node("p", "", `Numeric difference: ${example.difference}`));
    }
    const actions = node("div", "witness-actions");
    const jumpBtn = node("button", "link", "Highlight code diff");
    jumpBtn.type = "button";
    jumpBtn.addEventListener("click", jumpToFirstDiffChange);
    const explorerBtn = node("button", "link", "Open in Results Explorer →");
    explorerBtn.type = "button";
    explorerBtn.addEventListener("click", () => {
      state.resFilter = "changed";
      openRunInExplorer(run);
    });
    actions.append(jumpBtn, explorerBtn);
    if (run.candidate.id !== "modern") {
      const repair = node("button", "link", "Try Typed Decimal refactor →");
      repair.type = "button";
      repair.disabled = state.busy;
      repair.addEventListener("click", () => {
        selectPlanById("modern");
        runVerification();
      });
      actions.append(repair);
    }
    witness.append(actions);
  } else {
    witness.append(
      node("h3", "", title === "Ready for review" ? "Eligible for Maintainer Review" : "Resolve Baseline Instability"),
      node(
        "p",
        "",
        title === "Ready for review"
          ? "All 24 frozen cases matched identically. Inspect the code diff and download JSON/HTML evidence."
          : "The reference baseline disagreed with a repeated run or the contract."
      )
    );
  }
  result.append(witness);
  renderMatrix();
  renderCandidateCards();
}

function renderMatrix() {
  const run = state.candidate ? state.results.get(state.candidate.id) : null;
  const matrix = el("matrix");
  el("filter").disabled = !run;
  el("filter").setAttribute("aria-pressed", String(state.filter));
  el("filter").textContent = state.filter ? "Show all cases" : "Show differences";
  const rows = run ? run.results.filter((row) => !state.filter || !row.matches) : [];
  const empty = node("div", "history-row muted-text", run ? "Every observed outcome matched." : "Run verification to see replay results.");
  matrix.replaceChildren(rows.length ? quickMatrixTable(rows) : empty);
}

/* Results Explorer View */
function openRunInExplorer(run) {
  state.activeExplorerRunId = run.run_id;
  if (run.mode !== "custom") {
    state.results.set(run.candidate.id, run);
  } else {
    state.customRun = run;
  }
  show("results");
}

function getExplorerRun() {
  const allRuns = [...state.history];
  if (state.customRun && !allRuns.some((r) => r.run_id === state.customRun.run_id)) {
    allRuns.unshift(state.customRun);
  }
  if (!allRuns.length) return null;
  if (state.activeExplorerRunId) {
    const found = allRuns.find((r) => r.run_id === state.activeExplorerRunId);
    if (found) return found;
  }
  return allRuns[0];
}

function renderResultsExplorer() {
  const allRuns = [...state.history];
  const selectEl = el("res-run-select");
  selectEl.replaceChildren();
  if (!allRuns.length) {
    selectEl.append(node("option", "", "No runs available"));
    selectEl.disabled = true;
    el("res-download-json").disabled = true;
    el("res-download-html").disabled = true;
    el("res-summary-bar").hidden = true;
    const empty = node("div", "empty");
    empty.append(
      node("span", "", "⊞"),
      node("h3", "", "No verification runs to explore"),
      node("p", "", "Run a scenario in the Workbench or Custom Verify to inspect per-case evidence.")
    );
    const btn = node("button", "primary mt-12", "Go to Workbench");
    btn.addEventListener("click", () => show("workbench"));
    empty.append(btn);
    el("res-table-wrap").replaceChildren(empty);
    return;
  }

  selectEl.disabled = false;
  const run = getExplorerRun();
  state.activeExplorerRunId = run.run_id;

  for (const item of allRuns) {
    const opt = node("option", "", `${item.candidate.name} · ${item.run_id} (${VERDICTS[item.verdict][1]})`);
    opt.value = item.run_id;
    opt.selected = item.run_id === run.run_id;
    selectEl.append(opt);
  }

  el("res-download-json").disabled = false;
  el("res-download-html").disabled = false;

  const bar = el("res-summary-bar");
  bar.hidden = false;
  const leftInfo = node("div");
  leftInfo.append(
    node("strong", "", `${run.candidate.name} `),
    badgeForVerdict(run.verdict),
    node("p", "muted-text mt-4", `Run ${run.run_id} · ${formatTime(run.timestamp)} · Baseline ${run.candidate.baseline_hash.slice(0, 8)} → Candidate ${run.candidate.candidate_hash.slice(0, 8)}`)
  );
  bar.replaceChildren(leftInfo, createBreakdownChart(run.counts));

  const rows = run.results || [];
  const cntMatch = rows.filter((r) => r.matches).length;
  const cntChanged = rows.filter((r) => !r.matches).length;
  const cntEx = rows.filter((r) => r.has_exception).length;
  el("cnt-all").textContent = String(rows.length);
  el("cnt-match").textContent = String(cntMatch);
  el("cnt-changed").textContent = String(cntChanged);
  el("cnt-exception").textContent = String(cntEx);

  document.querySelectorAll("[data-res-filter]").forEach((pill) => {
    pill.classList.toggle("active", pill.dataset.resFilter === state.resFilter);
  });

  const q = state.resSearch.trim().toLowerCase();
  const filtered = rows.filter((r) => {
    if (state.resFilter === "match" && !r.matches) return false;
    if (state.resFilter === "changed" && r.matches) return false;
    if (state.resFilter === "exception" && !r.has_exception) return false;
    if (!q) return true;
    const hay = `${r.id} ${r.label} ${r.group} ${formatInputs(r)} ${outputText(r.baseline)} ${outputText(r.candidate)} ${r.explanation || ""}`.toLowerCase();
    return hay.includes(q);
  });

  if (!filtered.length) {
    el("res-table-wrap").replaceChildren(node("div", "history-row muted-text", "No test cases match the current filter."));
    return;
  }

  const table = node("table");
  const head = table.createTHead().insertRow();
  for (const title of ["ID", "Test Case", "Inputs", "Baseline", "Candidate", "Status", "Explanation"]) {
    const th = node("th", "", title);
    th.scope = "col";
    head.append(th);
  }
  const tbody = table.createTBody();
  for (const row of filtered) {
    const key = `${run.run_id}:${row.id}`;
    const isExpanded = state.expandedCases.has(key);
    const tr = tbody.insertRow();
    tr.className = (!row.matches ? "changed " : "") + "clickable-row";
    tr.tabIndex = 0;
    tr.setAttribute("aria-expanded", String(isExpanded));

    tr.insertCell().append(node("code", "", row.id || "-"));
    const nameCell = tr.insertCell();
    nameCell.append(node("strong", "", row.label));
    if (row.group) nameCell.append(node("div", "muted-label", row.group));
    tr.insertCell().append(node("code", "", formatInputs(row)));
    tr.insertCell().append(node("code", "", outputText(row.baseline)));
    tr.insertCell().append(node("code", "", outputText(row.candidate)));
    tr.insertCell().append(
      row.matches
        ? node("span", "badge-good", "Match")
        : node("span", "badge-bad", row.baseline_ok ? "Regression" : "Baseline Err")
    );
    tr.insertCell().append(node("span", "", row.explanation || ""));

    const toggle = () => {
      if (state.expandedCases.has(key)) state.expandedCases.delete(key);
      else state.expandedCases.add(key);
      renderResultsExplorer();
    };
    tr.addEventListener("click", toggle);
    tr.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        toggle();
      }
    });

    if (isExpanded) {
      const detailTr = tbody.insertRow();
      detailTr.className = "detail-row";
      const td = detailTr.insertCell();
      td.colSpan = 7;
      const drawer = node("div", "detail-drawer");
      const grid = node("div", "detail-grid");

      const c1 = node("div", "detail-card");
      c1.append(node("small", "", "Inputs & Contract"), node("code", "", formatInputs(row)));
      if (row.expected) c1.append(node("div", "mt-4 muted-text", `Expected: ${outputText(row.expected)}`));
      if (row.rule_ids && row.rule_ids.length) c1.append(node("div", "mt-4 muted-label", `Rules: ${row.rule_ids.join(", ")}`));

      const c2 = node("div", "detail-card");
      c2.append(node("small", "", "Baseline Output"), node("code", "", outputText(row.baseline)));

      const c3 = node("div", "detail-card");
      c3.append(node("small", "", "Candidate Output"), node("code", "", outputText(row.candidate)));
      if (row.difference) c3.append(node("div", "mt-4 badge-bad", `Difference: ${row.difference}`));

      grid.append(c1, c2, c3);
      drawer.append(
        grid,
        node("p", "", `Verdict Explanation: ${row.explanation || "No additional details."}`)
      );
      td.append(drawer);
    }
  }
  el("res-table-wrap").replaceChildren(table);
}

/* Contract View */
function renderContract() {
  if (!state.workspace) return;
  el("contract-version").textContent = state.workspace.contract_version || "1.0.0";
  el("contract-count").textContent = String(state.workspace.cases.length);
  el("contract-hash").textContent = state.workspace.contract_hash;

  const rules = (state.workspace.contract_rules || []).map((rule) => {
    const card = node("article", "rule-card");
    const head = node("div", "rule-card-head");
    head.append(node("strong", "", `${rule.id} · ${rule.title}`), node("span", "badge-neutral", rule.category));
    card.append(
      head,
      node("p", "", rule.requirement),
      node("code", "", rule.constraint),
      node("div", "muted-text", rule.exception_policy)
    );
    const chips = node("div", "rule-cases");
    for (const cid of rule.case_ids) {
      chips.append(node("span", "case-chip", cid));
    }
    card.append(chips);
    return card;
  });
  el("contract-rules").replaceChildren(...rules);
  renderContractTable();
}

function renderContractTable() {
  if (!state.workspace) return;
  document.querySelectorAll("[data-contract-group]").forEach((pill) => {
    pill.classList.toggle("active", pill.dataset.contractGroup === state.contractGroup);
  });
  const cases = state.workspace.cases.filter(
    (c) => state.contractGroup === "all" || c.group === state.contractGroup
  );
  const table = node("table");
  const head = table.createTHead().insertRow();
  for (const title of ["ID", "Category", "Test Case", "Amount", "Quantity", "Expected Outcome"]) {
    const th = node("th", "", title);
    th.scope = "col";
    head.append(th);
  }
  const body = table.createTBody();
  for (const c of cases) {
    const tr = body.insertRow();
    tr.insertCell().append(node("code", "", c.id));
    tr.insertCell().append(node("span", "badge-neutral", c.group));
    tr.insertCell().append(node("strong", "", c.label));
    tr.insertCell().append(node("code", "", JSON.stringify(c.amount)));
    tr.insertCell().append(node("code", "", JSON.stringify(c.quantity)));
    tr.insertCell().append(node("code", "", outputText(c.expected)));
  }
  el("contract-table").replaceChildren(table);
}

/* Custom Verification View */
function loadCustomSample(isRegression) {
  const sample = isRegression ? CUSTOM_SAMPLES.regression : CUSTOM_SAMPLES.safe;
  el("cus-base-fname").textContent = sample.baseName;
  el("cus-cand-fname").textContent = sample.candName;
  el("cus-base-src").value = sample.base;
  el("cus-cand-src").value = sample.cand;
  el("cus-cases").value = JSON.stringify(sample.cases, null, 2);
  el("cus-run-name").value = isRegression ? "Custom: Float discount regression" : "Custom: Typed Decimal discount";
  inspectCustomFunctions();
}

async function inspectCustomFunctions() {
  const status = el("cus-inspect-status");
  const selectEl = el("cus-func");
  status.textContent = "Validating AST subset and scanning top-level functions…";
  try {
    const res = await request("/api/custom/inspect", {
      baseline_source: el("cus-base-src").value,
      candidate_source: el("cus-cand-src").value,
    });
    selectEl.replaceChildren();
    if (!res.compatible_functions.length) {
      selectEl.append(node("option", "", "No compatible common functions found"));
      status.textContent = "Validation passed, but no top-level function with matching name and arity exists in both files.";
      return;
    }
    for (const fn of res.compatible_functions) {
      const opt = node("option", "", `${fn.name}(${fn.params.join(", ")})`);
      opt.value = fn.name;
      selectEl.append(opt);
    }
    status.textContent = `AST safety check passed. Found ${res.compatible_functions.length} compatible function(s).`;
  } catch (err) {
    selectEl.replaceChildren(node("option", "", "Fix validation error first"));
    status.textContent = `Rejected: ${err.message}`;
  }
}

async function runCustomVerification() {
  const btn = el("cus-run");
  btn.disabled = true;
  btn.textContent = "Running isolated check…";
  notify();
  try {
    const funcName = el("cus-func").value;
    if (!funcName) throw new Error("Inspect and select a valid target function first.");
    let parsedCases;
    try {
      parsedCases = JSON.parse(el("cus-cases").value);
    } catch {
      throw new Error("Test inputs must be valid JSON.");
    }
    const run = await request("/api/custom/verify", {
      baseline_source: el("cus-base-src").value,
      candidate_source: el("cus-cand-src").value,
      baseline_filename: el("cus-base-fname").textContent,
      candidate_filename: el("cus-cand-fname").textContent,
      function_name: funcName,
      cases: parsedCases,
      candidate_name: el("cus-run-name").value || undefined,
    });
    state.customRun = run;
    state.history.unshift(run);
    renderCustomResult(run);
  } catch (err) {
    notify(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Run Isolated Verification";
  }
}

function renderCustomResult(run) {
  const panel = el("cus-result-panel");
  const body = el("cus-result-body");
  panel.hidden = false;

  const [, title, detail, tone] = VERDICTS[run.verdict];
  const banner = node("div", "verdict " + tone);
  const cap = node("div");
  cap.append(node("strong", "", `${title} (${run.candidate.name})`), node("p", "", detail));
  banner.append(cap);

  const diffBox = node("div", "diff mt-12");
  renderDiffInto(diffBox, run.candidate.diff);

  const tableWrap = node("div", "table-wrap mt-12");
  tableWrap.append(quickMatrixTable(run.results));

  body.replaceChildren(banner, node("div", "mt-12", ""), createBreakdownChart(run.counts), diffBox, tableWrap);
}

function handleFileUpload(inputEl, targetTextarea, targetNameEl) {
  const file = inputEl.files && inputEl.files[0];
  if (!file) return;
  if (!file.name.toLowerCase().endsWith(".py")) {
    notify("Only .py Python files are allowed.");
    inputEl.value = "";
    return;
  }
  if (file.size > 32 * 1024) {
    notify("File exceeds the 32 KB safety limit.");
    inputEl.value = "";
    return;
  }
  const reader = new FileReader();
  reader.onload = () => {
    targetTextarea.value = String(reader.result || "");
    targetNameEl.textContent = file.name;
    notify();
  };
  reader.readAsText(file);
}

/* Run History View */
function renderHistory() {
  const historyEl = el("run-history");
  if (!state.history.length) {
    historyEl.replaceChildren(node("div", "history-row muted-text", "No runs recorded yet. Execute a verification in Workbench or Custom Verify."));
    return;
  }
  const table = node("table");
  const head = table.createTHead().insertRow();
  for (const h of ["Run ID", "Timestamp", "Candidate", "Cases", "Match / Changed", "Verdict", "Source Fingerprints", "Actions"]) {
    const th = node("th", "", h);
    th.scope = "col";
    head.append(th);
  }
  const body = table.createTBody();
  for (const run of state.history) {
    const tr = body.insertRow();
    tr.insertCell().append(node("code", "", run.run_id));
    tr.insertCell().append(node("span", "", formatTime(run.timestamp)));
    const candCell = tr.insertCell();
    candCell.append(node("strong", "", run.candidate.name));
    candCell.append(node("div", "muted-label", run.mode === "custom" ? "Custom Isolated" : "Bundled Invoice"));
    tr.insertCell().append(node("code", "", String(run.counts.cases)));
    tr.insertCell().append(node("code", "", `${run.counts.matches} / ${run.counts.mismatches}`));
    tr.insertCell().append(badgeForVerdict(run.verdict));
    tr.insertCell().append(
      node("code", "", `${run.candidate.baseline_hash.slice(0, 8)} → ${run.candidate.candidate_hash.slice(0, 8)}`)
    );
    const actCell = tr.insertCell();
    const actWrap = node("div", "history-actions");
    const openBtn = node("button", "secondary small-btn", "Inspect");
    openBtn.addEventListener("click", () => openRunInExplorer(run));
    const jsonBtn = node("button", "secondary small-btn", "JSON");
    jsonBtn.addEventListener("click", () => {
      download(`legacylens-${run.run_id}.json`, JSON.stringify(run, null, 2), "application/json");
    });
    const htmlBtn = node("button", "secondary small-btn", "HTML");
    htmlBtn.addEventListener("click", () => downloadHtmlReport(run));
    actWrap.append(openBtn, jsonBtn, htmlBtn);
    actCell.append(actWrap);
  }
  const wrap = node("div", "table-wrap tall-table");
  wrap.append(table);
  historyEl.replaceChildren(wrap);
}

/* Architecture View */
function renderArchitecture() {
  if (!state.workspace || !state.workspace.architecture) return;
  const nodes = state.workspace.architecture;
  const diagram = el("arch-diagram");
  diagram.replaceChildren(
    ...nodes.map((item) => {
      const btn = node("button", "arch-node" + (state.archSelected === item.id ? " active" : ""));
      btn.type = "button";
      btn.append(
        node("small", "", `Stage ${item.step}`),
        node("strong", "", item.title),
        node("span", "", item.module)
      );
      btn.addEventListener("click", () => {
        state.archSelected = item.id;
        renderArchitecture();
      });
      return btn;
    })
  );

  const selected = nodes.find((n) => n.id === state.archSelected) || nodes[0];
  const insp = el("arch-inspector");
  insp.replaceChildren(
    node("h3", "", `Stage ${selected.step}: ${selected.title}`),
    node("p", "mt-4", selected.role),
    node("div", "detail-grid mt-12")
  );
  const grid = insp.lastElementChild;
  for (const [k, v] of [
    ["Implementation", selected.module],
    ["Inputs / Outputs", `${selected.inputs} → ${selected.outputs}`],
    ["Trust / Isolation Boundary", selected.boundary],
  ]) {
    const card = node("div", "detail-card");
    card.append(node("small", "", k), node("div", "", v));
    grid.append(card);
  }
}

/* Evidence Export & AI Review Assistant */
async function downloadHtmlReport(run) {
  try {
    const res = await request("/api/report", { run });
    download(`legacylens-${run.run_id}-report.html`, res.html, "text/html");
  } catch (err) {
    notify(err.message);
  }
}

async function generateReviewNotes() {
  const run = state.candidate ? state.results.get(state.candidate.id) : null;
  if (!run) return;
  const btn = el("explain-btn");
  btn.disabled = true;
  btn.textContent = "Analyzing…";
  try {
    const notes = await request("/api/explain", { run });
    const wrap = node("div");
    if (notes.notice) wrap.append(node("p", "muted-text mb-16", notes.notice));
    wrap.append(
      node("p", "mb-16", `${notes.verdict_note} (${notes.source === "gemini_suggestion" ? "Gemini " + notes.model : "Deterministic engine"})`)
    );
    const grid = node("div", "ai-grid");
    const addBox = (title, items) => {
      const box = node("div", "ai-box");
      box.append(node("h4", "", title));
      if (Array.isArray(items)) {
        const ul = node("ul");
        items.forEach((t) => ul.append(node("li", "", t)));
        box.append(ul);
      } else {
        box.append(node("p", "", String(items || "")));
      }
      grid.append(box);
    };
    addBox("Observed Findings (Authoritative)", notes.observed_findings);
    addBox("Patch & Regression Summary", `${notes.patch_summary} — ${notes.regression_explanation}`);
    addBox("Potential Risks (Non-Authoritative)", notes.potential_risks || []);
    addBox("Maintainer Review Questions", notes.review_questions || []);
    wrap.append(grid);
    el("ai-assist-body").replaceChildren(wrap);
  } catch (err) {
    notify(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Generate Review Notes";
  }
}

/* Verification Execution */
async function runVerification() {
  if (state.busy || !state.candidate) return;
  state.busy = true;
  const candidate = state.candidate;
  el("run").lastElementChild.textContent = "Replaying…";
  notify();
  renderResult();
  try {
    const run = await request("/api/verify", { recipe: candidate.id });
    state.results.set(candidate.id, run);
    state.history.unshift(run);
    state.activeExplorerRunId = run.run_id;
    renderOverview();
  } catch (error) {
    notify(error.message);
  } finally {
    state.busy = false;
    el("run").lastElementChild.textContent = "Run verification";
    renderResult();
  }
}

/* Guided Demo Mode */
function renderDemoBanner() {
  const banner = el("demo-banner");
  banner.hidden = !state.demoActive;
  if (!state.demoActive) return;
  const step = DEMO_STEPS[state.demoStep];
  el("demo-step-title").textContent = step.title;
  el("demo-step-desc").textContent = step.desc;
  el("demo-action").textContent = step.actionLabel;
  el("demo-prev").disabled = state.demoStep === 0;
  el("demo-next").disabled = state.demoStep === DEMO_STEPS.length - 1;

  const track = el("demo-track");
  track.replaceChildren(
    ...DEMO_STEPS.map((s, idx) => {
      const btn = node("button", "demo-pill" + (idx === state.demoStep ? " active" : ""), `${idx + 1}. ${s.title.split(": ")[1]}`);
      btn.type = "button";
      btn.addEventListener("click", () => {
        state.demoStep = idx;
        renderDemoBanner();
      });
      return btn;
    })
  );
}

/* Event Bindings */
document.querySelectorAll("[data-view]").forEach((button) => {
  button.addEventListener("click", () => show(button.dataset.view));
});
document.querySelectorAll("[data-tab]").forEach((button) => {
  button.addEventListener("click", () => {
    state.tab = button.dataset.tab;
    document.querySelectorAll("[data-tab]").forEach((tab) => {
      tab.setAttribute("aria-pressed", String(tab.dataset.tab === state.tab));
      el(tab.dataset.tab + "-pane").hidden = tab.dataset.tab !== state.tab;
    });
  });
});
document.querySelectorAll("dialog .close").forEach((button) => {
  button.addEventListener("click", () => button.closest("dialog").close());
});
document.querySelectorAll("[data-res-filter]").forEach((pill) => {
  pill.addEventListener("click", () => {
    state.resFilter = pill.dataset.resFilter;
    renderResultsExplorer();
  });
});
document.querySelectorAll("[data-contract-group]").forEach((pill) => {
  pill.addEventListener("click", () => {
    state.contractGroup = pill.dataset.contractGroup;
    renderContractTable();
  });
});

el("res-search").addEventListener("input", (e) => {
  state.resSearch = e.target.value;
  renderResultsExplorer();
});
el("res-run-select").addEventListener("change", (e) => {
  state.activeExplorerRunId = e.target.value;
  state.expandedCases.clear();
  renderResultsExplorer();
});
el("res-download-json").addEventListener("click", () => {
  const run = getExplorerRun();
  if (run) download(`legacylens-${run.run_id}.json`, JSON.stringify(run, null, 2), "application/json");
});
el("res-download-html").addEventListener("click", () => {
  const run = getExplorerRun();
  if (run) downloadHtmlReport(run);
});

el("ov-quick-verify").addEventListener("click", () => show("workbench"));
el("ov-open-results").addEventListener("click", () => show("results"));
el("ov-view-history").addEventListener("click", () => show("history"));
el("ov-start-demo").addEventListener("click", () => {
  state.demoActive = true;
  state.demoStep = 0;
  renderDemoBanner();
});
el("demo-toggle").addEventListener("click", () => {
  state.demoActive = !state.demoActive;
  renderDemoBanner();
});
el("demo-close").addEventListener("click", () => {
  state.demoActive = false;
  renderDemoBanner();
});
el("demo-prev").addEventListener("click", () => {
  if (state.demoStep > 0) {
    state.demoStep--;
    renderDemoBanner();
  }
});
el("demo-next").addEventListener("click", () => {
  if (state.demoStep < DEMO_STEPS.length - 1) {
    state.demoStep++;
    renderDemoBanner();
  }
});
el("demo-action").addEventListener("click", async () => {
  await DEMO_STEPS[state.demoStep].run();
});

el("run").addEventListener("click", runVerification);
el("filter").addEventListener("click", () => {
  state.filter = !state.filter;
  renderMatrix();
});
el("wb-to-explorer").addEventListener("click", () => {
  const run = state.candidate && state.results.get(state.candidate.id);
  if (run) openRunInExplorer(run);
});
el("patch-download").addEventListener("click", () => {
  download(`invoice-${state.candidate.id}.patch`, state.candidate.diff, "text/plain");
});
el("evidence").addEventListener("click", () => {
  const run = state.results.get(state.candidate.id);
  if (run) download(`legacylens-${run.run_id}.json`, JSON.stringify(run, null, 2), "application/json");
});
el("report-html").addEventListener("click", () => {
  const run = state.results.get(state.candidate.id);
  if (run) downloadHtmlReport(run);
});
el("report-print").addEventListener("click", () => window.print());
el("explain-btn").addEventListener("click", generateReviewNotes);

el("contract-download").addEventListener("click", () => {
  if (!state.workspace) return;
  const record = {
    contract_version: state.workspace.contract_version,
    frozen_sha256: state.workspace.contract_hash,
    rules: state.workspace.contract_rules,
    cases: state.workspace.cases,
  };
  download("invoice-contract-summary.json", JSON.stringify(record, null, 2), "application/json");
});

el("probe-open").addEventListener("click", () => {
  if (!state.candidate) return;
  el("probe-result").replaceChildren();
  el("probe-dialog").showModal();
});
el("probe-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  const target = el("probe-result");
  target.textContent = "Comparing in isolated subprocesses…";
  try {
    const probeRes = await request("/api/probe", {
      recipe: state.candidate.id,
      amount: el("probe-amount").value,
      quantity: Number(el("probe-quantity").value),
    });
    target.replaceChildren(
      compareCards(probeRes.baseline, probeRes.candidate),
      node("p", "mt-8", probeRes.explanation || (probeRes.matches ? "Both observations match." : "The observations differ."))
    );
  } catch (error) {
    target.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

el("open-planner").addEventListener("click", () => {
  el("planner-result").replaceChildren();
  el("planner-dialog").showModal();
});
el("planner-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const button = event.submitter;
  button.disabled = true;
  const target = el("planner-result");
  target.textContent = "Requesting a recipe…";
  try {
    const suggestion = await request("/api/plan", { goal: el("goal").value });
    selectPlanById(suggestion.id);
    el("planner-dialog").close();
    notify(`${suggestion.model} suggested ${state.candidate.name}. Run verification to check the patch.`);
  } catch (error) {
    target.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

el("cus-load-bug").addEventListener("click", () => loadCustomSample(true));
el("cus-load-safe").addEventListener("click", () => loadCustomSample(false));
el("cus-base-file").addEventListener("change", (e) => handleFileUpload(e.target, el("cus-base-src"), el("cus-base-fname")));
el("cus-cand-file").addEventListener("change", (e) => handleFileUpload(e.target, el("cus-cand-src"), el("cus-cand-fname")));
el("cus-inspect").addEventListener("click", inspectCustomFunctions);
el("cus-run").addEventListener("click", runCustomVerification);
el("cus-open-explorer").addEventListener("click", () => {
  if (state.customRun) openRunInExplorer(state.customRun);
});
el("cus-json").addEventListener("click", () => {
  if (state.customRun) download(`legacylens-${state.customRun.run_id}.json`, JSON.stringify(state.customRun, null, 2), "application/json");
});
el("cus-html").addEventListener("click", () => {
  if (state.customRun) downloadHtmlReport(state.customRun);
});

el("history-clear").addEventListener("click", async () => {
  if (!state.history.length) return;
  await request("/api/history/clear", {});
  state.history = [];
  state.results.clear();
  state.activeExplorerRunId = null;
  renderHistory();
  renderOverview();
  renderCandidateCards();
  notify("Verification history cleared.");
});

async function initialize() {
  try {
    const workspace = await request("/api/workspace");
    state.workspace = workspace;
    state.history = Array.isArray(workspace.history) ? workspace.history : [];
    for (const run of state.history) {
      if (run.mode !== "custom" && run.candidate && run.candidate.id && !state.results.has(run.candidate.id)) {
        state.results.set(run.candidate.id, run);
      }
    }
    el("open-planner").hidden = !workspace.gemini;
    el("sidebar-runtime").textContent = workspace.runtime || "Local Python runner";
    el("sidebar-version").textContent = `LegacyLens v${workspace.tool_version || "2.0.0"}`;
    el("hash").textContent = "#" + workspace.contract_hash.slice(0, 8);
    el("hash").title = "Frozen contract SHA-256: " + workspace.contract_hash;
    if (workspace.custom_spec) {
      el("cus-isolation-desc").textContent = `${workspace.custom_spec.summary} ${workspace.custom_spec.limitations}`;
    }

    renderContract();
    loadCustomSample(true);
    select(workspace.plans[0]);
    show("overview");
  } catch (error) {
    notify("The workbench could not load. Restart the local server and refresh the page.");
  }
}

initialize();
