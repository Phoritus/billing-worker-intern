"""Local stand-in for the Kestrel Payments API.

Implements the subset of PROVIDER_API.md that the billing worker uses, plus
configurable, seeded fault injection so runs are reproducible.

Run with `billing provider`; interactive API docs at http://127.0.0.1:8099/docs.
"""
import hashlib
import json
import logging
import math
import random
import threading
import time
from typing import Optional

import uvicorn
from fastapi import APIRouter, Depends, FastAPI, Header, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

log = logging.getLogger("mock_provider")

API_KEY_PREFIX = "sk_test_"


class MockSettings(BaseSettings):
    """Fault injection knobs. Each field is read from MOCK_<NAME>."""

    model_config = SettingsConfigDict(env_prefix="MOCK_")

    seed: int = 42
    rate_5xx: float = Field(0.06, ge=0, le=1)
    rate_429: float = Field(0.06, ge=0, le=1)
    rate_timeout: float = Field(0.0, ge=0, le=1)
    rate_slow_success: float = Field(0.0, ge=0, le=1)
    decline_rate: float = Field(0.02, ge=0, le=1)
    hang_seconds: float = 10.0
    latency_ms: float = 15.0

    @classmethod
    def reliable(cls, **overrides) -> "MockSettings":
        base = dict(rate_5xx=0.0, rate_429=0.0, rate_timeout=0.0, rate_slow_success=0.0,
                    decline_rate=0.0, latency_ms=0.0)
        return cls(**{**base, **overrides})


# --- API models ---

class ChargeCreate(BaseModel):
    customer: str = Field(min_length=1)
    amount: StrictInt = Field(ge=50)
    currency: str = Field(min_length=3, max_length=3)
    description: Optional[str] = None
    metadata: dict[str, str] = Field(default_factory=dict, max_length=20)

    @field_validator("currency")
    @classmethod
    def _lower(cls, v: str) -> str:
        return v.lower()


class Charge(BaseModel):
    id: str
    object: str = "charge"
    amount: int
    currency: str
    customer: str
    description: Optional[str]
    metadata: dict[str, str]
    status: str = "succeeded"
    created: int


class ChargeList(BaseModel):
    object: str = "list"
    data: list[Charge]
    has_more: bool


class APIError(Exception):
    def __init__(self, status: int, type_: str, message: str,
                 code: Optional[str] = None, headers: Optional[dict] = None):
        self.status, self.type, self.message, self.code = status, type_, message, code
        self.headers = headers or {}

    def body(self) -> dict:
        err = {"type": self.type, "message": self.message}
        if self.code:
            err["code"] = self.code
        return {"error": err}


# --- state ---

class State:
    def __init__(self, settings: MockSettings):
        self.settings = settings
        self.lock = threading.Lock()
        self.reset()

    def reset(self) -> None:
        self.rng = random.Random(self.settings.seed)
        self.charges: list[Charge] = []          # in creation order
        self.charges_by_id: dict[str, Charge] = {}
        self.idempotency: dict[str, dict] = {}   # key -> {"hash", "status", "body"}
        self.throttled_until: dict[str, float] = {}
        self.counter = 0
        self.stats = {"requests": 0, "ok": 0, "5xx": 0, "429": 0, "timeout": 0,
                      "slow_success": 0, "declined": 0, "replayed": 0}

    def declines(self, customer: str) -> bool:
        h = hashlib.sha256(f"{self.settings.seed}:{customer}".encode()).digest()
        return int.from_bytes(h[:4], "big") / 2**32 < self.settings.decline_rate

    def new_charge(self, params: ChargeCreate) -> Charge:
        self.counter += 1
        suffix = hashlib.sha1(f"{self.settings.seed}:{self.counter}".encode()).hexdigest()[:14]
        charge = Charge(id=f"ch_{suffix}", created=int(time.time()), **params.model_dump())
        self.charges.append(charge)
        self.charges_by_id[charge.id] = charge
        return charge


