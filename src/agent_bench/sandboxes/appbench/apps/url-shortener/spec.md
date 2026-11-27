# URL Shortener

| Method | Path | Body | Success | Errors |
|---|---|---|---|---|
| POST | `/links` | `{"url": str}` | 201 `{"code": str, "url": str}`, or 200 with the existing code if this exact URL was shortened before | 422 unless the URL starts with `http://` or `https://` |
| GET | `/r/{code}` | | 307 redirect with the `Location` header set to the URL | 404 if unknown |
| GET | `/links/{code}` | | 200 `{"code": str, "url": str, "hits": int}` | 404 if unknown |
| GET | `/links` | | 200: list of `{"code", "url", "hits"}` in creation order | |

- Codes are exactly 6 characters from `A-Z`, `a-z`, `0-9`, and unique.
- `hits` counts successful redirects.
