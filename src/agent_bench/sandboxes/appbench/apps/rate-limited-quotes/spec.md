# Rate-Limited Quotes

| Method | Path | Headers | Success | Errors |
|---|---|---|---|---|
| POST | `/keys` | | 201 `{"key": str}`: a new, unguessable API key | |
| GET | `/quote` | `X-API-Key` | 200 `{"quote": str, "author": str}` | 401 for a missing or unknown key; 429 once this key has made 3 quote requests, with a `Retry-After` header (any number of seconds) |
| GET | `/usage` | `X-API-Key` | 200 `{"used": int, "limit": 3}` (checking usage does not count) | 401 for a missing or unknown key |

- Each key has its own quota; one key running out never affects another.
- Requests refused with 429 do not count towards `used`.
