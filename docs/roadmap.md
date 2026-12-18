# SimulateAI Roadmap

## Portfolio v1 — implemented

- Canonical, versioned simulation result across live completion, reload, history, export, and share.
- Private-by-default owner capabilities and revocable read-only sharing.
- Sequenced WebSocket replay, polling snapshot recovery, and explicit schema-approval modes.
- Durable SQLite quota with separate demo/BYOK limits.
- Webhook feature flag, admin management, HMAC signing, HTTPS/public-network validation, and tracked shutdown.
- Credential/resource cleanup, retention maintenance, readiness/liveness endpoints, and sanitized provider failures.
- React 19 frontend quality gates, backend unit suite, Ruff runtime lint, GitHub Actions, and multi-stage non-root Docker image.
- Headless core simulation engine extracted into `src/engine/` and runtime bundles moved to `data/runs/`.
- Architecture, methodology, security, and limitations documentation.

## v2 — Auditable Decision Stress-Tester (in progress)

Positioning: *An open-source, auditable decision stress-tester — turn any proposal into an adversarial stakeholder debate backed by deterministic fragility metrics, not just AI opinions.*

### Phase 0 — Benchmark v2 & Baseline
- **Done:** Cross-domain suite of 15 YAML scenarios in `tests/benchmark/` (60% product/pricing/strategy; 40% engineering RFC, ID/SEA policy, operations) covering controls, hidden flaws, iteration trios, hard red-lines, framing pairs, minority fact-holders, missing data, buzzword traps, resource limits, and bilingual ID/EN cases.
- **Done:** Deterministic Tier A checks, verbatim-quote Tier B judge audit, and fair single-call Direct LLM baseline runner.
- **Next:** Run the initial live baseline against the unmodified engine to collect concrete failure evidence before changing simulation logic.

### Phase 1 — Core Engine Upgrade (benchmark-driven)
- Fix measured baseline weaknesses: verdict calibration (avoid default devil's-advocate bias), hard red-line compliance, rhetoric/cosmetic-rewrite and framing invariance, missing-data flagging, and numeric grounding.
- Harden native structured outputs and pipeline reliability across providers.
- Add first-class proposal revision comparison (v1 vs v2) and claim-to-proposal evidence traceability.

### Phase 2 — Frontend Decision Audit Workspace
- Upgrade input UX for structured RFC/proposal paste and upload.
- Surface deterministic fragility metrics, hard red-line alerts, and clickable claim-to-quote audit trails.
- Add side-by-side v1 vs v2 revision diff views.
- Add Playwright E2E smoke tests with a fake provider so browser checks never spend API quota.

## Later — Multi-Tenant Product

These are deliberately outside v2:

- OAuth/accounts, organizations, RBAC, account recovery, and formal audit logs.
- PostgreSQL, object storage, Redis/durable queue, and distributed event delivery.
- Multi-replica deployment, resumable jobs, idempotent workers, and durable webhook retries/dead letters.
- Billing, tier enforcement, team workspaces, and product analytics.
- Backup/restore automation, SLOs, alerting, load/chaos testing, and formal security review.

## Release principle

Benchmark-first: every core engine change must show measurable gains on Benchmark v2 without regressing control or paired invariance cases. Correctness, auditability, privacy, and honest limitations take priority over agent count or feature breadth.
