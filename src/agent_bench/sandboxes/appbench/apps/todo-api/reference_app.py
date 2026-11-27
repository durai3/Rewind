from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, field_validator


class TodoIn(BaseModel):
    title: str

    @field_validator("title")
    @classmethod
    def _title(cls, value: str) -> str:
        value = value.strip()
        if not value or len(value) > 200:
            raise ValueError("title must be 1-200 characters")
        return value


class TodoPatch(BaseModel):
    title: str | None = None
    done: bool | None = None

    @field_validator("title")
    @classmethod
    def _title(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return TodoIn(title=value).title


def create_app() -> FastAPI:
    app = FastAPI()
    todos: dict[int, dict] = {}
    counter = {"next": 1}

    def find(todo_id: int) -> dict:
        if todo_id not in todos:
            raise HTTPException(404, "not found")
        return todos[todo_id]

    @app.post("/todos", status_code=201)
    def create(body: TodoIn) -> dict:
        todo = {"id": counter["next"], "title": body.title, "done": False}
        todos[todo["id"]] = todo
        counter["next"] += 1
        return todo

    @app.get("/todos")
    def list_todos() -> list[dict]:
        return list(todos.values())

    @app.get("/todos/{todo_id}")
    def get(todo_id: int) -> dict:
        return find(todo_id)

    @app.patch("/todos/{todo_id}")
    def patch(todo_id: int, body: TodoPatch) -> dict:
        todo = find(todo_id)
        if body.title is not None:
            todo["title"] = body.title
        if body.done is not None:
            todo["done"] = body.done
        return todo

    @app.delete("/todos/{todo_id}", status_code=204)
    def delete(todo_id: int) -> Response:
        find(todo_id)
        del todos[todo_id]
        return Response(status_code=204)

    return app
