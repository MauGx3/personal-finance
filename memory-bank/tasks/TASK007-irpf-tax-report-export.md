# [TASK007] - IRPF tax report export (dashboard idea #16)

**Status:** In Review
**Added:** 2026-12-06
**Updated:** 2026-12-06

## Original Request
Add a Brazilian IRPF annual export to the tax app: a filing-ready workbook
per user and calendar year (Bens e Direitos, Rendimentos Isentos,
Tributação Exclusiva, monthly Renda Variável, DARF), computed on the
Brazilian weighted-average cost basis.

## Decisions
- **Target year:** 2026 income (DIRPF filed in 2027). Earlier years are only
  replayed to rebuild average cost and loss carryforward.
- **Idea #15 (B3 integration):** not a prerequisite. The export works on the
  Brazilian assets already recorded (`currency=BRL`, B3 exchange or `.SA`).
- **Separate engine:** `irpf_engine.py` is pure Python and never touches the
  US FIFO/LIFO tax lots. `report_type="all"` does not include IRPF.
- **Broker = portfolio** for day-trade matching (no broker field exists).
- **No migration:** only `choices` were added (`TaxReport.report_type`
  `irpf`; `DividendIncome.dividend_type` `br_dividend`, `jcp`,
  `fii_income`). Choices do not change the schema, and the tax app's
  migrations were already out of sync with its models before this work.
- **CSV format:** `;` separator, pt-BR numbers, UTF-8 BOM, deterministic.

## Rules verification (2026-12-06)
- MP 1.303/2025 lapsed (Oct 2025): 15% common, 20% day trade, R$ 20.000
  monthly stock-sales exemption and DARF 6015 still apply in 2026.
- Lei 15.270/2025: 10% withholding on the whole month's dividends from one
  payer above R$ 50.000, from Jan 2026; IRPFM (minimum tax above
  R$ 600.000/yr) applies in DIRPF 2027 on 2026 income.
- DIRPF codes from the 2026 layout: re-check against the PGD 2027 (≈ March
  2027). ETF and BDR Bens e Direitos codes are marked "verificar".

## Follow-ups
- Re-verify codes when the PGD 2027 is released; add 2027 rules when known.
- Fix the tax app's migration drift and the pre-existing syntax errors in
  the other tax management commands, then add DB-backed tests for the
  endpoint and command (verified manually in a scratch database for now).
- Possible v2: broker-statement import, GCAP-compatible output.
