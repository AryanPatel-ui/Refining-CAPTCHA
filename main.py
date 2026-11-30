import asyncio
import logging
from hashlib import file_digest, sha256
from contextlib import suppress

import database
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import randbelow, token_urlsafe
from secrets import compare_digest
from time import time
from typing import Annotated, Literal

import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt, model_validator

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
        with MODEL_PATH.open("rb") as stream:
            app.state.model_version = file_digest(stream, "sha256").hexdigest()
            stream.seek(0)
            app.state.model = joblib.load(stream)
    except FileNotFoundError:
        app.state.model = None
        app.state.model_version = None
    database.initialize()
    database.purge()

    async def cleanup():
        while True:
            await asyncio.sleep(60)
            await asyncio.to_thread(database.purge)

    task = asyncio.create_task(cleanup())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Passive CAPTCHA API", version="1.0", lifespan=lifespan)


@app.get("/")
def home():
    return {"message": "Hello, FastAPI!"}


@app.get("/about")
def about():
    return {
        "project": "My First FastAPI Project",
        "status": "running"
    }

@app.get("/v1/model")
def model_info(request: Request):
    artifact = request.app.state.model
    return {"contract_version": "1.0", "model_version": request.app.state.model_version,
            "features": artifact["features"] if artifact else None,
            "threshold": artifact["threshold"] if artifact else None}


@app.post("/v1/predict")
@app.post("/predict")
def predict(session: SessionMeasurements, request: Request) -> Prediction:
    try:
        return score_session(session, request.app.state.model)
    except (ValueError, RuntimeError, KeyError):
        logging.getLogger(__name__).error("Standalone scoring failed")
        raise HTTPException(503, "Scoring unavailable.") from None


def score_session(session: SessionMeasurements, artifact) -> Prediction:
    if artifact is None:
        raise HTTPException(status_code=503, detail="Model unavailable. Run train.py and restart the API.")

    inputs = pd.DataFrame([session.model_dump()], columns=artifact["features"], dtype=float)
    pipeline = artifact["pipeline"]
    bot_index = list(pipeline.classes_).index(1)
    score = float(pipeline.predict_proba(inputs)[0, bot_index])
    threshold = artifact["threshold"]
    return Prediction(bot_score=score, threshold=threshold,
                      decision="verify" if score >= threshold else "allow")


STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/demo", response_class=FileResponse, include_in_schema=False)
def demo():
    return FileResponse(STATIC_DIR / "demo.html")

@app.get("/demo/booking", response_class=FileResponse, include_in_schema=False)
@app.get("/demo/react", response_class=FileResponse, include_in_schema=False)
def react_demo():
    return FileResponse(STATIC_DIR / "react.html")


VISIT_TTL = database.VISIT_TTL
DeletionCode = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Withdrawal(BaseModel):
    deletion_code: DeletionCode


Service = Literal["appointment", "status"]
SERVICE_DETAILS = {
    "appointment": "Request information about scheduling an appointment in this demonstration portal.",
    "status": "Request information about following up on a submitted demo enquiry.",
}


class ServiceLookup(BaseModel):
    visit_id: str
    service: Service


Action = Literal["enquiry", "booking"]
Slot = Literal["morning", "afternoon"]


class SubmissionBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    visit_id: str
    measurements: BrowserMeasurements
    evaluation_opt_in: bool = Field(default=False, strict=True)
    deletion_code: DeletionCode | None = None


class VisitSubmission(SubmissionBase):
    service: Service | None = None


class BookingSubmission(SubmissionBase):
    slot: Slot


class Challenge(BaseModel):
    id: str
    prompt: str


class Verification(BaseModel):
    visit_id: str
    challenge_id: str
    answer: str


class VisitResult(BaseModel):
    action: Action = "enquiry"
    slot: Slot | None = None
    service: Service | None = None
    bot_score: float | None
    threshold: float | None
    decision: Literal["allow", "verify"]
    status: Literal["pending", "accepted"]
    receipt: str | None = None
    challenge: Challenge | None = None
    measurements: SessionMeasurements


