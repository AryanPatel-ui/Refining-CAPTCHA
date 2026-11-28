from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel, ConfigDict, NonNegativeFloat, NonNegativeInt, model_validator

MODEL_PATH = Path(__file__).resolve().parent / "models" / "random_forest.joblib"


class SessionMeasurements(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    session_duration_s: NonNegativeFloat
    mouse_movement_count: NonNegativeInt
    avg_mouse_speed: NonNegativeFloat | None
    mouse_direction_changes: NonNegativeInt
    click_count: NonNegativeInt
    avg_click_interval: NonNegativeFloat | None
    avg_key_interval_ms: NonNegativeFloat | None
    scroll_count: NonNegativeInt
    request_frequency: NonNegativeFloat | None

    @model_validator(mode="after")
    def check_measurements(self):
        if self.mouse_movement_count == 0 and self.avg_mouse_speed is not None:
            raise ValueError("Use null for mouse speed when there are no movements.")
        if self.mouse_direction_changes > max(0, self.mouse_movement_count - 1):
            raise ValueError("Too many direction changes for the recorded movements.")
        if (self.click_count < 2) != (self.avg_click_interval is None):
            raise ValueError("Supply a click interval exactly when there are at least two clicks.")
        if (self.session_duration_s == 0) != (self.request_frequency is None):
            raise ValueError("Use null for request frequency exactly when duration is zero.")
        return self


class Prediction(BaseModel):
    bot_score: float
    threshold: float
    decision: Literal["allow", "verify"]


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        app.state.model = joblib.load(MODEL_PATH)
    except FileNotFoundError:
        app.state.model = None
    yield


app = FastAPI(title="Passive CAPTCHA API", lifespan=lifespan)


@app.get("/")
def home():
    return {"message": "Hello, FastAPI!"}


@app.get("/about")
def about():
    return {
        "project": "My First FastAPI Project",
        "status": "running"
    }

@app.post("/predict")
def predict(session: SessionMeasurements, request: Request) -> Prediction:
    artifact = request.app.state.model
    if artifact is None:
        raise HTTPException(status_code=503, detail="Model unavailable. Run train.py and restart the API.")

    inputs = pd.DataFrame([session.model_dump()], columns=artifact["features"], dtype=float)
    score = float(artifact["pipeline"].predict_proba(inputs)[0, 1])
    threshold = artifact["threshold"]
    return Prediction(bot_score=score, threshold=threshold,
                      decision="verify" if score >= threshold else "allow")
