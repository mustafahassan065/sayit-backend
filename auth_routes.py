"""Sign up, log in (email or Google), unsubscribe."""
import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from urllib.parse import quote, urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

import auth
import email_service as es
import models
import schemas
from database import SessionLocal, get_db

router = APIRouter(prefix="/auth", tags=["auth"])

_hits = {}


def _limit(ip: str, per_hour: int = 12):
    """Very small brake against bots: at most 12 sign-up/log-in tries per hour from one address."""
    now = time.time()
    arr = [t for t in _hits.get(ip, []) if now - t < 3600]
    if len(arr) >= per_hour:
        raise HTTPException(status_code=429, detail="Too many attempts. Please try again in a little while.")
    arr.append(now)
    _hits[ip] = arr
    if len(_hits) > 5000:
        _hits.clear()


def _ip(request: Request) -> str:
    return (request.headers.get("x-forwarded-for", "").split(",")[0].strip() or (request.client.host if request.client else "?"))


def _by_email(db: Session, email: str):
    """One person = one account, whatever the capitalisation of the e-mail (Google gives lower case). A paid subscription is stored under this account."""
    e = str(email or "").strip().lower()
    return db.query(models.User).filter(func.lower(models.User.email) == e).first() if e else None


def _after_signup(user_id: int, method: str = "email"):
    """Welcome email to the customer + "new user" notice to the admin, in the background so signing up is never slowed down."""
    def work():
        db = SessionLocal()
        try:
            u = db.query(models.User).filter(models.User.id == user_id).first()
            if u:
                es.send_sait_welcome_email(u, db)
                es.send_admin_new_user(u, db, method)
        except Exception as e:
            print(f"[email] after-signup error: {e}")
        finally:
            db.close()
    threading.Thread(target=work, daemon=True).start()


@router.post("/register", response_model=schemas.Token)
def register(user_data: schemas.UserCreate, request: Request, db: Session = Depends(get_db)):
    _limit(_ip(request))
    if _by_email(db, user_data.email):
        raise HTTPException(status_code=400, detail="This email is already registered. Please log in.")
    user = models.User(name=user_data.name, email=user_data.email.strip().lower(), password_hash=auth.hash_password(user_data.password),
                       marketing_ok=bool(user_data.marketing), signup_source="sayit")
    db.add(user)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=400, detail="This email is already registered. Please log in.")
    db.refresh(user)
    _after_signup(user.id)
    return {"access_token": auth.create_access_token({"sub": str(user.id)}), "token_type": "bearer", "user": user}


