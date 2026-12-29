# VendorClose

**Actual workflow video:** [Watch the captioned terminal demonstration (MP4)](docs/demo.mp4) — real local import, ambiguous-payment review, approval, updated balances and export using the synthetic fixture.

**A local invoice-to-payment reconciliation desk for small-business finance teams.**  
Import vendor invoice and bank/payment CSV exports, settle exact references, review exceptions, and export a traceable close pack. No cloud uploads or payment initiation.

![VendorClose synthetic reconciliation overview](docs/overview.svg)

## The problem
A supplier invoice may be paid in installments, a refund may reopen its balance, and a duplicate invoice or bank-export row can obscure the true liability. Comparing amounts alone can attach a payment to the wrong invoice. [Oracle's duplicate invoice guidance](https://docs.oracle.com/cd/A60725_05/html/comnls/us/ap/duplinv.htm) and [Intuit's vendor payment workflow](https://quickbooks.intuit.com/r/payments/vendor-payment/) describe why duplicate review and matching against references matter.

VendorClose is deliberately smaller than an ERP. [Microsoft Business Central's payment application review](https://github.com/MicrosoftDocs/dynamics365smb-docs/blob/main/business-central/receivables-how-reconcile-payments-auto-application.md) offers a review workflow for connected accounting ledgers. VendorClose instead works offline on two explicit exports, stores human decisions locally and exports evidence without posting anything back to a ledger. It does not claim unique reconciliation capabilities or replace accountants.

## Start in two minutes

Requires Python 3.10+ and SQLite support in Python. Standard library only; **no pip install, API keys, account or service**.

Download the repository ZIP or clone it, open your terminal in the extracted folder, then run:

```sh
python3 -m vendorclose --db demo.sqlite3 import examples/invoices.csv examples/payments.csv
python3 -m vendorclose --db demo.sqlite3 summary
python3 -m vendorclose --db demo.sqlite3 serve
```

Open **http://127.0.0.1:8765** in your browser. On Windows replace `python3` with `py -3` if needed. Press Ctrl+C to stop the server. Start it again with the same database to keep your work.

### Review a real exception in the synthetic data
1. Open **Review queue** and select payment **#6, P-006**, ₹3,000 from Cedar Transport.
2. There are two eligible ₹3,000 invoices, CT-202 and CT-203. Do not guess. The synthetic demo remittance advice below identifies **CT-202**.
3. Enter a review note, e.g. “Synthetic remittance advice confirms CT-202”, and click **Confirm match**.
4. Overview now shows ₹25,600 allocated, ₹9,400 outstanding; the decision remains in **Audit trail**. Export the four evidence files from **Exports**.

Synthetic remittance note: `P-006 | Cedar Transport | CT-202 | INR 3,000.00`. This is intentionally supplied only for the demo reviewer, not inferred by the algorithm.

Equivalent CLI:
```sh
python3 -m vendorclose --db demo.sqlite3 review
python3 -m vendorclose --db demo.sqlite3 candidates 6
python3 -m vendorclose --db demo.sqlite3 match 6 4 --note "Synthetic remittance advice confirms CT-202"
python3 -m vendorclose --db demo.sqlite3 summary
python3 -m vendorclose --db demo.sqlite3 exclude 8 --note "Synthetic duplicate export row; investigated"
python3 -m vendorclose --db demo.sqlite3 export close-pack
```
Use `reopen 6 --note "Evidence changed"` to return an allocation/exclusion to manual review, preserving audit history. Reopening an earlier allocation is blocked if it would invalidate a later refund.

## What the tool actually does

| Situation | Rule |
|---|---|
| Exact supplier + invoice reference + currency | Auto-match only if unique and chronological balance stays within [0, invoice gross]. |
| More than one payment per invoice | Partial and full settlements, with exact integer-cent arithmetic. |
| Negative payment (refund received) | Reduces allocation; cannot exceed prior chronological allocated cash. |
| Missing/unknown reference | Hold for human review; no automatic amount-based choice. |
| Duplicate invoice ID within normalized supplier | Quarantine every duplicate invoice row; exclude from eligible total without deleting source. |
| Duplicate payment ID | Quarantine every duplicate payment row; no allocation, even manually. |
| Currency/vendor mismatch, prepayment, overpayment | No automatic match. Human decision still requires valid supplier, currency, date and balance. |
| Reopening and retries | Decisions durable; logical append-only audit; reopened items are held for manual review. |
| Export | Separate invoice balances, payment decisions, audit trail and JSON currency totals. Text formula prefixes escaped for CSV. |

Invoice IDs and vendor names compare after Unicode NFKC, whitespace trim and casefold. Source text is retained. No fuzzy matching, exchange rate or amount-only auto allocation. Currency totals never mix.

### Verified synthetic results
11 invoice rows, 16 payment rows; two invoice rows quarantined, two duplicate payment rows held, and eight payment rows total need review before human decisions.

| Currency | Eligible invoices | Net allocated | Outstanding | Held payment rows |
|---|---:|---:|---:|---:|
| INR | 35,000.00 | 22,600.00 | 12,400.00 | 7 |
| USD | 1,400.00 | 1,000.00 | 400.00 | 1 |

A single approved ₹3,000 decision reduces INR outstanding to ₹9,400 and raises allocated to ₹25,600. No real customer or banking data; no simulated savings, accuracy benchmark, production use or adoption claim.

## Your CSV format

UTF-8, headers required (order flexible), ISO dates, plain decimal with at most two fraction digits. Currency is a three-letter code; the tool uses a two-decimal accounting model, so do not use three-decimal minor-unit currencies without adapting input. Positive invoice amount; positive payment means money paid to supplier; negative means refunded money received back. One invoice reference per payment.

```csv
vendor,invoice_id,issued,currency,amount
Cedar Transport,CT-202,2026-11-02,INR,3000.00
```

```csv
payment_id,vendor,date,currency,amount,invoice_ref
P-006,Cedar Transport,2026-11-17,INR,3000.00,CT-202
```

Use real unique bank transaction IDs as payment IDs. Correct source data externally and import a **new database** for a changed export pair. Exact byte-identical pair re-import is a no-op. A database represents one independent batch; no merging or incremental updates. Import limits: 8 MB and 20,000 rows per CSV; intended for modest batches, maximum-size performance not benchmarked.

## Architecture
`CSV validation → SQLite batch transaction → deterministic exact-reference matching → manual review → audit + exports`

Input validation happens before importing. SQLite BEGIN IMMEDIATE protects matching/decisions against concurrent writes; revalidation checks the entire chronological allocation ledger. All amounts are integer cents. SHA-256 of both input files is recorded in the batch audit. Original source CSVs remain external and are not overwritten. Read snapshots are transactional.

The browser dashboard is served on loopback only, with escaped HTML, CSRF token, Host and Origin checks, no external assets, no payment/ERP APIs and no generated credentials. It is a single-user local workspace, not a multi-user internet service. SQLite data is unencrypted; keep it in a protected directory, set OS filesystem permissions, and do not expose the port or upload a real database. Audit is append-only through the application, not cryptographically tamper-proof.

## Tests
```sh
python3 -m unittest discover -s tests -v
```

34 tests verified locally on Python 3.12: exact cents, refunds, date/order constraints, duplicate groups, ambiguous review, transactional import and concurrent reviewer decisions, CSV formula escaping, CLI end-to-end and actual HTTP server review/export/security checks. Native browser visual clicking not verified in the build environment; HTTP form submission and output verified. CI is configured but the hosted run is not claimed until executed.

## Limits and responsible use
Not accounting/tax advice, bookkeeping software, a bank reconciliation for every cash flow, or an independently audited financial product. Does not split one payment across invoices, handle credit-note invoice types, FX, rounding tolerances, vendor bank-account verification, bank feeds, PO matching, ERP posting or multi-user authorization. It reconciles provided exports only; retain original documents and investigate exceptions with your finance team. Never upload confidential source data into issues.

MIT License. Original code and synthetic fixture.
