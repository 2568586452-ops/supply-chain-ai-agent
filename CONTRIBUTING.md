# Contributing

Thanks for your interest in contributing! This project follows standard
open-source conventions to keep reviews fast and history clean.

## Local development

```bash
cp skill-api/.env.example skill-api/.env   # fill in your MySQL credentials
make install        # runtime deps
make db-init        # create the five ledger tables
make api            # start the service on :8010
make test           # unit tests (no DB required)
make lint           # ruff static checks
```

Please make sure `make lint` and `make test` pass before opening a PR — CI runs
exactly these two steps.

## Branch & commit conventions

| Item | Convention | Example |
|---|---|---|
| Main branch | `main` stays runnable; no direct pushes, PRs only | protected branch |
| Feature branch | `feat/` + short description | `feat/optimizer-constraint-check` |
| Fix branch | `fix/` + short description | `fix/sim-pipeline-arrival` |
| Commit message | `type(scope): description` | `feat(sim): in-transit arrival queue` |
| Commit granularity | one logical change per commit | don't mix formatting with features |
| Version tags | `vMAJOR.MINOR.PATCH` | `v0.1.0` first runnable release |

Accepted commit types: `feat`, `fix`, `docs`, `test`, `refactor`, `ci`, `chore`.

## Pull requests

1. Keep PRs small and focused; reference the related issue.
2. New numerics must come from a Skill — never inline model-computed values.
3. Changes to the simulation or constraint logic must add/adjust unit tests in `tests/`.
4. Never commit secrets: `.env` is git-ignored; use `.env.example` placeholders only.

## Reporting issues

Use the issue templates (bug / feature / deployment). For deployment problems,
include your OS, Python version and the failing command output.
