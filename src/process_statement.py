#!/usr/bin/env python3
"""Chen Chen Tracker — bank statement processor.

Extracts transactions from a bank statement PDF into a normalized CSV, driven
entirely by a bank-specific JSON config. The script itself is bank-agnostic:
supporting a new bank means writing a new config, not changing this code.

Usage:
    python src/process_statement.py --config config/bac.json \
        --statement statements/EstadoCta_..._4208.pdf [--output output/]
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from datetime import datetime
from pathlib import Path

import pdfplumber

# Columns written to the output CSV, in order.
CSV_COLUMNS = [
    "statement_cut_date",
    "transaction_date",
    "reference",
    "description",
    "amount",
    "currency",
    "card_last4",
    "cardholder",
    "account_last4",
    "source_file",
]


def load_config(path: Path) -> dict:
    with path.open(encoding="utf-8") as fh:
        return json.load(fh)


def read_pages(pdf_path: Path) -> list[str]:
    """Return the extracted text of each page."""
    with pdfplumber.open(pdf_path) as pdf:
        return [page.extract_text() or "" for page in pdf.pages]


def parse_summary(pages: list[str], config: dict) -> dict:
    """Pull the statement summary fields from the configured page.

    A field not found on the summary page is looked up across the rest of the
    statement, because some values are printed elsewhere — BAC prints the
    statement-level ``Total ITBMS`` tax on the final page. Matching the summary
    page first keeps that fallback from shadowing a value that legitimately
    appears there.
    """
    summary_cfg = config.get("summary", {})
    page_no = summary_cfg.get("page", 1)
    text = pages[page_no - 1] if len(pages) >= page_no else ""
    rest = "\n".join(p for i, p in enumerate(pages, 1) if i != page_no)
    summary: dict[str, str | None] = {}
    for name, pattern in summary_cfg.get("fields", {}).items():
        match = re.search(pattern, text) or re.search(pattern, rest)
        summary[name] = match.group(1).strip() if match else None
    return summary


def parse_amount(raw: str, sign: str, config: dict) -> float:
    """Convert a raw amount string to a float, applying the credit sign."""
    tx = config["transactions"]
    value = raw.replace(tx.get("thousands_sep", ","), "")
    if tx.get("decimal_sep", ".") != ".":
        value = value.replace(tx["decimal_sep"], ".")
    amount = float(value)
    if sign and sign == tx.get("credit_sign", "-"):
        amount = -amount
    return amount


def parse_transaction_date(raw: str, config: dict, cut_date: str | None = None) -> str:
    """Parse a transaction date into ISO 'YYYY-MM-DD'.

    The layout is declared by ``transactions.date_format``:

    ``day/MON/year``
        e.g. ``15/MAY/2026`` — self-contained.
    ``MON/day``
        e.g. ``FEB/15`` — the legacy layout omits the year, so it is inferred
        from the statement cut date. A statement covers the weeks leading up to
        its cut, so a transaction month *after* the cut month belongs to the
        previous calendar year (a DIC line on a JAN statement).
    """
    months = config["month_abbreviations"]
    fmt = config.get("transactions", {}).get("date_format", "day/MON/year")

    if fmt == "MON/day":
        mon, day = raw.split("/")
        month = months.get(mon.upper())
        if month is None:
            raise ValueError(f"Unknown month abbreviation: {mon!r} in {raw!r}")
        if not cut_date:
            raise ValueError(f"{fmt!r} dates need a statement cut date to infer the year ({raw!r})")
        cut = datetime.strptime(cut_date, "%Y-%m-%d")
        year = cut.year - 1 if month > cut.month else cut.year
        return datetime(year, month, int(day)).strftime("%Y-%m-%d")

    day, mon, year = raw.split("/")
    month = months.get(mon.upper())
    if month is None:
        raise ValueError(f"Unknown month abbreviation: {mon!r} in {raw!r}")
    return datetime(int(year), month, int(day)).strftime("%Y-%m-%d")


def dedupe_pages(pages: list[str]) -> list[str]:
    """Drop pages that repeat one already seen.

    Some statement PDFs embed the whole statement twice. Pages are compared on
    their body text with the ``N de M`` footer stripped, so the second copy of a
    page is recognised even though its page number differs. Short pages are left
    alone — only substantial pages can be confidently called duplicates.
    """
    footer_re = re.compile(r"^\d+\s+de\s+\d+\s*$", re.MULTILINE)
    seen: set[str] = set()
    kept: list[str] = []
    for text in pages:
        body = footer_re.sub("", text).strip()
        if len(body) > 200:
            if body in seen:
                continue
            seen.add(body)
        kept.append(text)
    return kept


def normalize_cut_date(raw: str | None, config: dict) -> str | None:
    if not raw:
        return None
    fmt = config.get("summary", {}).get("date_format", "%d/%m/%Y")
    try:
        return datetime.strptime(raw, fmt).strftime("%Y-%m-%d")
    except ValueError:
        return raw


def last4(value: str | None) -> str | None:
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    return digits[-4:] if len(digits) >= 4 else None


def parse_transactions(pages: list[str], config: dict, summary: dict) -> list[dict]:
    """Walk every page line-by-line and extract transaction rows.

    Sub-card markers (e.g. ``************6444``) and cardholder-name lines set the
    active card/holder that following transactions are attributed to.
    """
    tx_cfg = config["transactions"]
    line_re = re.compile(tx_cfg["line_regex"])
    card_re = re.compile(tx_cfg["card_marker_regex"]) if tx_cfg.get("card_marker_regex") else None
    holder_re = re.compile(tx_cfg["cardholder_regex"]) if tx_cfg.get("cardholder_regex") else None
    ignore = tx_cfg.get("ignore_lines", [])
    currency_symbols = config.get("currency_symbols", {})
    default_currency = config.get("default_currency")
    account_last4 = last4(summary.get("account_number"))

    cut_date = normalize_cut_date(summary.get("cut_date"), config)

    rows: list[dict] = []
    current_card: str | None = None
    current_holder: str | None = None

    for text in pages:
        for line in text.splitlines():
            line = line.strip()
            # Ignore tokens match at the start of a line only. Transaction lines
            # always begin with a date, so a summary line like "SALDO $..." is
            # skipped without also dropping a charge such as "PLAN SALDOS DEU".
            if not line or any(line.startswith(tok) for tok in ignore):
                continue

            if card_re:
                m = card_re.match(line)
                if m:
                    current_card = m.group("card")
                    current_holder = None  # reset; a name line may follow
                    continue

            m = line_re.match(line)
            if m:
                g = m.groupdict()
                rows.append(
                    {
                        "statement_cut_date": cut_date,
                        "transaction_date": parse_transaction_date(g["date"], config, cut_date),
                        "reference": g.get("reference", ""),
                        "description": g["description"].strip(),
                        "amount": parse_amount(g["amount"], g.get("sign", ""), config),
                        "currency": currency_symbols.get(g.get("currency"), default_currency),
                        "card_last4": current_card,
                        "cardholder": current_holder,
                        "account_last4": account_last4,
                        "source_file": None,  # filled by caller
                    }
                )
                continue

            # Not a transaction and not a card marker — maybe an additional
            # cardholder name printed under the card marker.
            if holder_re and current_card and current_holder is None and holder_re.match(line):
                current_holder = line

    return rows


def write_csv(rows: list[dict], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def print_run_summary(summary: dict, rows: list[dict]) -> None:
    """Print a self-verifying summary of the run to stdout."""
    print(f"  Statement cut date : {summary.get('cut_date')}")
    print(f"  Account            : {summary.get('account_number')}")
    print(f"  Transactions       : {len(rows)}")

    totals: dict[str, dict[str, float]] = {}
    for r in rows:
        cur = r["currency"] or "?"
        bucket = totals.setdefault(cur, {"charges": 0.0, "credits": 0.0})
        if r["amount"] >= 0:
            bucket["charges"] += r["amount"]
        else:
            bucket["credits"] += r["amount"]
    for cur, b in totals.items():
        net = b["charges"] + b["credits"]
        print(
            f"  {cur}: charges {b['charges']:.2f}  credits {b['credits']:.2f}  net {net:.2f}"
        )
    # ITBMS (sales tax on card fees) is charged at the statement level and has no
    # transaction line, so it is reported separately rather than as a CSV row.
    if summary.get("itbms"):
        print(f"  ITBMS (stmt-level) : {summary['itbms']} (not a transaction row)")
    print(f"  Statement balance  : {summary.get('balance')} (from summary)")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Process a bank statement PDF into a CSV.")
    parser.add_argument("--config", required=True, type=Path, help="Path to the bank config JSON.")
    parser.add_argument("--statement", required=True, type=Path, help="Path to the statement PDF.")
    parser.add_argument(
        "--output",
        type=Path,
        default=Path("output"),
        help="Output directory (default: output/). CSV is named after the statement.",
    )
    args = parser.parse_args(argv)

    if not args.config.exists():
        print(f"Config not found: {args.config}", file=sys.stderr)
        return 1
    if not args.statement.exists():
        print(f"Statement not found: {args.statement}", file=sys.stderr)
        return 1

    config = load_config(args.config)
    pages = read_pages(args.statement)
    pages = dedupe_pages(pages)
    summary = parse_summary(pages, config)
    rows = parse_transactions(pages, config, summary)

    source_name = args.statement.name
    for r in rows:
        r["source_file"] = source_name

    out_path = args.output / f"{args.statement.stem}.csv"
    write_csv(rows, out_path)

    print(f"Processed {config.get('bank', 'statement')}: {source_name}")
    print_run_summary(summary, rows)
    print(f"  Wrote              : {out_path} ({len(rows)} rows)")

    if not rows:
        print("  WARNING: no transactions extracted — check the config regexes.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
