from datetime import datetime

from fastapi import FastAPI, HTTPException, Response
from pydantic import BaseModel, field_validator, model_validator

FORMAT = "%Y-%m-%dT%H:%M"


class BookingIn(BaseModel):
    room: str
    start: str
    end: str

    @field_validator("room")
    @classmethod
    def _room(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("room is required")
        return value.strip()

    @field_validator("start", "end")
    @classmethod
    def _time(cls, value: str) -> str:
        datetime.strptime(value, FORMAT)
        return value

    @model_validator(mode="after")
    def _order(self) -> "BookingIn":
        if datetime.strptime(self.end, FORMAT) <= datetime.strptime(self.start, FORMAT):
            raise ValueError("end must be after start")
        return self


def create_app() -> FastAPI:
    app = FastAPI()
    bookings: dict[int, dict] = {}
    counter = {"next": 1}

    @app.post("/bookings", status_code=201)
    def book(body: BookingIn) -> dict:
        for b in bookings.values():
            if b["room"] == body.room and body.start < b["end"] and b["start"] < body.end:
                raise HTTPException(409, "overlaps an existing booking")
        booking = {"id": counter["next"], **body.model_dump()}
        bookings[booking["id"]] = booking
        counter["next"] += 1
        return booking

    @app.get("/rooms/{room}/bookings")
    def schedule(room: str) -> list[dict]:
        return sorted((b for b in bookings.values() if b["room"] == room), key=lambda b: b["start"])

    @app.delete("/bookings/{booking_id}", status_code=204)
    def cancel(booking_id: int) -> Response:
        if bookings.pop(booking_id, None) is None:
            raise HTTPException(404, "unknown booking")
        return Response(status_code=204)

    return app
