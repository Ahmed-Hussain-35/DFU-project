import os, time
from collections import defaultdict, deque
from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text

from .models import init_db, engine
from .routers import auth_router, visits_router, messages_router, ws_router, admin_router

app = FastAPI(title="DFU Clinical Platform")

ALLOWED_ORIGINS = [o.strip() for o in os.getenv("ALLOWED_ORIGINS", "http://localhost:8010,http://127.0.0.1:8010").split(",") if o.strip()]
app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS,
                   allow_methods=["*"], allow_headers=["*"])

_RATE_BUCKETS = defaultdict(deque)
_RATE_RULES = {
    "/auth/login": (20, 60),
    "/auth/register": (15, 60),
    "/auth/google": (20, 60),
    "/visits/upload": (10, 60),
}


@app.middleware("http")
async def security_and_rate_limit(request: Request, call_next):
    path = request.url.path
    if os.getenv("DISABLE_RATE_LIMIT") != "1" and path in _RATE_RULES:
        max_req, window = _RATE_RULES[path]
        client_ip = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip() or (request.client.host if request.client else "unknown")
        key = f"{client_ip}:{path}"
        now = time.monotonic()
        q = _RATE_BUCKETS[key]
        while q and now - q[0] > window:
            q.popleft()
        if len(q) >= max_req:
            return JSONResponse(status_code=429, content={"detail": "Too many requests. Please wait a minute."})
        q.append(now)

    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return response


app.include_router(auth_router.router)
app.include_router(visits_router.router)
app.include_router(messages_router.router)
app.include_router(ws_router.router)
app.include_router(admin_router.router)


@app.on_event("startup")
def on_startup():
    init_db()


@app.get("/health")
def health():
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return {"status": "ok"}


app.mount("/", StaticFiles(directory="static", html=True), name="static")
