# Inventory

| Method | Path | Body / query | Success | Errors |
|---|---|---|---|---|
| POST | `/items` | `{"sku": str, "name": str, "qty": int}` | 201 `{"sku": str, "name": str, "qty": int}` | 422 if the SKU does not match `^[A-Z0-9-]{3,20}$`, the name is blank, or qty < 0; 409 if the SKU exists |
| GET | `/items/{sku}` | | 200: the item | 404 if unknown |
| POST | `/items/{sku}/adjust` | `{"delta": int}` | 200: the item after the change | 404 if unknown; 409 if the stock would go below 0 (stock unchanged) |
| GET | `/items` | optional `?low_stock=<int>` | 200: items sorted by SKU; with `low_stock`, only items whose qty is at or below it | |
