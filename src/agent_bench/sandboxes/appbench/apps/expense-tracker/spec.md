# Expense Tracker

| Method | Path | Body / query | Success | Errors |
|---|---|---|---|---|
| POST | `/expenses` | `{"amount": number, "category": str, "date": "YYYY-MM-DD"}` | 201 `{"id": int, "amount": number, "category": str, "date": str}` | 422 if amount <= 0, category is blank, or the date is not a real calendar date |
| GET | `/expenses` | optional `?category=` and `?month=YYYY-MM` | 200: matching expenses, ordered by date then id | |
| GET | `/summary` | `?month=YYYY-MM` (required) | 200 `{"month": str, "total": number, "by_category": {category: number}}` | 422 for a malformed month |

- Categories are stored lowercase with spaces trimmed (`" Food "` becomes `"food"`); filtering is case-insensitive.
- Amounts in responses are rounded to 2 decimal places, and totals are computed without floating-point drift
  (10.10 + 20.20 totals exactly 30.3).
