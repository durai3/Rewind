# Bank Ledger

| Method | Path | Body | Success | Errors |
|---|---|---|---|---|
| POST | `/accounts` | `{"owner": str}` | 201 `{"id": int, "owner": str, "balance": 0}` | 422 for a blank owner |
| GET | `/accounts/{id}` | | 200 `{"id", "owner", "balance"}` | 404 if unknown |
| POST | `/accounts/{id}/deposit` | `{"amount": number}` | 200: the account | 404 if unknown; 422 if amount <= 0 |
| POST | `/transfers` | `{"from": int, "to": int, "amount": number}` | 201 `{"id": int, "from": int, "to": int, "amount": number}` | 422 if amount <= 0 or from == to; 404 if either account is unknown; 409 if the source has too little money |
| GET | `/accounts/{id}/history` | | 200: list of `{"type": "deposit" \| "transfer_in" \| "transfer_out", "amount": number}` in order | 404 if unknown |

- Money is exact to the cent: depositing 0.10 and then 0.20 gives a balance of exactly 0.3. Round amounts to 2 decimal places.
- A refused transfer changes nothing.
