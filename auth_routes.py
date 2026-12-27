"""Sign up, log in, unsubscribe."""
import hmac
import threading
import time

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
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


def _after_signup(user_id: int):
    """Welcome email to the customer + "new user" notice to the admin, in the background so signing up is never slowed down."""
    def work():
        db = SessionLocal()
        try:
            u = db.query(models.User).filter(models.User.id == user_id).first()
            if u:
                es.send_sait_welcome_email(u, db)
                es.send_admin_new_user(u, db, "email")
        except Exception as e:
            print(f"[email] after-signup error: {e}")
        finally:
            db.close()
    threading.Thread(target=work, daemon=True).start()


@router.post("/register", response_model=schemas.Token)
def register(user_data: schemas.UserCreate, request: Request, db: Session = Depends(get_db)):
    _limit(_ip(request))
    if db.query(models.User).filter(models.User.email == user_data.email).first():
        raise HTTPException(status_code=400, detail="This email is already registered. Please log in.")
    user = models.User(name=user_data.name, email=user_data.email, password_hash=auth.hash_password(user_data.password),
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
    user = db.query(models.User).filter(models.User.email == user_data.email).first()
    if not user or not auth.verify_password(user_data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return {"access_token": auth.create_access_token({"sub": str(user.id)}), "token_type": "bearer", "user": user}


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