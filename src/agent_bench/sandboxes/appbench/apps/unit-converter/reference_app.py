from fastapi import FastAPI, HTTPException, Query

TEMPERATURE = {"c", "f", "k"}
DISTANCE_M = {"m": 1.0, "km": 1000.0, "mi": 1609.344}


def to_kelvin(value: float, unit: str) -> float:
    return {"c": value + 273.15, "f": (value - 32) * 5 / 9 + 273.15, "k": value}[unit]


def from_kelvin(value: float, unit: str) -> float:
    return {"c": value - 273.15, "f": (value - 273.15) * 9 / 5 + 32, "k": value}[unit]


def create_app() -> FastAPI:
    app = FastAPI()

    @app.get("/convert")
    def convert(value: float, from_: str = Query(alias="from"), to: str = Query()) -> dict:
        if from_ in TEMPERATURE and to in TEMPERATURE:
            kelvin = to_kelvin(value, from_)
            if kelvin < 0:
                raise HTTPException(400, "below absolute zero")
            result = from_kelvin(kelvin, to)
        elif from_ in DISTANCE_M and to in DISTANCE_M:
            result = value * DISTANCE_M[from_] / DISTANCE_M[to]
        elif {from_, to} <= TEMPERATURE | set(DISTANCE_M):
            raise HTTPException(400, "cannot convert between a temperature and a distance")
        else:
            raise HTTPException(400, "unknown unit")
        return {"value": value if from_ == to else round(result, 2), "unit": to}

    return app
