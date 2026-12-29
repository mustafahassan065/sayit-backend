"""SAYIT Support chat.   Mounted in main.py:  app.include_router(support_chat.router)

How it works
  - No sign-up: the browser keeps a random visitor id (localStorage) and the history is stored under it.
  - The AI answers first (clearly labelled as AI in the window).
  - "Talk to a person": we ask for an email once, then the conversation is emailed to ADMIN_EMAIL (falls back to SUPPORT_EMAIL).
    Reply-To is the customer's address, so you answer from your mail app and the customer receives it by email.
  - Env: OPENAI_API_KEY (already used), ADMIN_EMAIL, SMTP_*, optional SUPPORT_MODEL, SUPPORT_REPLY_TIME.
"""
import html as _h
import json
import os
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Session

import email_service as es
from database import Base, engine, get_db

router = APIRouter(prefix="/support", tags=["support"])

MAX_CHARS = 1000
REPLY_TIME = os.getenv("SUPPORT_REPLY_TIME", "24 hours")
RECEIVED = "We've received your message.\n\nYou can continue using SAYIT or close this window. We'll email you as soon as we reply."
GREETING_OPTIONS = ["Getting started with SAYIT", "Subscription & payments", "Something isn't working", "Talk to a person"]


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class SupportThread(Base):
    __tablename__ = "support_threads"
    id = Column(Integer, primary_key=True)
    vid = Column(String(64), unique=True, index=True)
    email = Column(String(255))
    human = Column(Boolean, default=False)            # a person was requested
    ack_sent = Column(Boolean, default=False)         # the "we've received your message" notice was shown
    notified_upto = Column(Integer, default=0)        # last message id already emailed to the team
    created_at = Column(DateTime, default=_now)


class SupportMsg(Base):
    __tablename__ = "support_msgs"
    id = Column(Integer, primary_key=True)
    thread_id = Column(Integer, ForeignKey("support_threads.id"), index=True)
    role = Column(String(8))                          # user | ai | system
    text = Column(Text)
    created_at = Column(DateTime, default=_now)


Base.metadata.create_all(bind=engine, tables=[SupportThread.__table__, SupportMsg.__table__])

# ───────────────────────────── helpers ─────────────────────────────
_rate, _lock = {}, threading.Lock()


def _rate_ok(key, count, seconds):
    now = time.time()
    with _lock:
        hits = [t for t in _rate.get(key, []) if now - t < seconds]
        if len(hits) >= count:
            _rate[key] = hits
            return False
        hits.append(now)
        _rate[key] = hits
        return True


def _ip(request: Request):
    fwd = request.headers.get("x-forwarded-for")
    return (fwd.split(",")[0].strip() if fwd else (request.client.host if request.client else "")) or "?"


_EMAIL = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,}$")
_VID = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


def _thread(db: Session, vid: str) -> SupportThread:
    t = db.query(SupportThread).filter(SupportThread.vid == vid).first()
    if not t:
        t = SupportThread(vid=vid)
        db.add(t)
        db.commit()
        db.refresh(t)
    return t


def _add(db: Session, t: SupportThread, role: str, text: str) -> SupportMsg:
    m = SupportMsg(thread_id=t.id, role=role, text=text)
    db.add(m)
    db.commit()
    db.refresh(m)
    return m


def _out(m: SupportMsg):
    return {"id": m.id, "role": m.role, "text": m.text, "at": m.created_at.isoformat() + "Z"}


# ───────────────────────────── AI ─────────────────────────────
_FACTS = """You are the AI support assistant for SAYIT AI (sayitai.tech), a website where people type a sentence (or a whole speech) and hear how to say it before they say it. It chooses a tone, emphasis and pauses and speaks it with an AI voice. The product is made by Sevil Velsha (Voice Control Academy).
Facts you may use (never invent anything else):
- Guests can hear 2 sentences free, no credit card. A free account is not needed to try it. Longer texts: the first 250 characters can be previewed free.
- Paid plans: weekly $4.99, monthly $9.99. A plan includes a daily voice allowance (about 1 minute of new audio per day, 1,000 characters) and unlimited replays of audio already generated. Replays never use the allowance.
- Extra minutes can be bought any time: 5 minutes $1.99, 15 minutes $4.99, 30 minutes $7.99. They carry over and are used after the daily allowance.
- Subscribers can cancel anytime in My Account (they keep access until the period ends). Payments are handled by Stripe; payments are non-refundable except for billing errors or where the law requires.
- Sign in with email or Google. Use the Male/Female voice choice above the Say It button. Press Say It, then Pause / Resume / Play Again.
- If audio does not play: check the volume, try again, try another browser (Chrome or Safari), and make sure the text is not changed while it is preparing.
- Learn more: Voice Control Academy https://voicecontrol.tech/academy
Rules: be warm, brief (1-4 short sentences), plain language, no markdown, no emojis. Answer the actual question; do not ask unnecessary questions or give menus. You are an AI and may say so if asked. Never promise refunds, discounts or dates. If you are not sure, or the person is upset, has a billing problem, a failed payment, wants a refund, or asks for a human, say you'll pass it to the team and set needs_human true.
Reply ONLY as JSON: {"reply": "...", "needs_human": true|false}"""


def _ai(history):
    key = os.getenv("OPENAI_API_KEY")
    if not key:
        return None
    msgs = [{"role": "system", "content": _FACTS}]
    for m in history[-10:]:
        if m.role in ("user", "ai"):
            msgs.append({"role": "user" if m.role == "user" else "assistant", "content": m.text[:1200]})
    try:
        r = httpx.post("https://api.openai.com/v1/chat/completions", headers={"Authorization": f"Bearer {key}"}, timeout=25,
                       json={"model": os.getenv("SUPPORT_MODEL", "gpt-4o-mini"), "temperature": 0.3, "max_tokens": 260,
                             "response_format": {"type": "json_object"}, "messages": msgs})
        if r.status_code >= 300:
            print(f"[support] openai http {r.status_code}")
            return None
        d = json.loads(r.json()["choices"][0]["message"]["content"])
        reply = str(d.get("reply") or "").strip()
        return (reply, bool(d.get("needs_human"))) if reply else None
    except Exception as e:
        print(f"[support] ai failed {type(e).__name__}: {e}")
        return None


