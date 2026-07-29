# Chen Chen Tracker

Personal tooling to **understand how money is being spent**. The idea is a small suite
of composable tools; this repo starts with the first one: a **bank statement processor**.

## Architecture

Each supported bank has its own JSON config in `config/` that describes how to read that
bank's statement layout (summary fields, transaction line format, currency symbols, etc.).
The processor script is **bank-agnostic** — supporting a new bank means writing a new
config, not changing code.

```
chen-chen-tracker/
  config/<bank>.json         # committed — per-bank parsing rules (e.g. config/bac.json)
  statements/*.pdf           # gitignored — private input statements
  input/*.pdf                # gitignored — private input statements (bulk drop-off)
  output/*.csv               # gitignored — generated transaction CSVs
  src/process_statement.py   # the config-driven processor
  requirements.txt           # pdfplumber
```

A bank that changed its statement layout over time gets **one config per layout**
(`bac.json`, `bac_legacy.json`) rather than one regex serving both — pick the config that
matches the statement you are processing.

## Setup

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
```

## Usage

```bash
./.venv/bin/python src/process_statement.py \
    --config config/bac.json \
    --statement statements/EstadoCta_..._4208.pdf \
    [--output output/]
```

Writes `output/<statement_name>.csv` and prints a self-verifying run summary (transaction
count, per-currency charges/credits/net, and the statement balance for reconciliation).

### Output CSV columns

`statement_cut_date, transaction_date, reference, description, amount, currency,
card_last4, cardholder, account_last4, source_file`

- Amounts are signed: **positive = charge, negative = credit/payment** (e.g. `PAGO RECIBIDO`).
- `card_last4` / `cardholder` attribute each transaction to the physical sub-card
  (e.g. primary vs an additional cardholder like `VERONICA/HEVIA`).

## Bank config schema

A bank config (see `config/bac.json`) has:

- `currency_symbols` — map of symbol → ISO currency (`{"$": "USD", "₡": "CRC"}`).
- `default_currency`, `month_abbreviations` (localized, e.g. Spanish `ENE..DIC`).
- `summary` — `page`, `date_format`, and `fields`: name → regex whose **group 1** is the
  value, run against the summary page. A field not found there is retried against the rest
  of the statement, because some values are printed elsewhere (BAC puts `Total ITBMS` on
  the last page).
- `transactions`:
  - `line_regex` — named groups `date`, `reference`, `description`, `currency`, `amount`,
    `sign`. Transaction lines are date-anchored, so summary/total lines are ignored.
    `currency` is optional — a few fee lines print the amount with no symbol and fall back
    to `default_currency`. Amounts under one unit print without a leading zero (`$.89`),
    hence `[\d,]*` rather than `[\d,]+`.
  - `date_format` — `day/MON/year` (self-contained) or `MON/day` (legacy; the year is
    inferred from the statement cut date, so a `DIC` line on a January statement resolves
    to the previous year).
  - `card_marker_regex` (named group `card`) — a sub-card marker line like `****6444`.
  - `cardholder_regex` — an additional-cardholder name line following a card marker.
  - `thousands_sep`, `decimal_sep`, `credit_sign` — amount parsing.
  - `ignore_lines` — tokens matched at the **start** of a line to skip (e.g. `SALDO`).

## Supported banks

- **BAC** (BAC Credomatic credit card), two layouts:
  - `config/bac.json` — current layout (statements from Dec 2023 onward).
  - `config/bac_legacy.json` — layout used through Nov 2023: `MON/day` dates with no year,
    a reference that text extraction may split with a space, and full masked card markers
    (`4101-****-****-4208` instead of `************4208`).

  Verified against 54 statements (Apr 2022 – Jul 2026), 3,211 transactions. All 54
  reconcile exactly: `prior balance + net transactions + ITBMS = closing balance`.

### Reconciliation notes

- **ITBMS** (Panama sales tax on card fees) is charged at the statement level and has no
  transaction line, so it is **not** a CSV row — it is reported separately in the run
  summary. It is additive to the balance change on most statements; on a couple it is
  printed for information only because the tax is already inside the listed fee charges.
- A trailing `-` on a money value means a credit, including on `Saldo Anterior` (a card can
  start a period with a credit balance) — not just on transaction amounts.
- Some statement PDFs embed the whole statement **twice**; the processor drops repeated
  pages so transactions are not double-counted.

## Roadmap

- Extract-only today. Downstream tools (categorization, spend analysis, reporting) will
  consume the CSV this tool emits.

---

## Initial prompts

Recorded verbatim for project history.

**1 — Kickoff:**

> Help me build a chen chen tracker, the big goal to achive is simple, I need to understand
> how money is being spent. The idea is to build a set of tools that could achive that, the
> first tool will be a bank statement processor, it'll get a PDF and a type of bank should be
> selected. Keep a separate configuration file that will help to process the statement of
> that bank. For now let's just build python scripts, it'll get the config statement file and
> the statement. The config statement can be a json, and the statement can be a PDF. here are
> the last three statements I get for this first bank named BAC, let's start with it
> chen-chen-tracker/config. Also update the claude.md with the initial prompts given.

Decisions confirmed during planning: output **CSV**; first tool is **extract-only**
(categorization comes later); layout splits `config/` (committed) from `statements/` and
`output/` (gitignored).
