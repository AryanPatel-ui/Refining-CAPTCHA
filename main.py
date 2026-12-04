import asyncio
import logging
import os
from hashlib import file_digest, sha256
from contextlib import suppress

import database
import inspect_logs
import security
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from secrets import randbelow, token_urlsafe
from secrets import compare_digest
from time import perf_counter, time
from typing import Annotated, Literal

import joblib
import pandas as pd
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt, model_validator

from logger import configure_logging, log_event, spike_monitor

MODEL_PATH = Path(__file__).resolve().parent / "models" / "random_forest.joblib"


class BrowserMeasurements(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)

    mouse_movement_count: Annotated[NonNegativeInt, Field(le=100000)]
    avg_mouse_speed: Annotated[NonNegativeFloat, Field(le=100000)] | None
    mouse_direction_changes: Annotated[NonNegativeInt, Field(le=100000)]
    click_count: Annotated[NonNegativeInt, Field(le=100000)]
    avg_click_interval: Annotated[NonNegativeFloat, Field(le=10000000)] | None
    avg_key_interval_ms: Annotated[NonNegativeFloat, Field(le=10000000)] | None
    scroll_count: Annotated[NonNegativeInt, Field(le=100000)]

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
    app.state.turnstile = security.turnstile_config()
    log_dir = configure_logging()
    spike_monitor.reset()
    log_event("app.startup", "Starting Passive CAPTCHA API", log_dir=str(log_dir))
    try:
        with MODEL_PATH.open("rb") as stream:
            app.state.model_version = file_digest(stream, "sha256").hexdigest()
            stream.seek(0)
            app.state.model = joblib.load(stream)
        log_event(
            "model.loaded",
            "Loaded scoring model artifact",
            model_path=MODEL_PATH.name,
            model_version=app.state.model_version,
            threshold=app.state.model.get("threshold"),
            features=app.state.model.get("features"),
        )
    except FileNotFoundError:
        app.state.model = None
        app.state.model_version = None
        log_event(
            "model.missing",
            "Scoring model artifact not found; falling back to verification",
            level=logging.WARNING,
            model_path=MODEL_PATH.name,
        )
    database.initialize()
    database.purge()

    async def cleanup():
        log_event("cleanup.started", "Background purge loop started", interval_seconds=60)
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
        log_event("app.shutdown", "Passive CAPTCHA API shut down")


app = FastAPI(title="Passive CAPTCHA API", version="1.0", lifespan=lifespan)


@app.middleware("http")
async def log_requests(request: Request, call_next):
    request_id = token_urlsafe(8)
    request.state.request_id = request_id
    start = perf_counter()
    try:
        response = await call_next(request)
    except Exception as exc:
        duration_ms = round((perf_counter() - start) * 1000, 2)
        snap = spike_monitor.record_request(500)
        log_event(
            "http.error",
            f"{request.method} {request.url.path} raised unhandled error",
            level=logging.ERROR,
            request_id=request_id,
            method=request.method,
            path=request.url.path,
            status_code=500,
            duration_ms=duration_ms,
            error_type=type(exc).__name__,
            requests_in_window=snap["total_requests"],
            spike_active=snap["spike_active"],
        )
        raise

    duration_ms = round((perf_counter() - start) * 1000, 2)
    snap = spike_monitor.record_request(response.status_code)
    level = logging.WARNING if response.status_code >= 400 else logging.INFO
    log_event(
        "http.request",
        f"{request.method} {request.url.path} -> {response.status_code}",
        level=level,
        request_id=request_id,
        method=request.method,
        path=request.url.path,
        status_code=response.status_code,
        duration_ms=duration_ms,
        requests_in_window=snap["total_requests"],
        spike_active=snap["spike_active"],
    )
    if spike_monitor.should_emit_alert(snap):
        log_event(
            "spike.detected",
            f"Traffic spike detected: {snap['total_requests']} requests in {snap['window_seconds']}s (status={snap['spike_status']})",
            level=logging.WARNING,
            **snap,
        )
    return response


@app.get("/")
def home():
    return {"message": "Hello, FastAPI!"}


