---
name: Deployment issue
about: Setup, database, environment or "it won't start" problems
title: "[deploy] "
labels: deployment
---

## What you tried

Command(s) run, e.g. `make install && make db-init && make api`.

## Failure output

```
paste the error here (redact credentials!)
```

## Environment

- OS:
- Python version:
- MySQL reachable? (try `make db-init` and paste output)
- `.env` values present? (list the *keys* only, never values)

## Checklist

- [ ] `cp skill-api/.env.example skill-api/.env` done and DB credentials filled
- [ ] MySQL service is running and reachable on the configured host/port
- [ ] `make db-init` reports the five tables created
