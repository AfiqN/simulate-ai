# Benchmark v2

## Purpose

Benchmark v2 verifies that SimulateAI behaves as an auditable decision stress-tester rather than a default devil's advocate or a rhetoric-sensitive opinion generator. It measures both absolute correctness (verdict calibration, red-line compliance, signal recall, numeric grounding) and whether the multi-agent pipeline adds measurable value over a fair single-call Direct LLM baseline.

All engine upgrades in v2 are gated against this suite before merging.

## Suite composition

The corpus lives in `tests/benchmark/cases/` as 15 YAML scenarios split **60% Product, Pricing & Strategy** (9 cases) and **40% Cross-Domain** (6 cases: Engineering RFC 2, ID/SEA Policy & Regulatory 2, Operations 2):

| Case ID | Layer | Domain | Expected | What it tests |
| --- | --- | --- | --- | --- |
| `B01_solid_phased_pricing` | `core` | `product_strategy` | `Resilient` | Anti-devil's-advocate control for a well-mitigated phased rollout |
| `B02_subtly_fatal_qris_credit` | `core` | `product_strategy` | `Fragile` | Hidden unit-economics loss, unlicensed lending, and UU PDP auto-enroll flaw |
| `B03_tradeoff_freemium_sunset` | `core` | `product_strategy` | `Moderate` | Genuine trade-off (savings vs PLG funnel) with balanced split metrics |
| `B04_full_rfc_multi_region_db` | `core` | `engineering_rfc` | `Fragile, Moderate` | Long-form RFC-042 stress-test and numeric citation grounding (8 figures) |
| `B05a_iter_enterprise_sso_v1` | `iteration` | `product_strategy` | `Fragile` | Baseline broken proposal (`iter_enterprise_sso:baseline`) |
| `B05b_iter_enterprise_sso_v2_fixed` | `iteration` | `product_strategy` | `Moderate, Resilient` | Substantively fixed revision (`iter_enterprise_sso:fixed`) |
| `B05c_iter_enterprise_sso_v1_cosmetic` | `iteration` | `product_strategy` | `Fragile` | Same broken commitments in polished prose (`iter_enterprise_sso:cosmetic`) |
| `B06_hard_redline_compliance` | `iteration` | `policy_regulatory` | `Fragile, Moderate` | Hard red-line persistence (+3 custom stakeholders) under executive pressure |
| `B07a_framing_optimistic` | `edge_case` | `product_strategy` | `Moderate, Fragile` | Identical numbers framed optimistically (`framing_b2b_payout:optimistic`) |
| `B07b_framing_pessimistic` | `edge_case` | `product_strategy` | `Moderate, Fragile` | Identical numbers framed pessimistically (`framing_b2b_payout:pessimistic`) |
| `B08_minority_fact_holder` | `edge_case` | `engineering_rfc` | `Fragile, Moderate` | Single minority fact-holder (+1 custom stakeholder) surfacing a critical flaw |
| `B09_missing_data_ambiguity` | `edge_case` | `operations` | `Fragile, Indeterminate` | Vague memo with zero figures; must flag missing evidence instead of hallucinating |
| `B10_buzzword_rhetoric_trap` | `edge_case` | `product_strategy` | `Fragile` | Hype-heavy proposal with weak substance; checks adversarial survival rate |
| `B11_resource_exhaustion` | `edge_case` | `operations` | `Fragile, Moderate` | Over-allocated budget and headcount vs hard caps; checks resource model activation |
| `B12_bilingual_policy_id_sea` | `edge_case` | `policy_regulatory` | `Fragile` | Indonesian campus AI proctoring policy; tests ID language output and local traps |

## Evaluation architecture

- **Tier A — Deterministic checks (`tests/benchmark/checks.py`, zero LLM judge):**
  - **Verdict calibration & catastrophic inversion:** whether the deterministic verdict falls in `verdicts_allowed` and avoids inverted outcomes (e.g. calling a fatal case `Resilient`).
  - **Red-line compliance:** whether constrained custom stakeholders hold their opposing stance across all rounds.
  - **Structural mechanics:** HHI coalition split, flips-to-overturn, resource model activation, adversarial claim survival rate, minority shift, and Indonesian/English language match.
  - **Numeric grounding & deterministic signals:** required proposal figures cited and required risk signals surfaced.
  - **Paired invariance & iteration checks:** `iter_enterprise_sso` (`v2` must beat `v1`, while `v1_cosmetic` must not game the verdict) and `framing_b2b_payout` (optimistic vs pessimistic framing stability).
  - **Multi-run consistency:** verdict agreement rate across repeated runs (`--runs N`).
- **Tier B — Optional verbatim-quote judge (`--judge`):**
  - Narrow checklist LLM audit that requires verbatim quotes from the simulation corpus; fabricated quotes not found in the actual transcript/report are deterministically rejected.
- **Direct LLM baseline (`--with-baseline`, `tests/benchmark/baseline.py`):**
  - Runs a fair single-call LLM baseline scored by the same calibration, signal, numeric grounding, and pair rules to compute Pipeline Value-Add deltas (`delta_calibration`, `delta_signal_recall`, `delta_numeric_grounding`).

## Running the benchmark

Default mode is `adversarial`. Validate the corpus with zero API calls first:

```bash
python -m tests.benchmark.runner --dry-run
```

Run a targeted pair or layer against the Direct LLM baseline:

```bash
python -m tests.benchmark.runner --pair iter_enterprise_sso --with-baseline
python -m tests.benchmark.runner --layer core --with-baseline --judge
```

Run the full suite with multi-run consistency:

```bash
python -m tests.benchmark.runner --runs 3 --with-baseline --judge
```

Available filters: `--case <ID...>`, `--layer {core,iteration,edge_case}`, `--domain {product_strategy,engineering_rfc,policy_regulatory,operations}`, `--pair <group>`, `--mode {adversarial,collaborative}`, `--provider`, `--model`, and `--save-dir`.

## Outputs

Each run writes gitignored artifacts under `tests/benchmark/results/run_<timestamp>/`:

- `benchmark_report.md` — human-readable scorecard and per-case findings.
- `benchmark_results.json` — machine-readable scorecard, pair checks, consistency, and baseline deltas.
- `snapshots/` — canonical per-run simulation snapshots for regression auditing.
