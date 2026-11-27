# Guestbook

| Method | Path | Body | Success | Errors |
|---|---|---|---|---|
| POST | `/entries` | `{"name": str, "message": str}` | 201 `{"id": int, "name": str, "message": str}` | 422 if `name` is not 1-50 characters or `message` is not 1-500 characters (after trimming spaces) |
| GET | `/entries` | | 200: list of entries, newest first | |
| GET | `/` | | 200 HTML page (`text/html`) showing every entry's name and message, newest first | |

- The page must be safe: names and messages are untrusted and must be HTML-escaped, so
  `<script>` typed by a visitor appears as text, never as markup.
