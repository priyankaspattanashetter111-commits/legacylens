"use strict";

const el = (id) => document.getElementById(id);
const state = { workspace: null, candidate: null, results: new Map(), history: [], tab: "diff", filter: false, busy: false };
const verdicts = {
  blocked: ["×", "Patch blocked", "At least one observed behavior changed.", ""],
  review_ready: ["✓", "Ready for review", "All frozen cases matched the baseline.", "good"],
  review_required: ["!", "Baseline needs review", "The reference changed or disagreed with the contract.", "wait"],
};

function node(tag, className, content) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (content !== undefined) element.textContent = content;
  return element;
}

async function request(path, body) {
  const response = await fetch(path, body === undefined ? {} : {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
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
  if (view === "history") renderHistory();
}

function select(candidate) {
  state.candidate = candidate;
  state.filter = false;
  notify();
  document.querySelectorAll("[data-candidate]").forEach((button) => {
    button.setAttribute("aria-pressed", button.dataset.candidate === candidate.id);
  });
  el("patch-download").disabled = false;
  renderDiff();
  renderResult();
}

function renderDiff() {
  const lines = [];
  let baseline = 0;
  let candidate = 0;
  let added = 0;
  let removed = 0;
  for (const line of state.candidate.diff.trimEnd().split("\n").slice(2)) {
    const range = line.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    const kind = range ? "hunk" : line[0] === "+" ? "add" : line[0] === "-" ? "del" : "";
    if (range) {
      baseline = Number(range[1]);
      candidate = Number(range[2]);
    }
    if (kind === "add") added++;
    if (kind === "del") removed++;
    const row = node("div", "diff-line " + kind);
    row.append(node("span", "line-no", range || kind === "add" ? "" : baseline++),
      node("span", "line-no", range || kind === "del" ? "" : candidate++),
      node("code", "", line));
    lines.push(row);
  }
  el("diff").replaceChildren(...lines);
  el("diff").scrollTop = 0;
  el("diff-stats").textContent = "+" + added + " / −" + removed;
}

function output(observation) {
  return observation.error || observation.return;
}

function compare(before, after) {
  const comparison = node("div", "compare");
  for (const [label, observation] of [["Baseline", before], ["Candidate", after]]) {
    const card = node("div", label === "Candidate" && JSON.stringify(before) !== JSON.stringify(after) ? "changed" : "");
    card.append(node("small", "", label), node("strong", "", output(observation)));
    if (observation.message) card.append(node("small", "detail", observation.message));
    comparison.append(card);
  }
  return comparison;
}

function resultTable(rows, replay) {
  const table = node("table");
  const head = table.createTHead().insertRow();
  for (const text of replay ? ["Case", "Baseline", "Candidate"] : ["Case", "Category", "Amount", "Qty", "Expected"]) {
    const header = node("th", "", text);
    header.scope = "col";
    head.append(header);
  }
  const body = table.createTBody();
  for (const row of rows) {
    const tr = body.insertRow();
    if (replay && !row.matches) tr.className = "changed";
    tr.insertCell().append(node("strong", "", row.label));
    if (replay) {
      for (const observed of [row.baseline, row.candidate]) {
        const cell = tr.insertCell();
        cell.append(node("code", "", output(observed)));
        if (observed.message) cell.title = observed.message;
      }
    } else {
      [row.group, row.amount, String(row.quantity), output(row.expected)].forEach((value) => {
        tr.insertCell().append(node("code", "", value));
      });
    }
  }
  return table;
}

function renderResult() {
  const run = state.results.get(state.candidate.id);
  el("evidence").disabled = !run;
  el("run").disabled = state.busy;
  el("replay-count").textContent = run ? String(run.counts.cases) : "";
  el("footer-runtime").textContent = run ? run.runtime + " / local runner" : "Python / offline recipes";
  const result = el("result");
  result.replaceChildren();
  if (!run) {
    const empty = node("div", "empty");
    empty.append(node("span", "", "◎"), node("h3", "", "Ready to replay"),
      node("p", "", "Run the frozen invoice cases to check returned values and exceptions."));
    result.append(empty);
    renderMatrix();
    return;
  }
  const [icon, title, detail, tone] = verdicts[run.verdict];
  const banner = node("div", "verdict " + tone);
  const caption = node("div");
  caption.append(node("strong", "", title), node("p", "", detail));
  banner.append(node("strong", "", icon), caption);
  const metrics = node("div", "metrics");
  const counts = run.counts;
  for (const [label, amount] of [["Cases replayed", counts.cases], ["Matching", counts.matches],
    counts.baseline_failures ? ["Baseline issues", counts.baseline_failures] : ["Changed", counts.mismatches]]) {
    const item = node("div");
    item.append(node("strong", "", amount), node("small", "", label));
    metrics.append(item);
  }
  result.append(banner, metrics);
  const witness = node("div", "witness");
  const example = run.counterexample;
  if (example) {
    witness.append(node("h3", "", "Counterexample"), node("p", "", example.label + " / " + example.id),
      node("code", "", "invoice(" + JSON.stringify(example.amount) + ", " + example.quantity + ")"),
      compare(example.baseline, example.candidate));
    if (run.candidate.id !== "modern") {
      const repair = node("button", "link", "Try the typed refactor →");
      repair.addEventListener("click", () => {
        select(state.workspace.plans.find((item) => item.id === "modern"));
        runVerification();
      });
      repair.disabled = state.busy;
      witness.append(repair);
    }
  } else {
    witness.append(node("h3", "", title === "Ready for review" ? "Maintainer decision" : "Inspect the replay results"),
      node("p", "", title === "Ready for review" ?
        "Review the diff and export the evidence before deciding whether to merge." :
        "Resolve the baseline issues before treating the replay as evidence."));
  }
  result.append(witness);
  renderMatrix();
}

function renderMatrix() {
  const run = state.results.get(state.candidate.id);
  const matrix = el("matrix");
  el("filter").disabled = !run;
  el("filter").setAttribute("aria-pressed", state.filter);
  el("filter").textContent = state.filter ? "Show all cases" : "Show differences";
  const rows = run ? run.results.filter((row) => !state.filter || !row.matches) : [];
  const empty = node("div", "history-row", run ? "Every observed outcome matched." : "Run verification to see the replay results.");
  matrix.replaceChildren(rows.length ? resultTable(rows, true) : empty);
}

function renderHistory() {
  const history = el("run-history");
  if (!state.history.length) {
    history.replaceChildren(node("div", "history-row", "No runs yet. Start in the workbench."));
    return;
  }
  history.replaceChildren(...state.history.map((run) => {
    const row = node("div", "history-row");
    const caption = node("div");
    caption.append(node("strong", "", run.candidate.name),
      node("p", "", verdicts[run.verdict][1] + " / " + run.run_id + " / " +
        run.counts.matches + " of " + run.counts.cases + " matched"));
    const button = node("button", "secondary", "Open result");
    button.addEventListener("click", () => {
      state.results.set(run.candidate.id, run);
      select(run.candidate);
      show("workbench");
    });
    row.append(caption, button);
    return row;
  }));
}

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
    if (!el("history-view").hidden) renderHistory();
  } catch (error) {
    notify(error.message);
  } finally {
    state.busy = false;
    el("run").lastElementChild.textContent = "Run verification";
    renderResult();
  }
}