@app.get("/admin/report", include_in_schema=False)
def admin_report(request: Request, response: Response, mode: Literal["recent", "latest", "summary"],
                 limit: Annotated[int, Query(ge=1, le=5000)] = 100,
                 since_minutes: Annotated[float | None, Query(gt=0, allow_inf_nan=False)] = None,
                 window_seconds: Annotated[int, Query(ge=1)] = inspect_logs.SPIKE_WINDOW_SECONDS,
                 spike_threshold: Annotated[int, Query(ge=1)] = inspect_logs.SPIKE_REQUEST_THRESHOLD):
    token = os.getenv("CAPTCHA_REPORT_TOKEN")
    if not token:
        raise HTTPException(404)
    supplied = request.headers.get("authorization", "").encode()
    if not compare_digest(supplied, f"Bearer {token}".encode()):
        raise HTTPException(401, "Invalid report credentials.")
    response.headers["Cache-Control"] = "no-store"
    if mode == "latest":
        return inspect_logs.latest_visit(database.DB_PATH)
    log_file = inspect_logs.LOG_DIR / "events.jsonl"
    if mode == "recent":
        return inspect_logs.recent_visits(log_file, limit, since_minutes)
    events = inspect_logs.load_events(log_file, since_minutes)
    return inspect_logs.analyze_events(events, window_seconds=window_seconds, spike_threshold=spike_threshold)

@app.get("/v1/model")
def model_info(request: Request):
    artifact = request.app.state.model
    request_id = getattr(request.state, "request_id", None)
    log_event(
        "model.info",
        "Served model contract metadata",
        request_id=request_id,
        model_available=artifact is not None,
        model_version=request.app.state.model_version,
        threshold=artifact["threshold"] if artifact else None,
    )
    return {"contract_version": "1.0", "model_version": request.app.state.model_version,
            "features": artifact["features"] if artifact else None,
            "threshold": artifact["threshold"] if artifact and not request.app.state.turnstile else None}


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
VisitId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{22}$", max_length=22)]


class Withdrawal(BaseModel):
    deletion_code: DeletionCode


Service = Literal["appointment", "status"]
SERVICE_DETAILS = {
    "appointment": "Request information about scheduling an appointment in this demonstration portal.",
    "status": "Request information about following up on a submitted demo enquiry.",
}


class ServiceLookup(BaseModel):
    visit_id: VisitId
    service: Service


Action = Literal["enquiry", "booking"]
Slot = Literal["morning", "afternoon"]


class SubmissionBase(BaseModel):
    model_config = ConfigDict(extra="forbid")
    visit_id: VisitId
    measurements: BrowserMeasurements
    turnstile_token: Annotated[str, Field(max_length=2048)] | None = None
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
    visit_id: VisitId
    challenge_id: VisitId
    answer: Annotated[str, Field(max_length=32)]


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
    request_id = getattr(request.state, "request_id", None)
    if not database.consume_limit(f"start:{client_key(request)}", 30, time()):
        raise HTTPException(429, "Too many visits. Try again shortly.")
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
    log_event("session.started", "Visit session started", request_id=request_id, visit_id=visit_id, action=action)
    config = request.app.state.turnstile
    return {"visit_id": visit_id, "turnstile_site_key": config["site_key"] if config else None}


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


def client_key(request: Request) -> str:
    # Do not trust a caller-supplied X-Forwarded-For header here.
    return digest(request.client.host if request.client else "unknown")


def owned_visit(conn, request: Request, visit_id: str, now: float, action: Action | None = None) -> Visit:
    request_id = getattr(request.state, "request_id", None)
    row = conn.execute("SELECT * FROM visits WHERE id = ?", (visit_id,)).fetchone()
    if row is None or now - row["started"] >= VISIT_TTL:
        log_event(
            "session.rejected",
            "Visit expired or unknown",
            level=logging.WARNING,
            request_id=request_id,
            visit_id=visit_id,
            status_code=410,
            reason="visit_expired_or_missing",
        )
        raise HTTPException(410, "Visit expired. Start a new visit.")
    secret = request.cookies.get(f"visit_{visit_id}", "")
    if not compare_digest(digest(secret), row["cookie_hash"]):
        log_event(
            "session.rejected",
            "Visit ownership cookie missing or invalid",
            level=logging.WARNING,
            request_id=request_id,
            visit_id=visit_id,
            status_code=403,
            reason="invalid_or_missing_cookie",
        )
        raise HTTPException(403, "Visit cookie missing. Start a new visit.")
    if action is not None and row["action"] != action:
        log_event(
            "session.rejected",
            "Visit belongs to a different action",
            level=logging.WARNING,
            request_id=request_id,
            visit_id=visit_id,
            status_code=409,
            reason="action_mismatch",
            expected_action=action,
            actual_action=row["action"],
        )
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


