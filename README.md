# Supply-Chain AI Agent — Inventory Strategy Self-Iterating Agent

> Continuously monitors SKU performance, automatically re-computes inventory
> policies under hard plant constraints, back-tests every change with a
> Monte-Carlo simulation, pushes results to a real-time dashboard, and
> supports two-way human intervention — all changes land in an auditable ledger.

![CI](https://github.com/2568586452-ops/supply-chain-ai-agent/actions/workflows/ci.yml/badge.svg)
![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)
![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)

| Demo GIF placeholder — record one round (<10s) and drop it in `docs/assets/demo.gif` |
|---|

## What problem it solves

- Thousands of SKUs cannot be re-tuned manually — drift goes unnoticed until stockouts or dead stock appear.
- Generic LLMs can *write* the formulas but cannot compute reliably or *hold* constraints.
- Parameter changes must be provably better **before** they go live, and must be reversible and auditable.

## Architecture

```mermaid
flowchart LR
    A[ERP / WMS demand stream\n(simulator appends daily rows)] --> B[Calc Skills\ncv / eoq / safety stock / rop]
    B --> C[DSH Agent Orchestration\nscheduler → drift_monitor → optimizer → simulation → archive_push → manual_reflow]
    C --> D[Simulation Skill\nMonte-Carlo (s, S) backtest, 60 days]
    D -->|cost must drop, service must hold| E{sim pass?}
    E -->|yes| F[(MySQL ledger\nstrategy_version / sku_metric_snapshot\nmanual_constraint / operation_log)]
    E -->|no| G[circuit-break: flag for human review]
    F -->|WebSocket push, schema 1.0| H[Real-time dashboard\nheatmap / risk top-10 / SS & cost charts]
    H -->|natural-language intent| I[Manual reflow\nlock / unlock / override_param / open_capacity]
    I -->|constraints for next round| C
```

**Two hard rules of this architecture:**

1. **Computation and decision are separated.** Every number comes from a registered
   Skill (deterministic Python); the model never computes metrics by itself.
2. **The ledger is the single source of truth.** The dashboard only reads the ledger;
   interventions only write constraints. Kill either side and it recovers from the DB.

## Quick start

```bash
git clone https://github.com/2568586452-ops/supply-chain-ai-agent.git
cd supply-chain-ai-agent
cp skill-api/.env.example skill-api/.env    # fill in MySQL credentials
make install && make db-init && make api    # deps → schema → service on :8010
```

Then open the dashboard at <http://127.0.0.1:8010/dashboard/index.html>.
The built-in demand simulator starts a new optimization round every 10 s
(`SIM_AUTO=0` in `.env` to disable), so the dashboard is alive immediately.
To trigger one round manually: `make demo`.

More targets: `make test` (unit tests, no DB), `make lint` (ruff), `make ci`.

## Key design decisions

- **Computation / decision split** — all numerics come from Skills; the model is a router, not a calculator.
- **Constraint priority chain** — human lock > plant hard constraint (`GLOBAL_MIN_SERVICE_LEVEL`) > rule template; enforced twice (monitor layer filters locked SKUs, optimizer re-validates against the freshest DB values).
- **Circuit breaker** — a policy change that fails Monte-Carlo validation is *never* applied; it is flagged `alert` on the dashboard for human review.
- **Human reflow with teeth** — locks require `expire_at` (auto-release + alert), updates use optimistic locking (`WHERE version=?`, stale writers get 409), every action lands in `operation_log` with before/after values and operator.
- **Fair backtests** — old and new policies are simulated on the *same* demand sequence, seed fixed for reproducibility.
- **Auditable** — every strategy change records trigger reason, old/new parameters, cost delta and simulation verdict.

## Project structure

```text
├── skill-api/          FastAPI service: calc skills, round engine, WS push, manual reflow, intent router
├── agents/             Prompt definitions for the six orchestration agents (scheduler, drift_monitor, ...)
├── .dsh/skills/        DSH skill registration manifests (calc / simulation / optimization)
├── workflow/           DSH workflow YAML (cron-triggered pipeline)
├── dashboard/          ECharts dashboard (static, served by skill-api; WS client with reconnect & snapshot re-pull)
├── db/                 MySQL schema (5 ledger tables) + apply script
├── data/               Synthetic demand dataset (12 SKUs × 60 days, seeded drift & dead-stock profiles)
├── scripts/            Demo helpers
├── tests/              Unit tests: SS math, sim arrival timing, constraint feasibility, intent routing
└── .github/            CI workflow, issue templates, PR template
```

## Acceptance metrics

The full end-to-end suite (`skill-api/acceptance_test.py`, 29 checks) covers:

| Area | Verified behavior |
|---|---|
| Real-time push | Aggregated payload per batch (no per-SKU spam), ISO-8601 timestamps, snapshot rebuild on reconnect |
| Drift → retune | mean drift ±15% / volatility +50% thresholds, same-sequence A/B backtest, cost-down + service-hold gate |
| Manual reflow | lock requires expiry, auto-release, optimistic-lock 409, override param lands exactly, two-layer constraint check |
| Audit trail | `operation_log` before/after + operator for every mutation |
| Intent router | NL commands, colloquial SKU references ("06" → SKU-006), concept lookup, chitchat rejection, clarify-not-guess |

Unit tests (CI, no DB required) target the three historically error-prone spots:
safety-stock z-value & √LT scaling, in-transit order arrival timing, and
constraint feasibility after clipping.

## Roadmap

- [x] Calc & simulation skills (cv / EOQ / safety stock / ROP; Monte-Carlo backtest)
- [x] Six-agent orchestration with two-layer constraint checking
- [x] Real-time dashboard (WebSocket push + snapshot recovery)
- [x] Human-in-the-loop reflow (lock / unlock / override / capacity, optimistic locking)
- [x] Natural-language intent entry layer
- [ ] Multi-warehouse transfer policies
- [ ] S&OP conflict resolution
- [ ] Replace rule-based intent classifier with LLM behind the same routing contract

## Data & privacy notice

All demo data (`data/mock_sku_demand.csv`) is **programmatically generated** —
SKU ids, demand series and lead times are synthetic and do not represent any
real company. `.env` is git-ignored; only `.env.example` with placeholders is committed.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Branch naming: `feat/*`, `fix/*`;
commits follow [Conventional Commits](https://www.conventionalcommits.org/).

## License

[MIT](LICENSE) — free for commercial and personal use.