@router.post("/login", response_model=schemas.Token)
def login(user_data: schemas.UserLogin, request: Request, db: Session = Depends(get_db)):
    _limit(_ip(request), 30)
    user = _by_email(db, user_data.email)
    if not user or not auth.verify_password(user_data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return {"access_token": auth.create_access_token({"sub": str(user.id)}), "token_type": "bearer", "user": user}


# ───────────────────────────── Sign in with Google ─────────────────────────────
# Needs GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET in the backend .env; redirect URI in Google Cloud: <API_URL>/auth/google/callback.
def _g_ready() -> bool:
    return bool(os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET"))


def _g_redirect() -> str:
    return es.api_url() + "/auth/google/callback"


def _safe_next(n: str) -> str:
    return n if isinstance(n, str) and n.startswith("/") and not n.startswith("//") and "\\" not in n else "/"


def _state_make(nxt: str) -> str:
    body = base64.urlsafe_b64encode(json.dumps({"n": nxt, "t": int(time.time())}).encode()).decode().rstrip("=")
    return f"{body}.{hmac.new(auth.SECRET_KEY.encode(), body.encode(), hashlib.sha256).hexdigest()[:32]}"


def _state_read(state: str):
    try:
        body, sig = state.split(".", 1)
        if not hmac.compare_digest(sig, hmac.new(auth.SECRET_KEY.encode(), body.encode(), hashlib.sha256).hexdigest()[:32]):
            return None
        d = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
        return _safe_next(d["n"]) if time.time() - int(d["t"]) < 900 else None
    except Exception:
        return None


@router.get("/config")
def config():
    """Tells the login page whether to show the Google button."""
    return {"google": _g_ready()}


@router.get("/google/start")
def google_start(next: str = "/"):
    if not _g_ready():
        return RedirectResponse(f"{es.frontend_url()}/login?error=google_off")
    q = urlencode({"client_id": os.getenv("GOOGLE_CLIENT_ID"), "redirect_uri": _g_redirect(), "response_type": "code", "scope": "openid email profile",
                   "state": _state_make(_safe_next(next)), "prompt": "select_account"})
    return RedirectResponse("https://accounts.google.com/o/oauth2/v2/auth?" + q)


@router.get("/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", error: str = "", db: Session = Depends(get_db)):
    back = es.frontend_url()
    nxt = _state_read(state)
    if error or not code or nxt is None or not _g_ready():
        return RedirectResponse(f"{back}/login?error=google")
    try:
        with httpx.Client(timeout=15) as c:
            tk = c.post("https://oauth2.googleapis.com/token", data={"code": code, "client_id": os.getenv("GOOGLE_CLIENT_ID"), "client_secret": os.getenv("GOOGLE_CLIENT_SECRET"),
                                                                       "redirect_uri": _g_redirect(), "grant_type": "authorization_code"})
            tk.raise_for_status()
            ui = c.get("https://openidconnect.googleapis.com/v1/userinfo", headers={"Authorization": "Bearer " + tk.json()["access_token"]})
            ui.raise_for_status()
            info = ui.json()
    except Exception as e:
        print(f"[auth] google sign-in failed: {e}")
        return RedirectResponse(f"{back}/login?error=google")
    email = str(info.get("email") or "").strip().lower()
    if not email or not info.get("email_verified"):
        return RedirectResponse(f"{back}/login?error=google")
    user = _by_email(db, email)
    created = False
    if not user:
        name = " ".join(str(info.get("name") or email.split("@")[0]).split())[:80]
        user = models.User(name=name, email=email, password_hash=auth.hash_password(secrets.token_urlsafe(32)), marketing_ok=False, signup_source="sayit-google")
        db.add(user)
        try:
            db.commit()
            created = True
        except IntegrityError:
            db.rollback()
            user = _by_email(db, email)
        if user:
            db.refresh(user)
    if not user:
        return RedirectResponse(f"{back}/login?error=google")
    if created:
        _after_signup(user.id, "Google")
    token = auth.create_access_token({"sub": str(user.id)})
    return RedirectResponse(f"{back}/login#token={token}&next={quote(nxt, safe='')}")


@router.get("/me", response_model=schemas.UserOut)
def me(current_user: models.User = Depends(auth.get_current_user)):
    return current_user


_PAGE = """<!doctype html><html><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>SAYIT AI</title></head>
<body style="margin:0;background:#faf6ee;font-family:Georgia,'Times New Roman',serif;color:#123524;text-align:center;padding:60px 20px;">
<p style="font-size:30px;font-weight:700;color:#08391f;margin:0;">SAYIT AI</p><p style="font-style:italic;color:#c39a46;margin:4px 0 30px;">Every voice matters.</p>
<p style="font-size:22px;margin:0 0 10px;">%s</p><p style="color:#5d6b62;margin:0 0 26px;">%s</p>
<a href="%s" style="display:inline-block;background:#08391f;color:#fff;padding:14px 30px;border-radius:999px;text-decoration:none;">Back to SAYIT AI</a></body></html>"""


@router.get("/unsubscribe", response_class=HTMLResponse)
def unsubscribe(u: int = 0, t: str = "", db: Session = Depends(get_db)):
    """One click from the email footer: stops tips and offers. Account and payment emails (welcome, receipts) are not affected."""
    if not u or not hmac.compare_digest(t or "", es.unsub_token(u)):
        return HTMLResponse(_PAGE % ("This link is not valid.", "Please use the link from your latest email.", es.frontend_url()), status_code=400)
    user = db.query(models.User).filter(models.User.id == u).first()
    if user:
        user.marketing_ok = False
        db.commit()
    return HTMLResponse(_PAGE % ("You are unsubscribed.", "You will no longer receive tips and offers. You will still receive important emails about your account and payments.", es.frontend_url()))