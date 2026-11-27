# Room Booking

| Method | Path | Body | Success | Errors |
|---|---|---|---|---|
| POST | `/bookings` | `{"room": str, "start": "YYYY-MM-DDTHH:MM", "end": "YYYY-MM-DDTHH:MM"}` | 201 `{"id": int, "room": str, "start": str, "end": str}` | 422 if the room is blank, a time is malformed, or end is not after start; 409 if it overlaps an existing booking of the same room |
| GET | `/rooms/{room}/bookings` | | 200: that room's bookings sorted by start | |
| DELETE | `/bookings/{id}` | | 204 | 404 if unknown |

- Two bookings overlap when one starts before the other ends. A booking may start exactly when another ends.
- Bookings for different rooms never conflict.
