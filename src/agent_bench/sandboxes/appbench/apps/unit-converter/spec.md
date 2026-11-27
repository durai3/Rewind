# Unit Converter

`GET /convert?value=<number>&from=<unit>&to=<unit>` returns 200 `{"value": number, "unit": str}`.

| Unit | Meaning |
|---|---|
| `c`, `f`, `k` | Celsius, Fahrenheit, Kelvin |
| `m`, `km`, `mi` | metres, kilometres, miles (1 mi = 1609.344 m) |

- Round the result to 2 decimal places. Converting a unit to itself returns the value unchanged.
- 400 `{"detail": str}` for an unknown unit, for converting between a temperature and a distance,
  and for a temperature below absolute zero (below 0 K).
- 422 when `value` is missing or not a number.
