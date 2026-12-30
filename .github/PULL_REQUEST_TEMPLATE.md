## Summary

Briefly describe what changed and why.

## Checklist

- [ ] Tests added/updated and `python -m unittest discover -s tests -q` passes
- [ ] `python -m pip check` passes
- [ ] `python -m compileall -q app scripts tests` passes
- [ ] `ruff check app scripts tests` passes
- [ ] No `.env`, API keys, tokens, databases, `data/`, or personal paths in the diff
- [ ] Backwards-compatible with existing SQLite DB and `.env.example` / `.env.server.example`
- [ ] Any accuracy/evaluation claims match measured data (no inflated numbers)