def create_app(settings: Optional[MockSettings] = None) -> FastAPI:
    settings = settings or MockSettings()
    state = State(settings)

    app = FastAPI(title="Kestrel Payments API (local mock)", version="1")
    app.state.mock = state

    @app.exception_handler(APIError)
    async def _api_error(request: Request, exc: APIError):
        return JSONResponse(exc.body(), status_code=exc.status, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError):
        first = exc.errors()[0]
        field = ".".join(str(p) for p in first["loc"] if p != "body")
        err = APIError(400, "invalid_request_error", f"Invalid {field}: {first['msg']}", "parameter_invalid")
        return JSONResponse(err.body(), status_code=400)

    def require_api_key(authorization: str = Header("")) -> None:
        if not authorization.startswith("Bearer " + API_KEY_PREFIX):
            raise APIError(401, "authentication_error", "Invalid API key provided.")

    api = APIRouter(prefix="/v1", dependencies=[Depends(require_api_key)])

    def rate_limited(retry_after: int) -> APIError:
        return APIError(429, "rate_limit_error", "Too many requests. Please retry later.",
                        "rate_limited", headers={"Retry-After": str(retry_after)})

    @api.post("/charges", response_model=Charge)
    def create_charge(params: ChargeCreate,
                      idempotency_key: Optional[str] = Header(None, alias="Idempotency-Key")):
        customer = params.customer
        req_hash = hashlib.sha256(json.dumps(params.model_dump(), sort_keys=True).encode()).hexdigest()

        if settings.latency_ms:
            time.sleep(settings.latency_ms / 1000)

        hang = False
        outcome = None
        with state.lock:
            state.stats["requests"] += 1
            stored = state.idempotency.get(idempotency_key) if idempotency_key else None
            if stored and stored["hash"] != req_hash:
                raise APIError(400, "idempotency_error",
                               "Keys for idempotent requests can only be used with the same parameters "
                               "they were first used with.", "idempotency_key_reused")

            now = time.monotonic()
            until = state.throttled_until.get(customer, 0)
            if now < until:
                state.stats["429"] += 1
                retry_after = max(1, math.ceil(until - now))
                log.info("POST /v1/charges %s -> 429 (still throttled, %ss)", customer, retry_after)
                raise rate_limited(retry_after)

            roll = state.rng.random()
            t_5xx = settings.rate_5xx
            t_429 = t_5xx + settings.rate_429
            t_timeout = t_429 + settings.rate_timeout
            t_slow = t_timeout + settings.rate_slow_success

            if roll < t_5xx:
                status = state.rng.choice([500, 502, 503])
                state.stats["5xx"] += 1
                log.info("POST /v1/charges %s -> %s", customer, status)
                raise APIError(status, "api_error", "An unexpected error occurred on our end.")
            if roll < t_429:
                retry_after = state.rng.choice([1, 2])
                state.throttled_until[customer] = now + retry_after
                state.stats["429"] += 1
                log.info("POST /v1/charges %s -> 429 (Retry-After %s)", customer, retry_after)
                raise rate_limited(retry_after)
            if roll < t_timeout:
                state.stats["timeout"] += 1
                log.info("POST /v1/charges %s -> (no response for %ss)", customer, settings.hang_seconds)
            else:
                hang = roll < t_slow
                if stored:
                    state.stats["replayed"] += 1
                    outcome = (stored["status"], stored["body"], True)
                elif state.declines(customer):
                    state.stats["declined"] += 1
                    body = APIError(402, "card_error", "Your card was declined.", "card_declined").body()
                    outcome = (402, body, False)
                else:
                    charge = state.new_charge(params)
                    state.stats["ok"] += 1
                    outcome = (200, charge.model_dump(), False)
                if idempotency_key and not stored:
                    state.idempotency[idempotency_key] = {
                        "hash": req_hash, "status": outcome[0], "body": outcome[1]}
                if hang:
                    state.stats["slow_success"] += 1
                log.info("POST /v1/charges %s -> %s%s%s", customer, outcome[0],
                         " (replayed)" if outcome[2] else "",
                         f" (response delayed {settings.hang_seconds}s)" if hang else "")

        if outcome is None:
            time.sleep(settings.hang_seconds)
            raise APIError(504, "api_error", "Gateway timeout.")
        if hang:
            time.sleep(settings.hang_seconds)

        status, body, replayed = outcome
        headers = {}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        if replayed:
            headers["Idempotent-Replayed"] = "true"
        return JSONResponse(body, status_code=status, headers=headers)

    @api.get("/charges/{charge_id}", response_model=Charge)
    def get_charge(charge_id: str):
        with state.lock:
            charge = state.charges_by_id.get(charge_id)
        if charge is None:
            raise APIError(404, "invalid_request_error", f"No such charge: '{charge_id}'", "resource_missing")
        return charge

    @api.get("/charges", response_model=ChargeList)
    def list_charges(limit: int = Query(10, ge=1, le=100),
                     customer: Optional[str] = None,
                     starting_after: Optional[str] = None):
        with state.lock:
            items = list(reversed(state.charges))  # newest first
        if customer:
            items = [c for c in items if c.customer == customer]
        if starting_after:
            ids = [c.id for c in items]
            if starting_after not in ids:
                raise APIError(400, "invalid_request_error", "Invalid starting_after.", "parameter_invalid")
            items = items[ids.index(starting_after) + 1:]
        return ChargeList(data=items[:limit], has_more=len(items) > limit)

    app.include_router(api)

    # --- mock-only endpoints, not part of the real API ---

    @app.get("/_mock/stats", include_in_schema=False)
    def mock_stats():
        with state.lock:
            return {"settings": settings.model_dump(), "stats": state.stats,
                    "charges": len(state.charges)}

    @app.post("/_mock/reset", include_in_schema=False)
    def mock_reset():
        with state.lock:
            state.reset()
        log.info("state reset")
        return {"ok": True}

    return app


def serve(host: str = "127.0.0.1", port: int = 8099, reliable: bool = False) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    settings = MockSettings.reliable() if reliable else MockSettings()
    log.info("starting on %s:%s with %s", host, port, settings)
    uvicorn.run(create_app(settings), host=host, port=port, log_level="warning")


if __name__ == "__main__":
    serve()
