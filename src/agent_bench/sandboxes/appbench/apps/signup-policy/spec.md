# Signup with Password Policy

| Method | Path | Body | Success | Errors |
|---|---|---|---|---|
| POST | `/users` | `{"email": str, "password": str}` | 201 `{"id": int, "email": str}` | 422 for an invalid email; 400 `{"errors": [...]}` for a weak password; 409 if the email is already registered |
| GET | `/users/{id}` | | 200 `{"id": int, "email": str}` | 404 if unknown |
| POST | `/login` | `{"email": str, "password": str}` | 200 `{"ok": true}` | 401 for wrong credentials |

- A valid email has exactly one `@`, something before it, and a dot somewhere after it. Store it lowercase.
  Emails are case-insensitive everywhere (sign-up duplicates and login).
- Password rules, reported by name in `errors`, in this order, listing every rule that fails:
  `"length"` (at least 12 characters), `"digit"`, `"uppercase"`, `"symbol"` (a character that is not a letter or digit).
- No response may ever contain the password or a hash of it.