document.querySelectorAll("[data-view]").forEach((button) => {
  button.addEventListener("click", () => show(button.dataset.view));
});
document.querySelectorAll("[data-tab]").forEach((button) => {
  button.addEventListener("click", () => {
    state.tab = button.dataset.tab;
    document.querySelectorAll("[data-tab]").forEach((tab) => {
      tab.setAttribute("aria-pressed", tab.dataset.tab === state.tab);
      el(tab.dataset.tab + "-pane").hidden = tab.dataset.tab !== state.tab;
    });
  });
});
document.querySelectorAll("dialog .close").forEach((button) => {
  button.addEventListener("click", () => button.closest("dialog").close());
});
el("run").addEventListener("click", runVerification);
el("filter").addEventListener("click", () => { state.filter = !state.filter; renderMatrix(); });
el("patch-download").addEventListener("click", () => {
  download("invoice-" + state.candidate.id + ".patch", state.candidate.diff, "text/plain");
});
el("evidence").addEventListener("click", () => {
  const run = state.results.get(state.candidate.id);
  download("legacylens-" + run.run_id + ".json", JSON.stringify(run, null, 2), "application/json");
});
el("contract-download").addEventListener("click", () => {
  if (!state.workspace) return;
  const record = { frozen_sha256: state.workspace.contract_hash, cases: state.workspace.cases };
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
  target.textContent = "Comparing…";
  try {
    const probe = await request("/api/probe", {
      recipe: state.candidate.id, amount: el("probe-amount").value,
      quantity: Number(el("probe-quantity").value),
    });
    target.replaceChildren(compare(probe.baseline, probe.candidate),
      node("p", "", probe.matches ? "Both observations match." : "The observations differ."));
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
    select(state.workspace.plans.find((plan) => plan.id === suggestion.id));
    el("planner-dialog").close();
    notify(suggestion.model + " suggested " + state.candidate.name + ". Run verification to check the patch.");
  } catch (error) {
    target.textContent = error.message;
  } finally {
    button.disabled = false;
  }
});

async function initialize() {
  try {
    const workspace = await request("/api/workspace");
    state.workspace = workspace;
    el("open-planner").hidden = !workspace.gemini;
    el("hash").textContent = "#" + workspace.contract_hash.slice(0, 8);
    el("hash").title = "Frozen contract SHA-256: " + workspace.contract_hash;
    el("contract-hash").textContent = "SHA256 " + workspace.contract_hash.slice(0, 12);
    el("contract-hash").title = workspace.contract_hash;
    el("contract-table").append(resultTable(workspace.cases, false));
    for (const plan of workspace.plans) {
      const button = node("button", "candidate");
      button.dataset.candidate = plan.id;
      const category = node("span", "category", plan.category);
      const radio = node("span", "radio");
      radio.setAttribute("aria-hidden", "true");
      category.append(radio);
      button.append(category, node("strong", "", plan.name), node("small", "", plan.summary));
      button.addEventListener("click", () => select(plan));
      el("candidates").append(button);
    }
    select(workspace.plans[0]);
  } catch (error) {
    notify("The workbench could not load. Restart the local server and refresh the page.");
  }
}

initialize();
