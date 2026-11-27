# Todo API

| Method | Path | Body | Success | Errors |
|---|---|---|---|---|
| POST | `/todos` | `{"title": str}` | 201 `{"id": int, "title": str, "done": false}` | 422 if the title is empty or only spaces, or longer than 200 characters |
| GET | `/todos` | | 200: list of todos in creation order | |
| GET | `/todos/{id}` | | 200: the todo | 404 if unknown |
| PATCH | `/todos/{id}` | `{"done": bool}` and/or `{"title": str}` | 200: the updated todo | 404 if unknown, 422 for a blank title |
| DELETE | `/todos/{id}` | | 204, no body | 404 if unknown |

- Ids start at 1 and increase by one; a deleted id is never reused.
- Titles are stored with surrounding spaces removed.
