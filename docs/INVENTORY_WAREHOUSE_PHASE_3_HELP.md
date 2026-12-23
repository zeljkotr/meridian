# MERIDIAN – Inventory & Warehouse
## Phase 3: Advanced Stock Control & Reservations

### Overview
Implemented advanced stock reservation and consumption controls, including partial reservation consumption and accurate available-stock calculations.

### Features
- Stock availability accounts for active, unconsumed reservation quantities.
- Reservations support partial consumption.
- Each consumption creates a corresponding stock issue movement.
- Reservation remains active while an unconsumed quantity remains.
- Reservation changes to `consumed` when its full quantity is consumed.
- Consumption exceeding the remaining reserved quantity is rejected.
- Existing consume requests without a request body remain backward-compatible and consume the full remaining quantity.
- Reservation release, cancellation and expiration behavior is preserved.
- Critical stock operations lock stock balance and reservation records.
- User data isolation is enforced.
- Whole-number quantity validation applies to `pcs`, `pieces` and `unit`; fractional quantities are rejected.

### Reservation Quantity Model
- `quantity`: originally reserved quantity.
- `consumed_quantity`: cumulative consumed quantity.
- `remaining_quantity`: `quantity - consumed_quantity`.
- Active reserved stock is calculated from the remaining quantity.

Example:
- Reserve 10 pieces.
- Consume 3 pieces: consumed = 3, remaining = 7, status = `reserved`.
- Consume 7 pieces: consumed = 10, remaining = 0, status = `consumed`.

### API
- `POST /api/inventory/reservations/{id}/consume`
  - Accepts optional JSON body: `{"quantity": 3}`.
  - Without a body, consumes the full remaining quantity.
- Existing reservation endpoints for listing, creating, releasing and cancelling remain available.
- Reservation responses expose `consumed_quantity` and `remaining_quantity`.
- Stock availability responses account for remaining active reservations.

### Database
Migration:
`e83c4a91b2d7_partial_stock_reservation_consumption.py`

Adds `consumed_quantity` with a default of zero and a database constraint ensuring it stays between zero and the original reservation quantity.

Migration status: applied; `e83c4a91b2d7` is the current Alembic head.

### Main Files
- `backend/app/models/inventory.py`
- `backend/app/api/inventory.py`
- `backend/app/static/index.html`
- `backend/migrations/versions/e83c4a91b2d7_partial_stock_reservation_consumption.py`
- `backend/tests/test_inventory_reservations.py`
- `backend/tests/test_inventory_crud.py`

### Frontend
Reservation table displays:
- Product
- Warehouse
- Quantity
- Consumed
- Remaining
- Reference
- Expiration
- Status
- Actions

The Consume action requests a quantity, validates it against the remaining amount and unit rules, and submits partial consumption.

### Verification
Command:
`PYTHONPATH=/opt/meridian/backend /opt/meridian/venv/bin/pytest -q tests/test_inventory_reservations.py tests/test_inventory_crud.py --tb=short`

Result: **17 passed**.

Frontend inline JavaScript syntax check: passed (7 inline scripts).

Existing Starlette/httpx and FastAPI lifecycle deprecation warnings remain; no test failures.

### Phase Status
Phase 3 – Advanced Stock Control & Reservations: **Completed**.
