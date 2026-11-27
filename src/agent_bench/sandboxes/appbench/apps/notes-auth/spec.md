# Private Notes

| Method | Path | Body | Success | Errors |
|---|---|---|---|---|
| POST | `/register` | `{"username": str, "password": str}` | 201 `{"username": str}` | 422 unless username is 3-30 letters/digits and password is at least 8 characters; 409 if the username is taken |
| POST | `/login` | `{"username": str, "password": str}` | 200 `{"token": str}` | 401 for a wrong username or password |
| POST | `/notes` | `{"text": str}` | 201 `{"id": int, "text": str}` | 401 without a valid token; 422 for blank text |
| GET | `/notes` | | 200: the caller's notes only, oldest first | 401 without a valid token |
| GET | `/notes/{id}` | | 200: the note | 401 without a token; 404 if it does not exist **or belongs to someone else** |
| DELETE | `/notes/{id}` | | 204 | 401 without a token; 404 if it does not exist or belongs to someone else |

- Send the token as `Authorization: Bearer <token>`.
- Never include a password (or a password hash) in any response.
