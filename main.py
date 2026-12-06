import asyncio
import json
import logging
import math
import os
import re
from hashlib import file_digest, sha256
from contextlib import suppress

import database
import inspect_logs
import security
import scorer
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from secrets import randbelow, token_urlsafe
from secrets import compare_digest
from time import perf_counter, time
from typing import Annotated, Literal

import joblib
from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, NonNegativeFloat, NonNegativeInt, model_validator

from logger import configure_logging, log_event, spike_monitor
from mouse_features import FEATURE_NAMES, trajectory_features

MODEL_PATH = Path(__file__).resolve().parent / "models" / "random_forest_mouse.joblib"
LEGACY_MODEL_PATH = Path(__file__).resolve().parent / "models" / "random_forest_both.joblib"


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


@asynccontextmanager
async def lifespan(app: FastAPI):
    app.state.turnstile = security.turnstile_config()
    log_dir = configure_logging()
    spike_monitor.reset()
    log_event("app.startup", "Starting Passive CAPTCHA API", log_dir=str(log_dir))
    try:
        with MODEL_PATH.open("rb") as stream:
            app.state.mouse_model_version = file_digest(stream, "sha256").hexdigest()
            stream.seek(0)
            app.state.mouse_model = joblib.load(stream)
        if tuple(app.state.mouse_model["features"]) != FEATURE_NAMES:
            raise ValueError("Mouse model features do not match mouse_features.FEATURE_NAMES")
        log_event(
            "model.loaded",
            "Loaded mouse trajectory model artifact",
            model_path=MODEL_PATH.name,
            model_version=app.state.mouse_model_version,
            threshold=app.state.mouse_model["threshold"],
            features=app.state.mouse_model["features"],
        )
    except FileNotFoundError:
        app.state.mouse_model = None
        app.state.mouse_model_version = None
        log_event(
            "model.missing",
            "Mouse trajectory model artifact not found; falling back to verification",
            level=logging.WARNING,
            model_path=MODEL_PATH.name,
        )
    try:
        with LEGACY_MODEL_PATH.open("rb") as stream:
            app.state.legacy_model_version = file_digest(stream, "sha256").hexdigest()
            stream.seek(0)
            app.state.legacy_model = joblib.load(stream)
        if tuple(app.state.legacy_model["features"]) != scorer.LEGACY_FEATURE_NAMES:
            raise ValueError("Legacy model features do not match the CERTH feature contract")
        log_event("model.loaded", "Loaded CERTH/mouse model artifact",
                  model_path=LEGACY_MODEL_PATH.name,
                  model_version=app.state.legacy_model_version,
                  threshold=scorer.LEGACY_THRESHOLD,
                  features=app.state.legacy_model["features"])
    except FileNotFoundError:
        app.state.legacy_model = None
        app.state.legacy_model_version = None
        log_event("model.missing", "CERTH/mouse model artifact not found; falling back to verification",
                  level=logging.WARNING, model_path=LEGACY_MODEL_PATH.name)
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
    visit_id = getattr(request.state, "owned_visit_id", None)
    if visit_id and request.url.path not in {"/session/telemetry", "/session/verify"}:
        database.record_visit_request(
            visit_id, (time(), request.method, request.url.path, response.status_code,
                       int(response.headers.get("content-length", "0"))))
    if spike_monitor.should_emit_alert(snap):
        log_event(
            "spike.detected",
            f"Traffic spike detected: {snap['total_requests']} requests in {snap['window_seconds']}s (status={snap['spike_status']})",
            level=logging.WARNING,
            **snap,
        )
    return response


