# Epic L — LLM research layer (v3.1)

| | |
|---|---|
| **Version** | v3.1 |
| **Total size** | ~3 weeks |
| **Depends on** | v1.1 (D6 rule-based baseline must exist first), v3.0 |
| **Gate to v4.0** | Red-flag screen beats the v1.1 rule-based baseline on a labelled set |

Requirements V31-01 through V31-08 in [VERSIONS.md](../VERSIONS.md). Deliberately last: an LLM
component is the one most likely to produce fluent, confident, wrong output, and it is only
trustworthy once there is a statistical harness — built in Epic G — to check it against, and a
rule-based baseline — built in [D6](V11-research-depth.md) — to beat.

**Hard boundary, restated because it is the most important line in this epic:** no LLM output may
size a position, approve an order, or set a risk limit. Everything here produces a *feature* or a
*flag* that flows into the same gauntlet as any other feature. The LLM is a research assistant,
never the arbiter — this is [PRD §7](../PRD.md)'s explicit design principle.

---

## L1 — Thai filing reader · L

**Objective.** Structured extraction from SET announcements: event type, entities, amounts, dates.

**Requirements.**
1. Input: raw announcement text from [B7](V11-research-depth.md)'s lake. Output: a typed record
   per announcement — event type (from a fixed taxonomy), named entities (people, companies,
   amounts), and any dates mentioned, with a confidence score.
2. **`knowledge_date` equals the announcement's `published_at`, never the extraction time.** The
   extraction can run today over a 2019 filing, but what the system "knew" is dated 2019 — this is
   the same discipline as every other table in [DATA-MODEL.md](../DATA-MODEL.md), applied to a new
   source.
3. Every extraction is tagged with the model ID, prompt version, and temperature used to produce
   it, stored alongside the output. Re-extraction with a new prompt version is a new row, not an
   overwrite — the same restatement discipline as [B6](V11-research-depth.md)'s fundamentals.
4. Batch processing with content-hash caching: re-running extraction on unchanged text costs
   nothing and produces the identical output.
5. Thai-language handling end to end; do not translate before extraction unless a translation step
   is itself versioned and cached like any other transformation.

**Acceptance.** A sample of 50 hand-labelled announcements shows extraction accuracy reported
explicitly (not asserted); `knowledge_date` on every extracted row matches the source
announcement's timestamp, not the run date; identical input text produces a cache hit, not a
re-call.

---

## L2 — LLM-assisted governance screen, benchmarked against the rule-based baseline · L

**Objective.** An LLM-based red-flag screen, evaluated head-to-head against
[D6](V11-research-depth.md)'s rule-based screen on a labelled set — and **not promoted unless it
wins**.

**Requirements.**
1. Build a labelled evaluation set first: historical filings and announcements for companies with
   known outcomes, including the fraud cases named in [PRD §6](../PRD.md) (Stark Corp, Energy
   Absolute, More Corporation) and a matched sample of companies with no governance incident.
2. Run both screens over the same set. Report precision, recall, and F1 for each, plus the specific
   cases where they disagree — those disagreements are the most informative output of this task,
   independent of which screen wins.
3. **Promotion rule:** the LLM screen becomes the default only if it beats the rule-based baseline
   on the labelled set by a pre-registered margin, decided before running the comparison, not after
   seeing the numbers. If it does not win, that is a valid and complete result — record it in the
   registry (reusing [G4](G4-strategy-registry-gate.md)'s pattern of a real PASS/FAIL verdict, not
   a retry-until-favorable loop) and keep using the rule-based baseline.
4. The LLM screen's flags feed the same interface as the rule-based screen's, so a strategy spec
   references "the governance screen" without caring which implementation is currently active.
5. Cost-bounded: a token budget per evaluation run, enforced, not advisory.

**Acceptance.** A report showing both screens' precision/recall on the labelled set, produced
before any threshold tuning; the promotion decision recorded in the registry regardless of outcome.

---

## L3 — News and sentiment feature · M

**Objective.** A point-in-time sentiment feature from Thai financial news, held to the same leakage
standard as any price feature.

**Requirements.**
1. `knowledge_date` equals the article's publication timestamp. A same-day news feature must
   respect the same signal-lag discipline as every other feature in
   [D1](D1-feature-framework.md) — computed on day *t*, tradeable no earlier than *t+1*.
2. Passes the standard leakage harness from [D1](D1-feature-framework.md) exactly like a price or
   flow feature; there is no exemption for LLM-derived features.
3. Aggregation window and decay are parameters, part of `param_grid` robustness testing in
   [G3](G3-robustness-suite.md) like any other parameter.
4. Reports coverage: what fraction of universe-days have any news at all. Sparse coverage on
   illiquid mid-caps limits how useful this feature can be, and that limit should be visible, not
   discovered later.

**Acceptance.** Leakage harness passes; a feature computed from an article dated after the
as-of date is provably absent from the computation, using the same spy-reader pattern as
[E3](E3-backtest-core.md)'s sequencing test.

---

## L4 — LLM infrastructure: cost, caching, determinism, and the hard boundary · M

**Objective.** The shared plumbing every LLM component in this epic depends on, and the
enforcement mechanism for the boundary stated at the top of this file.

**Requirements.**
1. **Token budget per run**, configured and enforced — a run that would exceed budget stops and
   reports rather than continuing over budget.
2. **Caching by content hash** of (input text, prompt version, model ID, temperature). A cache hit
   is exact, never an approximation, and is the default path for any re-run over unchanged data.
3. **Determinism and versioning**: every LLM call anywhere in the system records model ID, prompt
   version, and temperature with its output. Changing a prompt is a new version, never a silent
   overwrite of prior extractions — this is what makes an LLM-derived table auditable the same way
   a restated fundamental is.
4. **The hard boundary, enforced in code, not just in this document:** an import-linter contract
   (extending [A1](A1-repo-scaffold.md)'s contracts) forbidding any import of an LLM module from
   `risk/`, `backtest/execution.py`, or the broker adapter in `K1`. A test asserts the contract is
   active and fails when a violating import is deliberately added, then reverted.
5. Batch processing utilities shared across L1–L3, so each does not reimplement rate limiting,
   retry, and budget tracking independently.

**Acceptance.** The import-linter contract blocks a deliberate test violation; a budget-exceeding
run stops cleanly and reports what was and was not completed; two runs over identical input,
prompt version, and model produce identical cached output.