@dataclass
class Visit:
    started: float
    answer: str | None = None
    challenge_expires: float = 0
    result: VisitResult | None = None
    lookup_count: int = 0


@app.post("/session/start")
def start_visit(request: Request, response: Response, action: Action = "enquiry"):
    visit_id = token_urlsafe(16)
    cookie_value = token_urlsafe(24)
    with database.transaction() as conn:
        conn.execute("INSERT INTO visits(id, cookie_hash, started, action) VALUES (?, ?, ?, ?)",
                     (visit_id, digest(cookie_value), time(), action))

    # A visit-specific cookie also works when two tabs start simultaneously.
    response.set_cookie(f"visit_{visit_id}", cookie_value, max_age=VISIT_TTL,
                        path="/session", httponly=True, samesite="strict",
                        secure=request.url.scheme == "https")
    response.headers["Cache-Control"] = "no-store"
    return {"visit_id": visit_id}


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def owned_visit(conn, request: Request, visit_id: str, now: float, action: Action | None = None) -> Visit:
    row = conn.execute("SELECT * FROM visits WHERE id = ?", (visit_id,)).fetchone()
    if row is None or now - row["started"] >= VISIT_TTL:
        raise HTTPException(410, "Visit expired. Start a new visit.")
    secret = request.cookies.get(f"visit_{visit_id}", "")
    if not compare_digest(digest(secret), row["cookie_hash"]):
        raise HTTPException(403, "Visit cookie missing. Start a new visit.")
    if action is not None and row["action"] != action:
        raise HTTPException(409, "Visit belongs to a different action.")
    result = VisitResult.model_validate_json(row["result"]) if row["result"] else None
    return Visit(row["started"], row["answer"], row["challenge_expires"], result, row["lookup_count"])


def save_visit(conn, visit_id, visit):
    conn.execute("UPDATE visits SET result=?, answer=?, challenge_expires=? WHERE id=?",
                 (visit.result.model_dump_json(), visit.answer, visit.challenge_expires, visit_id))


def issue_challenge(visit: Visit, result: VisitResult, now: float):
    left, right = randbelow(9) + 1, randbelow(9) + 1
    result.challenge = Challenge(id=token_urlsafe(16), prompt=f"What is {left} plus {right}?")
    visit.answer = str(left + right)
    visit.challenge_expires = min(now + 300, visit.started + VISIT_TTL)


def accept(conn, visit_id: str, result: VisitResult):
    result.receipt = token_urlsafe(16)
    if result.action == "booking":
        conn.execute("INSERT INTO bookings(visit_id, slot, confirmation) VALUES (?,?,?)",
                     (visit_id, result.slot, result.receipt))
    result.status = "accepted"
    result.challenge = None


@app.post("/session/service")
def lookup_service(body: ServiceLookup, request: Request):
    with database.transaction() as conn:
        visit = owned_visit(conn, request, body.visit_id, time(), "enquiry")
        if visit.result is not None:
            raise HTTPException(409, "This enquiry has already been submitted.")
        conn.execute("UPDATE visits SET lookup_count=lookup_count+1 WHERE id=?", (body.visit_id,))
    return {"description": SERVICE_DETAILS[body.service]}


@app.post("/session/submit")
def submit_visit(body: VisitSubmission, request: Request) -> VisitResult:
    return submit_action(body, request, "enquiry", service=body.service)


@app.post("/session/book")
def book_appointment(body: BookingSubmission, request: Request) -> VisitResult:
    return submit_action(body, request, "booking", slot=body.slot)


