# MERIDIAN – Business Overview Demo Data

## Purpose
Adds clearly marked synthetic data to populate the Business Overview dashboard across Finance, Customers, Leads, Tasks, Document Automation, Suppliers and Inventory & Warehouse.

## Script
`scripts/seed_meridian_demo.py`

## Run
From `/opt/meridian/backend`:

`/opt/meridian/venv/bin/python scripts/seed_meridian_demo.py --user-id USER_ID`

The user ID must belong to an existing active MERIDIAN account. The script uses that account's configured base currency.

## Data generated
- Up to 240 Financial Records across the latest 12 months
- 25 Customers
- 25 Leads
- 35 Tasks with varied statuses and due dates
- 25 Document Automation metadata records (no files)
- 15 Inventory Suppliers
- 5 Warehouses
- 30 Products
- Up to 150 Stock Balances

## Safety and repeatability
- Generated items are marked with `MERIDIAN-DEMO` or `DEMO-MERIDIAN-` identifiers.
- Existing users and non-demo records are not modified or deleted.
- Financial records use the application's SHA-256 fingerprint structure.
- Existing demo records are skipped on subsequent runs.
- All database changes run in one transaction and roll back on failure.
- No invoices, payments, bank transactions, email accounts/messages, attachments or physical document files are fabricated.
- Inventory quantities use whole numbers and `pcs`.

## Cleanup
There is no automatic cleanup option. Demo records can be identified by their markers and should only be removed after explicit administrator review.
