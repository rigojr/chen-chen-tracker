# chen-chen-tracker

Personal tooling to understand how money is being spent.

The first tool is a **bank statement processor**: it reads a bank statement PDF plus a
bank-specific JSON config and produces a normalized transactions CSV. The processor is
config-driven, so new banks are added by writing a config — not by changing code.

## Quick start

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt

./.venv/bin/python src/process_statement.py \
    --config config/bac.json \
    --statement statements/<your-statement>.pdf
```

Output lands in `output/<statement-name>.csv`. See [CLAUDE.md](CLAUDE.md) for the config
schema, CSV columns, and architecture.

Statements and output are gitignored (private financial data); bank configs are committed.
