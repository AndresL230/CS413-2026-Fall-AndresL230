// Test-run logic. Pure: no DOM, no fetch. The interpret function is injected.
//
// A run works on a frozen SNAPSHOT of the cases taken when it starts. Every
// result carries the case id, the exact source that was sent, and the
// expectation it was judged against, so later edits cannot change or
// mislabel a result.

// verdicts: "pass" | "fail" | "error" | "timeout" | "environment" | "cancelled"

export function describeExpected(expected) {
  if (expected.kind === "value") return `value ${JSON.stringify(expected.value)}`;
  return expected.category === "syntax" ? "a syntax error" : "a type error";
}

export function describeOutcome(outcome) {
  switch (outcome.status) {
    case "value":
      return `value ${JSON.stringify(outcome.value)} : ${outcome.type}`;
    case "syntax_error": {
      const at = outcome.line ? ` (line ${outcome.line}, column ${outcome.column})` : "";
      return `syntax error: ${outcome.message}${at}`;
    }
    case "type_error":
      return `type error: ${outcome.message}`;
    case "runtime_error":
      return `runtime error (${outcome.kind}): ${outcome.message}`;
    case "timeout":
      return outcome.where === "server"
        ? `timed out after ${outcome.seconds} s on the LAMBDA3 server ` +
          "(the program may be slow, not necessarily looping)"
        : `no answer from LAMBDA3 within ${outcome.seconds} s`;
    case "rejected":
      return `LAMBDA3 refused to run it: ${outcome.message}`;
    case "environment":
      return `could not run: ${outcome.message}`;
    case "cancelled":
      return "not run: the run was stopped";
    default:
      return `unknown outcome ${String(outcome.status)}`;
  }
}

// Compare one outcome with one expectation. Exact rules: API.md §12.
export function judge(expected, outcome) {
  const got = describeOutcome(outcome);
  const want = describeExpected(expected);
  switch (outcome.status) {
    case "value":
      if (expected.kind === "value" && outcome.value === expected.value) {
        return { verdict: "pass", reason: `returned ${got}` };
      }
      if (expected.kind === "value") {
        return { verdict: "fail", reason: `expected ${want}, got ${got}` };
      }
      return { verdict: "fail", reason: `expected ${want}, but it ran and returned ${got}` };
    case "syntax_error":
    case "type_error": {
      const category = outcome.status === "syntax_error" ? "syntax" : "type";
      if (expected.kind === "error" && expected.category === category) {
        return { verdict: "pass", reason: got };
      }
      return { verdict: "fail", reason: `expected ${want}, got ${got}` };
    }
    case "runtime_error":
    case "rejected":
      return { verdict: "error", reason: `expected ${want}, got ${got}` };
    case "timeout":
      return { verdict: "timeout", reason: got };
    case "cancelled":
      return { verdict: "cancelled", reason: got };
    default:
      return { verdict: "environment", reason: got };
  }
}

function freezeCase(c) {
  return Object.freeze({
    id: c.id,
    name: c.name,
    source: c.source,
    expected: Object.freeze({ ...c.expected }),
  });
}

// Runs cases one at a time. A failure, error, or thrown exception in one
// case never stops the others. Returns the list of results.
export async function runCases(cases, interpret, { signal, onStart, onResult } = {}) {
  const snapshot = cases.map(freezeCase);
  const results = [];
  for (const c of snapshot) {
    let outcome;
    if (signal?.aborted) {
      outcome = { status: "cancelled" };
    } else {
      onStart?.(c);
      try {
        outcome = await interpret(c.source, { signal });
      } catch (err) {
        outcome = { status: "environment", message: `client error: ${err?.message ?? err}` };
      }
    }
    const result = Object.freeze({
      caseId: c.id,
      caseName: c.name,
      source: c.source,
      expected: c.expected,
      outcome,
      ...judge(c.expected, outcome),
    });
    results.push(result);
    onResult?.(result);
  }
  return results;
}

// Is a result still about the case as it is now?
//   "current"  same id, same source, same expectation
//   "edited"   the case's source or expectation changed after the run
//   "deleted"  no case with that id any more
export function freshness(result, currentCases) {
  const now = currentCases.find((c) => c.id === result.caseId);
  if (!now) return "deleted";
  const same = now.source === result.source &&
    JSON.stringify(now.expected) === JSON.stringify(result.expected);
  return same ? "current" : "edited";
}

export function summarize(results) {
  const counts = { total: results.length, pass: 0, fail: 0, error: 0, timeout: 0,
                   environment: 0, cancelled: 0 };
  for (const r of results) counts[r.verdict] += 1;
  return counts;
}