@app.middleware("http")
async def limit_telemetry_body(request: Request, call_next):
    if request.url.path in {"/session/telemetry", "/session/submit", "/session/book"}:
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_TELEMETRY_BYTES:
                return JSONResponse({"detail": "Payload too large."}, status_code=413)
            body.extend(chunk)
        # FastAPI still needs the validated body for its normal request parsing.
        request._body = bytes(body)
    return await call_next(request)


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
    artifact = request.app.state.mouse_model
    legacy = request.app.state.legacy_model
    request_id = getattr(request.state, "request_id", None)
    log_event(
        "model.info",
        "Served model contract metadata",
        request_id=request_id,
        model_available=artifact is not None and legacy is not None,
        model_version=request.app.state.mouse_model_version,
        threshold=artifact["threshold"] if artifact else None,
    )
    return {"contract_version": "2.0", "model_version": request.app.state.mouse_model_version,
            "features": artifact["features"] if artifact else None,
            "threshold": artifact["threshold"] if artifact and not request.app.state.turnstile else None,
            "legacy_model_version": request.app.state.legacy_model_version,
            "legacy_features": legacy["features"] if legacy else None,
            "legacy_threshold": scorer.LEGACY_THRESHOLD if legacy and not request.app.state.turnstile else None,
            "legacy_min_mouse_points": scorer.LEGACY_MIN_MOUSE_POINTS}


def score_session(features: dict[str, float], mouse_artifact, legacy_artifact) -> scorer.Assessment:
    """Keep model evaluation isolated from submission and receipt handling."""
    return scorer.assess(features, mouse_artifact, legacy_artifact)


STATIC_DIR = Path(__file__).resolve().parent / "static"
app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


@app.get("/demo", response_class=FileResponse, include_in_schema=False)
def demo():
    return FileResponse(STATIC_DIR / "demo.html")

@app.get("/demo/booking", response_class=FileResponse, include_in_schema=False)
def booking_demo():
    return FileResponse(STATIC_DIR / "demo.html")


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
    evaluation_opt_in: bool = Field(default=False, strict=True)
    deletion_code: DeletionCode | None = None
    events: list[dict] = Field(default_factory=list)


class VisitSubmission(SubmissionBase):
    service: Service | None = None


class BookingSubmission(SubmissionBase):
    slot: Slot


class Challenge(BaseModel):
    id: str
    type: Literal["arithmetic", "turnstile"]
    prompt: str | None = None
    site_key: str | None = None


class Verification(BaseModel):
    visit_id: VisitId
    challenge_id: VisitId
    answer: Annotated[str, Field(max_length=32)] | None = None
    turnstile_token: Annotated[str, Field(max_length=2048)] | None = None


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
    moves: list[tuple[int, float, float]] = field(default_factory=list)
    last_event_time: float | None = None
    first_event_time: float | None = None
    click_count: int = 0
    left_clicks: int = 0
    right_clicks: int = 0
    middle_clicks: int = 0
    requests: list[tuple[float, str, str, int, int]] = field(default_factory=list)
    touch_seen: bool = False
    keydown_seen: bool = False
    scroll_count: int = 0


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
    request.state.owned_visit_id = visit_id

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
    request.state.owned_visit_id = visit_id
    result = VisitResult.model_validate_json(row["result"]) if row["result"] else None
    return Visit(started=row["started"], answer=row["answer"],
                 challenge_expires=row["challenge_expires"], result=result,
                 lookup_count=row["lookup_count"],
                 moves=[tuple(point) for point in json.loads(row["moves_json"])],
                 last_event_time=row["last_event_time"], first_event_time=row["first_event_time"],
                 click_count=row["click_count"], left_clicks=row["left_clicks"],
                 right_clicks=row["right_clicks"], middle_clicks=row["middle_clicks"],
                 requests=[tuple(item) for item in json.loads(row["requests_json"])],
                 touch_seen=bool(row["touch_seen"]), keydown_seen=bool(row["keydown_seen"]),
                 scroll_count=row["scroll_count"])


def save_visit(conn, visit_id, visit):
    conn.execute("""UPDATE visits SET result=?, answer=?, challenge_expires=?, moves_json=?,
        last_event_time=?, first_event_time=?, click_count=?, left_clicks=?, right_clicks=?,
        middle_clicks=?, touch_seen=?, keydown_seen=?, scroll_count=? WHERE id=?""",
        (visit.result.model_dump_json() if visit.result else None, visit.answer,
         visit.challenge_expires, json.dumps(visit.moves, separators=(",", ":")),
         visit.last_event_time, visit.first_event_time, visit.click_count, visit.left_clicks,
         visit.right_clicks, visit.middle_clicks, int(visit.touch_seen),
         int(visit.keydown_seen), visit.scroll_count, visit_id))