def public_result(result: VisitResult, secure_mode: bool) -> VisitResult:
    if not secure_mode:
        return result
    return result.model_copy(update={"bot_score": None, "threshold": None})


@app.post("/session/service")
def lookup_service(body: ServiceLookup, request: Request):
    request_id = getattr(request.state, "request_id", None)
    with database.transaction() as conn:
        visit = owned_visit(conn, request, body.visit_id, time(), "enquiry")
        if visit.result is not None:
            log_event(
                "session.service_lookup_rejected",
                "Service lookup rejected after submission",
                level=logging.WARNING,
                request_id=request_id,
                visit_id=body.visit_id,
                service=body.service,
                status_code=409,
                reason="already_submitted",
            )
            raise HTTPException(409, "This enquiry has already been submitted.")
        conn.execute("UPDATE visits SET lookup_count=lookup_count+1 WHERE id=?", (body.visit_id,))
        lookup_count = visit.lookup_count + 1
    log_event(
        "session.service_lookup",
        "Service lookup recorded",
        request_id=request_id,
        visit_id=body.visit_id,
        service=body.service,
        lookup_count=lookup_count,
    )
    return {"description": SERVICE_DETAILS[body.service]}


@app.post("/session/submit")
def submit_visit(body: VisitSubmission, request: Request) -> VisitResult:
    return submit_action(body, request, "enquiry", service=body.service)


@app.post("/session/book")
def book_appointment(body: BookingSubmission, request: Request) -> VisitResult:
    return submit_action(body, request, "booking", slot=body.slot)