# ───────────────────────────── email to the team ─────────────────────────────
def _notify(thread_id: int):
    """Runs in a background thread: emails the new part of the conversation to the team."""
    from database import SessionLocal
    db = SessionLocal()
    try:
        t = db.get(SupportThread, thread_id)
        if not t or not t.email:
            return
        to = es._env("ADMIN_EMAIL") or es.support_email()
        rows = db.query(SupportMsg).filter(SupportMsg.thread_id == t.id).order_by(SupportMsg.id).all()
        fresh = [m for m in rows if m.id > (t.notified_upto or 0) and m.role == "user"]
        if not fresh:
            return
        lines = ""
        for m in rows[-14:]:
            who = {"user": "Customer", "ai": "AI assistant", "system": "System"}[m.role]
            col = "#123524" if m.role == "user" else "#5d6b62"
            lines += f'<p style="margin:0 0 10px;font-size:15px;line-height:1.5;color:{col};"><b>{who}:</b> {_h.escape(m.text).replace(chr(10), "<br>")}</p>'
        when = datetime.now(timezone(timedelta(hours=5))).strftime("%d %b %Y, %I:%M %p") + " (PKT)"
        inner = (f'<div style="padding:26px 0 6px;"><h1 style="font-family:Georgia,serif;font-size:24px;color:#123524;margin:0 0 6px;">Support request</h1>'
                 f'<p style="font-size:15px;color:#5d6b62;margin:0 0 4px;">From <b>{_h.escape(t.email)}</b> &middot; {when}</p>'
                 f'<p style="font-size:14px;color:#5d6b62;margin:0 0 18px;">Just reply to this email. Your answer goes straight to the customer.</p></div>{lines}')
        es._smtp_send(to, f"SAYIT support: {t.email}", es._shell(inner, logo=False), reply_to=t.email)
        t.notified_upto = rows[-1].id
        db.commit()
        print(f"[support] emailed team about {t.email}")
    except Exception as e:
        print(f"[support] notify FAILED {type(e).__name__}: {e}")
    finally:
        db.close()


# ───────────────────────────── endpoints ─────────────────────────────
class MsgIn(BaseModel):
    vid: str
    text: str = ""
    email: str = ""
    human: bool = False


def _state(t: SupportThread):
    return {"human": bool(t.human), "email": t.email or "", "replyTime": REPLY_TIME, "options": GREETING_OPTIONS}


@router.get("/history")
def history(vid: str = "", db: Session = Depends(get_db)):
    if not _VID.match(vid or ""):
        return {"messages": [], **{"human": False, "email": "", "replyTime": REPLY_TIME, "options": GREETING_OPTIONS}}
    t = db.query(SupportThread).filter(SupportThread.vid == vid).first()
    if not t:
        return {"messages": [], "human": False, "email": "", "replyTime": REPLY_TIME, "options": GREETING_OPTIONS}
    rows = db.query(SupportMsg).filter(SupportMsg.thread_id == t.id).order_by(SupportMsg.id.desc()).limit(60).all()
    return {"messages": [_out(m) for m in reversed(rows)], **_state(t)}


@router.post("/message")
def message(b: MsgIn, request: Request, db: Session = Depends(get_db)):
    if not _VID.match(b.vid or ""):
        raise HTTPException(400, "bad_request")
    text = (b.text or "").strip()
    email = (b.email or "").strip()[:255]
    if email and not _EMAIL.match(email):
        raise HTTPException(400, "bad_email")
    if not text and not b.human:
        raise HTTPException(400, "empty")
    if len(text) > MAX_CHARS:
        raise HTTPException(400, "too_long")
    if not (_rate_ok("sc:" + b.vid, 25, 600) and _rate_ok("sci:" + _ip(request), 80, 600)):
        raise HTTPException(429, "slow_down", headers={"Retry-After": "60"})

    t = _thread(db, b.vid)
    new = []
    if email and email != t.email:
        t.email = email
    if b.human:
        t.human = True
    if t.human and not t.email and _EMAIL.match(text):      # the customer just typed their email address
        t.email = text
    db.commit()
    if text:
        new.append(_add(db, t, "user", text))

    ask_email = False
    if t.human:
        if not t.email:
            ask_email = True
            new.append(_add(db, t, "ai", "Happy to connect you with our team. What email should we reply to?"))
        else:
            if not t.ack_sent:
                t.ack_sent = True
                db.commit()
                new.append(_add(db, t, "system", RECEIVED + f"\n\nWe usually reply within {REPLY_TIME}."))
            threading.Thread(target=_notify, args=(t.id,), daemon=True).start()
    else:
        hist = db.query(SupportMsg).filter(SupportMsg.thread_id == t.id).order_by(SupportMsg.id).all()
        res = _ai(hist)
        if res is None:
            new.append(_add(db, t, "ai", "I'm having trouble answering right now. Tap \u201cTalk to a person\u201d and our team will email you."))
            offer = True
        else:
            new.append(_add(db, t, "ai", res[0]))
            offer = res[1]
        return {"messages": [_out(m) for m in new], "offerHuman": offer, "askEmail": False, **_state(t)}
    return {"messages": [_out(m) for m in new], "offerHuman": False, "askEmail": ask_email, **_state(t)}