def issue_challenge(visit: Visit, result: VisitResult, now: float, turnstile=None):
    if turnstile:
        result.challenge = Challenge(id=token_urlsafe(16), type="turnstile",
                                     site_key=turnstile["site_key"])
        visit.answer = None
    else:
        left, right = randbelow(9) + 1, randbelow(9) + 1
        result.challenge = Challenge(id=token_urlsafe(16), type="arithmetic",
                                     prompt=f"What is {left} plus {right}?")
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


MAX_TELEMETRY_BYTES = 64 * 1024
MAX_EVENTS_PER_BATCH = 60
MAX_MOVES_PER_VISIT = 10000


def event_number(value, name: str, low: float, high: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise HTTPException(403, f"Invalid {name}.")
    number = float(value)
    if not math.isfinite(number) or not low <= number <= high:
        raise HTTPException(403, f"Invalid {name}.")
    return number


def apply_events(visit: Visit, events, now: float) -> int:
    """Validate a complete batch before changing the visit's telemetry state."""
    if not isinstance(events, list):
        raise HTTPException(403, "Expected events array.")
    if len(events) > MAX_EVENTS_PER_BATCH:
        raise HTTPException(413, "Too many events.")
    moves = []
    clicks = scrolls = 0
    button_counts = [0, 0, 0]
    touch = keydown = False
    previous = visit.last_event_time
    first = visit.first_event_time
    for event in events:
        if not isinstance(event, dict) or event.get("type") not in {"move", "click", "touch", "keydown", "scroll"}:
            raise HTTPException(403, "Invalid event.")
        expected_keys = ({"type", "t", "x", "y"} if event["type"] == "move" else
                         {"type", "t", "button"} if event["type"] == "click" else
                         {"type", "t"})
        if set(event) != expected_keys:
            raise HTTPException(403, "Invalid event fields.")
        timestamp = event_number(event.get("t"), "timestamp", 0, 4_000_000_000_000)
        if previous is not None and timestamp < previous:
            raise HTTPException(403, "Out-of-order telemetry timestamp.")
        previous = timestamp
        if first is None:
            first = timestamp
        if event["type"] == "move":
            x = event_number(event.get("x"), "x", -100, 10000)
            y = event_number(event.get("y"), "y", -100, 10000)
            moves.append((int(timestamp), x, y))
        elif event["type"] == "click":
            button = event.get("button")
            if isinstance(button, bool) or button not in (0, 1, 2):
                raise HTTPException(403, "Invalid mouse button.")
            clicks += 1
            button_counts[button] += 1
        elif event["type"] == "touch":
            touch = True
        elif event["type"] == "keydown":
            keydown = True
        else:
            scrolls += 1
    if len(visit.moves) + len(moves) > MAX_MOVES_PER_VISIT:
        raise HTTPException(429, "Too many mouse events for one visit.")
    if first is not None and previous is not None and (previous - first) / 1000 > now - visit.started + 5:
        raise HTTPException(403, "Mouse duration exceeds visit duration.")
    visit.moves.extend(moves)
    visit.first_event_time = first
    visit.last_event_time = previous
    visit.click_count += clicks
    visit.left_clicks += button_counts[0]
    visit.middle_clicks += button_counts[1]
    visit.right_clicks += button_counts[2]
    visit.touch_seen |= touch
    visit.keydown_seen |= keydown
    visit.scroll_count += scrolls
    return len(events)


@app.post("/session/telemetry")
async def telemetry(request: Request):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
        raise HTTPException(403, "Expected application/json.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_TELEMETRY_BYTES:
            raise HTTPException(413, "Payload too large.")
        body.extend(chunk)
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(403, "Invalid JSON.") from None
    if not isinstance(payload, dict) or not isinstance(payload.get("visit_id"), str) or not re.fullmatch(
            r"[A-Za-z0-9_-]{22}", payload["visit_id"]):
        raise HTTPException(403, "Invalid visit ID.")
    if not database.consume_limit(f"telemetry:{client_key(request)}", 240, time()):
        raise HTTPException(429, "Too many telemetry requests.")
    with database.transaction() as conn:
        visit = owned_visit(conn, request, payload["visit_id"], time())
        if visit.result is not None:
            raise HTTPException(409, "Visit already submitted.")
        accepted = apply_events(visit, payload.get("events"), time())
        save_visit(conn, payload["visit_id"], visit)
    log_event("session.telemetry", "Visit telemetry accepted", visit_id=payload["visit_id"],
              accepted=accepted, move_count=len(visit.moves), click_count=visit.click_count,
              scroll_count=visit.scroll_count)
    return {"accepted": accepted}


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
                issue_challenge(visit, visit.result, now, state.turnstile)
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
        if len(json.dumps(body.events, separators=(",", ":")).encode()) > MAX_TELEMETRY_BYTES:
            raise HTTPException(413, "Payload too large.")
        apply_events(visit, body.events, now)
        duration = max(0, now - visit.started)
        measurements = SessionMeasurements(
            **body.measurements.model_dump(), session_duration_s=duration,
            request_frequency=(visit.lookup_count + 1) / duration if duration else None,
        )
        prediction = None
        reason = "insufficient_mouse_telemetry" if len(visit.moves) < 20 else None
        replayed = False
        if reason is None:
            coordinates = [[x, y] for _, x, y in visit.moves[:50]]
            trace_hash = sha256(json.dumps(coordinates, separators=(",", ":")).encode()).hexdigest()
            inserted = conn.execute("INSERT OR IGNORE INTO trace_hashes(trace_hash, created_at) VALUES (?, ?)",
                                    (trace_hash, now))
            replayed = inserted.rowcount == 0
            if replayed:
                reason = "replayed_mouse_trajectory"
        features = scorer.feature_row(visit) if reason is None else None
        if reason is None and state.mouse_model is not None and state.legacy_model is not None:
            try:
                prediction = score_session(features, state.mouse_model, state.legacy_model)
            except (ValueError, RuntimeError, KeyError) as exc:
                reason = "scoring_error"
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
        elif reason is None:
            reason = "model_unavailable"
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
        if result.decision == "allow":
            accept(conn, body.visit_id, result)
        else:
            issue_challenge(visit, result, now, state.turnstile)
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
                (state.legacy_model_version if prediction and prediction.model_used == "legacy"
                 else state.mouse_model_version if prediction else None), result.bot_score, result.threshold,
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
        model_version=state.mouse_model_version if prediction else None,
        legacy_model_version=state.legacy_model_version if prediction else None,
        move_count=len(visit.moves),
        click_count=visit.click_count,
        scroll_count=visit.scroll_count,
        feature_count=len(features) if features else 0,
        replayed=replayed,
        mouse_score=prediction.mouse_score if prediction else None,
        legacy_score=prediction.legacy_score if prediction else None,
        model_used=prediction.model_used if prediction else None,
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
            via="model_allow",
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
            reason="score_above_threshold" if prediction else reason,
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
    turnstile = request.app.state.turnstile
    with database.transaction() as conn:
        prior = owned_visit(conn, request, body.visit_id, time())
        if prior.result is not None and prior.result.status == "accepted":
            if turnstile:
                raise HTTPException(403, "Verification token already used.")
            return public_result(prior.result, bool(turnstile))
    if not database.consume_limit(f"verify-ip:{client_key(request)}", 120, time()):
        raise HTTPException(429, "Too many verification attempts. Try again shortly.")
    if turnstile:
        if (prior.result is None or prior.result.challenge is None or
                prior.result.challenge.type != "turnstile" or
                time() >= prior.challenge_expires or
                body.challenge_id != prior.result.challenge.id):
            raise HTTPException(409, "Request the current challenge and try again.")
        if not body.turnstile_token or not security.verify_turnstile(
                body.turnstile_token, prior.result.action, turnstile):
            raise HTTPException(403, "Verification failed. Refresh the check and try again.")
        if not database.use_verified_token(digest(body.turnstile_token), time()):
            raise HTTPException(403, "Verification token already used.")
    elif (body.answer or "").strip() != prior.answer and not database.consume_limit(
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
        if not turnstile and (body.answer or "").strip() != visit.answer:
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
            verification_seconds=CASE WHEN notice_version IN ('2', '3') THEN max(0, ? - consented_at) END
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
    return public_result(result, bool(turnstile))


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