def submit_action(body: SubmissionBase, request: Request, action: Action,
                  service: Service | None = None, slot: Slot | None = None) -> VisitResult:
    request_id = getattr(request.state, "request_id", None)
    state = request.app.state
    if not database.consume_limit(f"submit:{client_key(request)}", 60, time()):
        raise HTTPException(429, "Too many submissions. Try again shortly.")
    if state.turnstile:
        with database.transaction() as conn:
            existing = owned_visit(conn, request, body.visit_id, time(), action).result
        if existing is not None and existing.status == "pending":
            raise HTTPException(409, "Start a new visit for production verification.")
        if existing is None:
            if not security.verify_turnstile(body.turnstile_token, action, state.turnstile):
                raise HTTPException(403, "Verification failed. Refresh the check and try again.")
            if not database.use_verified_token(digest(body.turnstile_token), time()):
                raise HTTPException(403, "Verification already used. Refresh the check and try again.")
    with database.transaction() as conn:
        now = time()
        visit = owned_visit(conn, request, body.visit_id, now, action)
        if visit.result is not None:
            if visit.result.slot != slot or (service is not None and visit.result.service != service):
                log_event(
                    "session.submit_rejected",
                    "Submission conflicts with an earlier visit action",
                    level=logging.WARNING,
                    request_id=request_id,
                    visit_id=body.visit_id,
                    action=action,
                    status_code=409,
                    reason="different_submission",
                )
                raise HTTPException(409, "This visit already has a different submission.")
            if visit.result.status == "pending" and now >= visit.challenge_expires:
                issue_challenge(visit, visit.result, now)
                save_visit(conn, body.visit_id, visit)
                log_event(
                    "session.challenge_renewed",
                    "Renewed expired verification challenge",
                    request_id=request_id,
                    visit_id=body.visit_id,
                    action=action,
                    challenge_id=visit.result.challenge.id,
                    challenge_expires=visit.challenge_expires,
                )
            else:
                log_event(
                    "session.submit_replayed",
                    "Replayed existing visit submission result",
                    request_id=request_id,
                    visit_id=body.visit_id,
                    action=action,
                    status=visit.result.status,
                    decision=visit.result.decision,
                )
            return public_result(visit.result, bool(state.turnstile))

        if body.evaluation_opt_in and not body.deletion_code:
            log_event(
                "session.submit_rejected",
                "Evaluation opt-in missing deletion code",
                level=logging.WARNING,
                request_id=request_id,
                visit_id=body.visit_id,
                action=action,
                status_code=422,
                reason="missing_deletion_code",
            )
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
            except (ValueError, RuntimeError, KeyError) as exc:
                log_event(
                    "session.scoring_error",
                    "Session scoring failed; falling back to verification",
                    level=logging.ERROR,
                    request_id=request_id,
                    visit_id=body.visit_id,
                    action=action,
                    error_type=type(exc).__name__,
                    fallback_decision="verify",
                )
        else:
            log_event(
                "session.model_unavailable",
                "Scoring model unavailable; requiring verification",
                level=logging.WARNING,
                request_id=request_id,
                visit_id=body.visit_id,
                action=action,
                fallback_decision="verify",
            )
        result = VisitResult(
            measurements=measurements, action=action, slot=slot, service=service, status="pending",
            decision=prediction.decision if prediction else "verify",
            bot_score=prediction.bot_score if prediction else None,
            threshold=prediction.threshold if prediction else None,
        )
        if result.decision == "allow" or state.turnstile:
            accept(conn, body.visit_id, result)
        else:
            issue_challenge(visit, result, now)
        visit.result = result
        save_visit(conn, body.visit_id, visit)
        evaluation_recorded = False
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
                log_event(
                    "session.evaluation_rejected",
                    "Duplicate deletion code rejected for evaluation opt-in",
                    level=logging.WARNING,
                    request_id=request_id,
                    visit_id=body.visit_id,
                    action=action,
                    status_code=409,
                    reason="duplicate_deletion_code",
                )
                raise HTTPException(409, "Use a fresh deletion code for this visit.")
            conn.execute("UPDATE visits SET evaluation_id=? WHERE id=?", (evaluation_id, body.visit_id))
            evaluation_recorded = True

    model_available = prediction is not None
    spike_monitor.record_decision(result.decision, model_available=model_available)
    log_event(
        "session.scored",
        f"Session scored: action={action} decision={result.decision} status={result.status}",
        request_id=request_id,
        visit_id=body.visit_id,
        action=action,
        service=service,
        slot=slot,
        lookup_count=visit.lookup_count,
        model_available=model_available,
        model_version=state.model_version if prediction else None,
        bot_score=result.bot_score,
        threshold=result.threshold,
        decision=result.decision,
        status=result.status,
    )
    if result.status == "accepted":
        log_event(
            "session.accepted",
            "Session accepted immediately by passive score",
            request_id=request_id,
            visit_id=body.visit_id,
            action=action,
            via="turnstile" if state.turnstile else "model_allow",
            bot_score=result.bot_score,
            threshold=result.threshold,
        )
    else:
        log_event(
            "session.challenge_issued",
            "Verification challenge required for session",
            request_id=request_id,
            visit_id=body.visit_id,
            action=action,
            challenge_id=result.challenge.id,
            challenge_expires=visit.challenge_expires,
            reason="score_above_threshold" if prediction else "model_unavailable",
            bot_score=result.bot_score,
            threshold=result.threshold,
        )
    if evaluation_recorded:
        log_event(
            "session.evaluation_recorded",
            "Opt-in evaluation record stored",
            request_id=request_id,
            visit_id=body.visit_id,
            notice_version=database.NOTICE_VERSION,
            decision=result.decision,
            verification_outcome="pending" if result.challenge else "not_requested",
        )
    return public_result(result, bool(state.turnstile))


