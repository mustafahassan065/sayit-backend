"""SAYIT AI backend.   Run:  uvicorn main:app --host 127.0.0.1 --port 8001"""
import os

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

import models  # noqa: F401  (registers the tables)
from database import Base, engine

Base.metadata.create_all(bind=engine)

import auth_routes  # noqa: E402
import support_chat  # noqa: E402
import voice_model  # noqa: E402

app = FastAPI(title="SAYIT AI", docs_url=None, redoc_url=None)

_front = os.getenv("FRONTEND_URL", "https://sayitai.tech").rstrip("/")
_origins = {_front, _front.replace("://", "://www.")}
if os.getenv("DEV_ORIGINS"):
    _origins |= {o.strip() for o in os.getenv("DEV_ORIGINS").split(",") if o.strip()}     # e.g. http://localhost:3000 while developing
app.add_middleware(CORSMiddleware, allow_origins=sorted(_origins), allow_credentials=True, allow_methods=["*"], allow_headers=["*"], expose_headers=["Retry-After"])

app.include_router(auth_routes.router)
app.include_router(voice_model.router)
app.include_router(support_chat.router)


@app.get("/health")
def health():
    return {"ok": True}