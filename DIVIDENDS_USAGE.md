# Dividends (Proventos) Usage Guide

This guide covers the `personal_finance.dividends` app, which tracks the cash
proventos that B3 assets pay to the positions you hold.

## Overview

The dividends module provides:

- **Provento events**: one row per announced payment of an asset, with its
  type, amount per share, ex-date, data-com (record date) and payment date.
- **Receipts**: what each of your positions is entitled to for an event, with
  gross, withheld tax and net amounts in BRL.
- **CSV import**: a management command that loads events in bulk and generates
  receipts.
- **Admin**: review events, regenerate receipts and enter withheld tax.
- **Read-only API**: list events and receipts, and get a yearly summary.

## Scope

- B3 equities and FIIs priced in BRL only. An event for an asset whose currency
  is set and is not `BRL` is rejected.
- Provento types: `DIVIDENDO`, `JCP` (juros sobre capital próprio),
  `RENDIMENTO` (FII income) and `OUTRO`.
- Cash proventos only. Bonificações, subscription rights, splits and mergers
  are not modelled.
- No tax rate is applied automatically (see "Withheld tax" below).

## Entitlement

A position is entitled to an event for the shares it held at the end of the
data-com:

```
entitled shares = sum(BUY quantity) - sum(SELL quantity)
                  for transactions with transaction_date < ex_date
```

On B3 the ex-date is the trading day right after the data-com, so shares bought
up to the data-com are entitled and shares bought on the ex-date are not. The
`record_date` (data-com) field is shown for reference only.

Gross amount = entitled shares × amount per share, rounded half up to cents.
Net amount = gross amount − withheld tax.

A receipt is **PAID** when its event has a payment date on or before today, and
**EXPECTED** otherwise. The status is computed on every request, never stored.

### Positions that are skipped

Receipt generation skips a position and reports a message such as
`PETR4 position 7: SPLIT before ex_date 2026-03-02` when the position has:

| Reason | Message |
| ------ | ------- |
| No transactions at all | `no transactions` |
| A split before the ex-date | `SPLIT before ex_date <date>` |
| A merger before the ex-date | `MERGER before ex_date <date>` |
| More shares sold than bought | `negative quantity before ex_date <date>` |

If a skipped position already had a receipt for the event, that receipt is
deleted. Fix the position's history and regenerate to bring it back.

Regenerating is safe to repeat: it creates missing receipts, updates changed
share counts, deletes receipts whose shares dropped to zero and keeps the
withheld tax you entered. If the new gross is lower than the withheld tax, the
tax is reset to 0 and the message `tax_withheld reset to 0` is reported.

## Importing events from CSV

```bash
python manage.py import_proventos path/to/proventos.csv
python manage.py import_proventos path/to/proventos.csv --dry-run
```

The file is UTF-8 (a BOM is fine), comma-separated, with a decimal point, dates
as `YYYY-MM-DD` and empty cells for missing dates. The header must be exactly:

```
symbol,provento_type,amount_per_share,ex_date,record_date,payment_date
PETR4,DIVIDENDO,1.2345,2026-03-02,2026-02-27,2026-03-20
ITUB4,JCP,0.5,2026-03-02,,2026-04-01
```

- `symbol` must match exactly one existing asset (case-insensitive). The
  command never creates assets.
- A row with the same asset, type, ex-date and amount as an existing event
  updates its dates (`updated`) or leaves it alone (`unchanged`).
- Receipts are generated for every created or updated event.
- `--dry-run` does all of the work, prints the counts and rolls back.

Output (the header is row 1; only row numbers are printed, never row contents):

```
row 4: unknown asset 'XPTO3'
PETR4 position 7: SPLIT before ex_date 2026-03-02
events: created=2 updated=0 unchanged=0 errors=1
receipts: created=1 updated=0 deleted=0
```

Other row errors: `ambiguous asset '<s>'`, `invalid provento_type '<v>'`,
`invalid date '<v>'`, `invalid amount '<v>'` or the first validation message.
Valid rows are saved even when other rows fail; the command then exits with
`CommandError: N row(s) failed`. A different header stops the import with
`unexpected header`.

## Withheld tax

`tax_withheld` defaults to 0 and is entered per receipt in the Django admin
(Dividends → Dividend receipts). JCP is usually paid net of income tax
withheld at source; check the broker statement for the actual amount. The app
does not fill in any rate.

The admin action **Regenerate receipts for selected events** reruns receipt
generation for the chosen events and reports the counts.

## API

All endpoints are read-only and require authentication. Each user sees only
their own data.

| Endpoint | Description |
| -------- | ----------- |
| `GET /api/dividends/events/` | Events for assets in your positions |
| `GET /api/dividends/receipts/?portfolio=<id>&year=<yyyy>` | Your receipts; `year` filters by payment year |
| `GET /api/dividends/receipts/summary/?year=<yyyy>&portfolio=<id>` | Totals of paid receipts for the year |

The summary needs `year` (otherwise 400 `{"detail": "year is required"}`); a
portfolio you do not own gives 404. Money values are strings with two decimals:

```json
{"year": 2026, "currency": "BRL", "portfolio": null,
 "gross_total": "180.00", "tax_withheld_total": "7.50", "net_total": "172.50",
 "by_type": {"DIVIDENDO": "100.00", "JCP": "50.00", "RENDIMENTO": "30.00", "OUTRO": "0.00"},
 "by_month": [{"month": 1, "gross": "0.00", "net": "0.00"}, "... 12 rows"],
 "receipt_count": 3}
```

## Running the tests

The app has its own test settings, which add the portfolios and dividends apps
to the minimal test configuration:

```bash
pytest --ds=config.settings.test_dividends personal_finance/dividends -q
```