def submit_action(body: SubmissionBase, request: Request, action: Action,
                  service: Service | None = None, slot: Slot | None = None) -> VisitResult:
    state = request.app.state
    with database.transaction() as conn:
        now = time()
        visit = owned_visit(conn, request, body.visit_id, now, action)
        if visit.result is not None:
            if visit.result.slot != slot or (service is not None and visit.result.service != service):
                raise HTTPException(409, "This visit already has a different submission.")
            if visit.result.status == "pending" and now >= visit.challenge_expires:
                issue_challenge(visit, visit.result, now)
                save_visit(conn, body.visit_id, visit)
            return visit.result

        if body.evaluation_opt_in and not body.deletion_code:
            raise HTTPException(422, "A deletion code is required when opting in.")
        duration = max(0, now - visit.started)
        measurements = SessionMeasurements(
            **body.measurements.model_dump(), session_duration_s=duration,
            request_frequency=(visit.lookup_count + 1) / duration if duration else None,
        )
        prediction = None
        if state.model is not None:
            try:
                prediction = score_session(measurements, state.model)
            except (ValueError, RuntimeError, KeyError):
                logging.getLogger(__name__).error("Session scoring failed")
        result = VisitResult(
            measurements=measurements, action=action, slot=slot, service=service, status="pending",
            decision=prediction.decision if prediction else "verify",
            bot_score=prediction.bot_score if prediction else None,
            threshold=prediction.threshold if prediction else None,
        )
        if result.decision == "allow":
            accept(conn, body.visit_id, result)
        else:
            issue_challenge(visit, result, now)
        visit.result = result
        save_visit(conn, body.visit_id, visit)
        if body.evaluation_opt_in:
            evaluation_id = digest(body.deletion_code)
            inserted = conn.execute("""INSERT INTO evaluation_records
                (id, consented_at, notice_version, measurements, model_version, score,
                 threshold, decision, verification_outcome) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO NOTHING""", (
                evaluation_id, now, database.NOTICE_VERSION, measurements.model_dump_json(),
                state.model_version if prediction else None, result.bot_score, result.threshold,
                result.decision, "pending" if result.challenge else "not_requested"))
            if not inserted.rowcount:
                raise HTTPException(409, "Use a fresh deletion code for this visit.")
            conn.execute("UPDATE visits SET evaluation_id=? WHERE id=?", (evaluation_id, body.visit_id))
        return result


@app.post("/session/verify")
def verify_visit(body: Verification, request: Request) -> VisitResult:
    with database.transaction() as conn:
        now = time()
        visit = owned_visit(conn, request, body.visit_id, now)
        result = visit.result
        if result is None:
            raise HTTPException(409, "Submit the form before verification.")
        if result.status == "accepted":
            return result
        if now >= visit.challenge_expires or body.challenge_id != result.challenge.id:
            raise HTTPException(409, "Request the current question and try again.")
        if body.answer.strip() != visit.answer:
            raise HTTPException(422, "Incorrect answer. Try again.")
        accept(conn, body.visit_id, result)
        visit.answer = None
        save_visit(conn, body.visit_id, visit)
        conn.execute("""UPDATE evaluation_records SET verification_outcome='passed',
            verification_seconds=CASE WHEN notice_version='2' THEN max(0, ? - consented_at) END
            WHERE id=(SELECT evaluation_id FROM visits WHERE id=?)""", (now, body.visit_id))
        return result


@app.post("/evaluation/withdraw", status_code=204)
def withdraw(body: Withdrawal) -> Response:
    evaluation_id = digest(body.deletion_code)
    with database.transaction() as conn:
        conn.execute("DELETE FROM evaluation_records WHERE id=?", (evaluation_id,))
        conn.execute("UPDATE visits SET evaluation_id=NULL WHERE evaluation_id=?", (evaluation_id,))
    return Response(status_code=204)


@app.get("/contacts", response_class=FileResponse, include_in_schema=False)
def contacts_page():
    return FileResponse(STATIC_DIR / "contacts.html")


@app.get("/example.js", include_in_schema=False)
def contacts_script():
    return FileResponse(STATIC_DIR.parent / "example.js", media_type="text/javascript")