@app.post("/session/verify")
def verify_visit(body: Verification, request: Request) -> VisitResult:
    request_id = getattr(request.state, "request_id", None)
    if request.app.state.turnstile:
        raise HTTPException(404, "Arithmetic verification is disabled.")
    with database.transaction() as conn:
        prior = owned_visit(conn, request, body.visit_id, time())
        if prior.result is not None and prior.result.status == "accepted":
            return prior.result
    if not database.consume_limit(f"verify-ip:{client_key(request)}", 120, time()):
        raise HTTPException(429, "Too many verification attempts. Try again shortly.")
    if body.answer.strip() != prior.answer and not database.consume_limit(
            f"verify-visit:{body.visit_id}", 5, time(), VISIT_TTL):
        raise HTTPException(429, "Too many attempts for this visit.")
    with database.transaction() as conn:
        now = time()
        visit = owned_visit(conn, request, body.visit_id, now)
        result = visit.result
        if result is None:
            log_event(
                "session.verify_rejected",
                "Verification attempted before form submission",
                level=logging.WARNING,
                request_id=request_id,
                visit_id=body.visit_id,
                status_code=409,
                reason="not_submitted",
            )
            raise HTTPException(409, "Submit the form before verification.")
        if result.status == "accepted":
            log_event(
                "session.verify_replayed",
                "Verification replayed for already accepted visit",
                request_id=request_id,
                visit_id=body.visit_id,
                action=result.action,
                status="accepted",
            )
            return result
        if now >= visit.challenge_expires or body.challenge_id != result.challenge.id:
            spike_monitor.record_verification(False)
            log_event(
                "session.verify_rejected",
                "Verification rejected due to expired or mismatched challenge",
                level=logging.WARNING,
                request_id=request_id,
                visit_id=body.visit_id,
                challenge_id=body.challenge_id,
                status_code=409,
                reason="challenge_expired_or_mismatch",
            )
            raise HTTPException(409, "Request the current question and try again.")
        if body.answer.strip() != visit.answer:
            spike_monitor.record_verification(False)
            log_event(
                "session.verify_failed",
                "Verification answer incorrect",
                level=logging.WARNING,
                request_id=request_id,
                visit_id=body.visit_id,
                challenge_id=body.challenge_id,
                status_code=422,
                reason="incorrect_answer",
            )
            raise HTTPException(422, "Incorrect answer. Try again.")
        accept(conn, body.visit_id, result)
        visit.answer = None
        save_visit(conn, body.visit_id, visit)
        conn.execute("""UPDATE evaluation_records SET verification_outcome='passed',
            verification_seconds=CASE WHEN notice_version='2' THEN max(0, ? - consented_at) END
            WHERE id=(SELECT evaluation_id FROM visits WHERE id=?)""", (now, body.visit_id))

    spike_monitor.record_verification(True)
    log_event(
        "session.verify_passed",
        "Verification challenge passed and session accepted",
        request_id=request_id,
        visit_id=body.visit_id,
        action=result.action,
        challenge_id=body.challenge_id,
        verification_seconds=round(max(0.0, now - visit.started), 3),
        bot_score=result.bot_score,
        threshold=result.threshold,
    )
    return result


@app.post("/evaluation/withdraw", status_code=204)
def withdraw(body: Withdrawal, request: Request) -> Response:
    request_id = getattr(request.state, "request_id", None)
    evaluation_id = digest(body.deletion_code)
    with database.transaction() as conn:
        deleted_records = conn.execute("DELETE FROM evaluation_records WHERE id=?", (evaluation_id,)).rowcount
        unlinked_visits = conn.execute("UPDATE visits SET evaluation_id=NULL WHERE evaluation_id=?", (evaluation_id,)).rowcount
    log_event(
        "evaluation.withdrawn",
        "Processed evaluation withdrawal request",
        request_id=request_id,
        deleted_records=deleted_records,
        unlinked_visits=unlinked_visits,
    )
    return Response(status_code=204)


@app.get("/contacts", response_class=FileResponse, include_in_schema=False)
def contacts_page():
    return FileResponse(STATIC_DIR / "contacts.html")


@app.get("/example.js", include_in_schema=False)
def contacts_script():
    return FileResponse(STATIC_DIR.parent / "example.js", media_type="text/javascript")
