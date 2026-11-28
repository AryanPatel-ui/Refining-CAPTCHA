from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import token_urlsafe
from threading import Lock
from time import monotonic
from typing import Literal

import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, NonNegativeFloat, NonNegativeInt, model_validator

MODEL_PATH = Path(__file__).resolve().parent / "models" / "random_forest.joblib"


class BrowserMeasurements(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    mouse_movement_count: NonNegativeInt
    avg_mouse_speed: NonNegativeFloat | None
    mouse_direction_changes: NonNegativeInt
    click_count: NonNegativeInt
    avg_click_interval: NonNegativeFloat | None
    avg_key_interval_ms: NonNegativeFloat | None
    scroll_count: NonNegativeInt

    @model_validator(mode="after")
    def check_measurements(self):
        if self.mouse_movement_count == 0 and self.avg_mouse_speed is not None:
            raise ValueError("Use null for mouse speed when there are no movements.")
        if self.mouse_direction_changes > max(0, self.mouse_movement_count - 1):
            raise ValueError("Too many direction changes for the recorded movements.")
        if (self.click_count < 2) != (self.avg_click_interval is None):
            raise ValueError("Supply a click interval exactly when there are at least two clicks.")
        return self


class SessionMeasurements(BrowserMeasurements):
    session_duration_s: NonNegativeFloat
    request_frequency: NonNegativeFloat | None

    @model_validator(mode="after")
    def check_frequency(self):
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
    app.state.visits = {}
    app.state.visit_lock = Lock()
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
    return score_session(session, request.app.state.model)


def score_session(session: SessionMeasurements, artifact) -> Prediction:
    if artifact is None:
        raise HTTPException(status_code=503, detail="Model unavailable. Run train.py and restart the API.")

    inputs = pd.DataFrame([session.model_dump()], columns=artifact["features"], dtype=float)
    score = float(artifact["pipeline"].predict_proba(inputs)[0, 1])
    threshold = artifact["threshold"]
    return Prediction(bot_score=score, threshold=threshold,
                      decision="verify" if score >= threshold else "allow")


STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/demo", response_class=FileResponse, include_in_schema=False)
def demo():
    return FileResponse(STATIC_DIR / "demo.html")

VISIT_TTL = 30 * 60


class VisitSubmission(BaseModel):
    visit_id: str
    measurements: BrowserMeasurements


class VisitResult(Prediction):
    measurements: SessionMeasurements


@dataclass
class Visit:
    cookie_value: str
    started: float
    measurements: SessionMeasurements | None = None
    result: VisitResult | None = None


@app.post("/session/start")
def start_visit(request: Request, response: Response):
    state = request.app.state
    visit_id = token_urlsafe(16)
    cookie_value = token_urlsafe(24)
    with state.visit_lock:
        now = monotonic()
        expired = [key for key, visit in state.visits.items() if now - visit.started >= VISIT_TTL]
        for key in expired:
            del state.visits[key]
        state.visits[visit_id] = Visit(cookie_value, now)

    # A visit-specific cookie also works when two tabs start simultaneously.
    response.set_cookie(f"visit_{visit_id}", cookie_value, max_age=VISIT_TTL,
                        path="/session/submit", httponly=True, samesite="strict",
                        secure=request.url.scheme == "https")
    response.headers["Cache-Control"] = "no-store"
    return {"visit_id": visit_id}


@app.post("/session/submit")
def submit_visit(body: VisitSubmission, request: Request) -> VisitResult:
    received = monotonic()
    state = request.app.state
    with state.visit_lock:
        visit = state.visits.get(body.visit_id)
        if visit is None or received - visit.started >= VISIT_TTL:
            state.visits.pop(body.visit_id, None)
            raise HTTPException(410, "Visit expired. Start a new visit.")
        if request.cookies.get(f"visit_{body.visit_id}") != visit.cookie_value:
            raise HTTPException(403, "Visit cookie missing. Start a new visit.")
        if visit.result is not None:
            return visit.result
        if visit.measurements is None:
            duration = received - visit.started
            visit.measurements = SessionMeasurements(
                **body.measurements.model_dump(),
                session_duration_s=duration,
                request_frequency=1 / duration if duration else None,
            )
        prediction = score_session(visit.measurements, state.model)
        visit.result = VisitResult(**prediction.model_dump(), measurements=visit.measurements)
        return visit.result
