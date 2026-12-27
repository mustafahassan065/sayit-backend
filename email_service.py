
import hashlib
import hmac
import html as _h
import os
import re
import smtplib
import ssl
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid

from sqlalchemy import func
from sqlalchemy.orm import Session

import models

BRAND = "SAYIT AI"
SAIT_PATH = "/"
SAIT_LAST_ERROR = ""

_BG, _INK, _MUTED, _FAINT, _LINE, _GOLD = "#faf6ee", "#123524", "#5d6b62", "#8a9690", "#e3d6b0", "#c39a46"
_SERIF = "Georgia,'Times New Roman',serif"
_SANS = "Helvetica,Arial,sans-serif"


def _env(name, default=""):
    return os.getenv(name, default) or default


def frontend_url():
    return _env("FRONTEND_URL", "https://sayitai.tech").rstrip("/")


def api_url():
    return _env("API_URL", "https://api.sayitai.tech").rstrip("/")


def support_email():
    return _env("SUPPORT_EMAIL", "support@sayitai.tech")


def smtp_configured():
    return bool(_env("SMTP_HOST") and _env("SMTP_USER") and _env("SMTP_PASS"))


SAIT_FROM = f"{_env('FROM_NAME', BRAND)} <{_env('FROM_EMAIL') or _env('SMTP_USER') or 'info@sayitai.tech'}>"


def _first_name(full: str) -> str:
    parts = (full or "").strip().split()
    if not parts:
        return "there"
    return parts[0] if len(parts[0]) > 1 else " ".join(parts)


def unsub_token(user_id: int) -> str:
    return hmac.new(_env("SECRET_KEY", "x").encode(), f"unsub:{user_id}".encode(), hashlib.sha256).hexdigest()[:32]


def unsub_link(user_id: int) -> str:
    return f"{api_url()}/auth/unsubscribe?u={user_id}&t={unsub_token(user_id)}"


def _plain(html: str) -> str:
    t = re.sub(r"(?is)<(style|script).*?</\1>", "", html)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</h1>", "\n", t)
    t = re.sub(r"(?i)<a [^>]*href=\"([^\"]+)\"[^>]*>(.*?)</a>", r"\2 (\1)", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = _h.unescape(t)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", t).strip()


def _smtp_send(to: str, subject: str, html: str, unsubscribe: str = "") -> str:
    """Sends one message. Returns its Message-ID. Raises on any SMTP problem."""
    host, user, pw = _env("SMTP_HOST", "smtp.hostinger.com"), _env("SMTP_USER"), _env("SMTP_PASS")
    port = int(_env("SMTP_PORT", "465"))
    if not (user and pw):
        raise RuntimeError("SMTP_USER / SMTP_PASS are not set in the backend .env file")
    sender = _env("FROM_EMAIL") or user
    msg = EmailMessage()
    msg["From"] = formataddr((_env("FROM_NAME", BRAND), sender))
    msg["To"] = to
    msg["Subject"] = subject
    msg["Reply-To"] = support_email()
    msg["Message-ID"] = make_msgid(domain=sender.split("@")[-1])
    if unsubscribe:
        msg["List-Unsubscribe"] = f"<{unsubscribe}>"
    msg.set_content(_plain(html))
    msg.add_alternative(html, subtype="html")
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=25, context=ctx) as s:
            s.login(user, pw)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=25) as s:
            s.ehlo()
            s.starttls(context=ctx)
            s.ehlo()
            s.login(user, pw)
            s.send_message(msg)
    return msg["Message-ID"]


def sait_already_sent(db: Session, user_id: int, email_type: str) -> bool:
    try:
        return db.query(models.EmailLog).filter(models.EmailLog.user_id == user_id, models.EmailLog.email_type == email_type,
                                                models.EmailLog.status == "sent").first() is not None
    except Exception:
        return False


def _promo_recent(db: Session, user_id: int) -> bool:
    """True when this person already got a promotional email in the last 24 hours (frequency control)."""
    try:
        since = datetime.now(timezone.utc) - timedelta(hours=24)
        return db.query(func.count(models.EmailLog.id)).filter(models.EmailLog.user_id == user_id, models.EmailLog.status == "sent",
                                                               models.EmailLog.email_type.in_(["sait_free_used"]), models.EmailLog.sent_at >= since).scalar() > 0
    except Exception:
        return False


def _send(user: models.User, db: Session, email_type: str, subject: str, html: str, unsubscribe: bool = False) -> bool:
    global SAIT_LAST_ERROR
    SAIT_LAST_ERROR = ""
    try:
        mid = _smtp_send(user.email, subject, html, unsub_link(user.id) if unsubscribe else "")
        db.add(models.EmailLog(user_id=user.id, email_type=email_type[:60], email_subject=subject[:200], status="sent", message_id=str(mid)[:200]))
        db.commit()
        print(f"[email] {email_type} -> user {user.id}: sent")
        return True
    except Exception as e:
        SAIT_LAST_ERROR = f"{type(e).__name__}: {e}"
        try:
            db.rollback()
            db.add(models.EmailLog(user_id=user.id, email_type=email_type[:60], email_subject=subject[:200], status="failed"))
            db.commit()
        except Exception:
            pass
        print(f"[email] {email_type} -> user {user.id}: FAILED {SAIT_LAST_ERROR}")
        return False


# ───────────────────────────── layout ─────────────────────────────
def _link(path: str) -> str:
    return frontend_url() + (path if path.startswith("/") else "/" + path)


def _shell(inner: str, user: models.User = None, promo: bool = False) -> str:
    unsub = (f'&nbsp;&middot;&nbsp;<a href="{unsub_link(user.id)}" style="color:{_FAINT};text-decoration:none;">Unsubscribe from tips and offers</a>'
             if (user is not None and promo) else "")
    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background:{_BG};font-family:{_SERIF};">
  <div style="max-width:560px;margin:0 auto;padding:0 24px 40px;">
    <div style="padding:36px 0 0;">
      <p style="font-family:{_SERIF};font-size:30px;font-weight:700;color:#08391f;margin:0;line-height:1.1;">{BRAND}</p>
      <p style="font-family:{_SERIF};font-size:15px;font-style:italic;color:{_GOLD};margin:4px 0 0;">Every voice matters.</p>
    </div>
{inner}
    <div style="border-top:1px solid {_LINE};margin-top:12px;padding:22px 0 0;text-align:center;">
      <p style="font-size:12px;color:{_FAINT};margin:0;font-family:{_SANS};line-height:1.7;">
        {BRAND} &middot; One sentence. One button.<br>
        Questions? <a href="mailto:{support_email()}" style="color:{_FAINT};">{support_email()}</a>{unsub}
      </p>
    </div>
  </div>
</body></html>"""


def _button(href: str, label: str) -> str:
    return (f'<a href="{href}" style="display:block;background:#08391f;color:#FFFFFF;padding:17px 32px;border-radius:999px;font-size:17px;'
            f'font-weight:600;text-decoration:none;text-align:center;font-family:{_SERIF};margin:0 0 16px;">{label}</a>')


def _hello(user: models.User) -> str:
    return (f'<div style="padding:28px 0 8px;"><p style="font-size:24px;color:{_INK};line-height:1.4;margin:0 0 12px;">'
            f'Hi {_h.escape(_first_name(user.name))},</p></div>')


# ───────────────────────────── customer emails ─────────────────────────────
def send_sait_welcome_email(user: models.User, db: Session, sentence: str = "") -> bool:
    """Welcome, sent right after registration (free account)."""
    if sait_already_sent(db, user.id, "sait_welcome"):
        return True
    echo = ""
    if sentence:
        echo = (f'<p style="font-size:11px;letter-spacing:0.18em;text-transform:uppercase;color:{_FAINT};font-weight:600;margin:0 0 8px;font-family:{_SANS};">Your first sentence</p>'
                f'<p style="font-family:{_SERIF};font-size:22px;font-style:italic;color:{_INK};line-height:1.5;margin:0 0 28px;">&ldquo;{_h.escape(sentence[:250])}&rdquo;</p>')
    inner = f"""{_hello(user)}
    <h1 style="font-family:{_SERIF};font-size:34px;font-weight:700;color:{_INK};margin:0 0 10px;line-height:1.15;">Welcome. Hear how it should sound.</h1>
    <p style="font-size:16px;color:{_MUTED};margin:0 0 24px;">{BRAND} shows you how to say a sentence before you say it: the pauses, the stress and the melody that make your words land.</p>
    <div style="height:1px;background:{_LINE};margin:0 0 28px;"></div>
    {echo}
    <p style="font-family:{_SERIF};font-size:20px;font-weight:700;color:{_INK};margin:0 0 6px;">How it works</p>
    <p style="font-size:15px;color:{_MUTED};line-height:1.9;margin:0 0 28px;">
      1. Type or paste any sentence<br>
      2. Press Say It<br>
      3. Hear it with the right intention, then say it the same way
    </p>
    <p style="font-size:15px;color:{_MUTED};line-height:1.7;margin:0 0 28px;">Your account includes 2 free sentences. Replaying a sentence is always free, and you can switch the voice at any time.</p>
    {_button(_link(SAIT_PATH), "Open SAYIT AI &rarr;")}"""
    return _send(user, db, "sait_welcome", f"Welcome to {BRAND}", _shell(inner, user))


def send_sait_subscription_email(user: models.User, db: Session, key: str, plan_label: str, price: str, renews_text: str = "") -> bool:
    """Thank-you + confirmation + payment summary after a subscription (the paid version of the welcome). `key` makes it once per payment."""
    etype = f"sait_sub_{key}"[:40]
    if sait_already_sent(db, user.id, etype):
        return True
    today = datetime.utcnow().strftime("%B %d, %Y").replace(" 0", " ")
    rows = [("Plan", plan_label), ("Amount", price), ("Date", today)]
    if renews_text:
        rows.append(("Renews", renews_text))
    rows.append(("Included", "1,000 characters per day · unlimited replays"))
    table = "".join(
        f'<tr><td style="padding:10px 0;border-bottom:1px solid {_LINE};font-size:14px;color:{_MUTED};font-family:{_SANS};">{_h.escape(k)}</td>'
        f'<td align="right" style="padding:10px 0;border-bottom:1px solid {_LINE};font-size:14px;font-weight:600;color:{_INK};font-family:{_SANS};">{_h.escape(v)}</td></tr>'
        for k, v in rows)
    inner = f"""{_hello(user)}
    <h1 style="font-family:{_SERIF};font-size:34px;font-weight:700;color:{_INK};margin:0 0 10px;line-height:1.15;">Thank you.</h1>
    <p style="font-size:16px;color:{_MUTED};margin:0 0 24px;">Your subscription is confirmed. You can use {BRAND} right now.</p>
    <div style="height:1px;background:{_LINE};margin:0 0 24px;"></div>
    <p style="font-size:11px;letter-spacing:0.18em;text-transform:uppercase;color:{_FAINT};font-weight:600;margin:0 0 6px;font-family:{_SANS};">Payment summary</p>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 24px;">{table}</table>
    <p style="font-size:14px;color:{_MUTED};line-height:1.7;margin:0 0 28px;">A payment receipt is also sent by our payment provider, Stripe. You can change or cancel your plan any time in <b>My Account</b> on the {BRAND} page.</p>
    {_button(_link(SAIT_PATH), "Open SAYIT AI &rarr;")}"""
    return _send(user, db, etype, "Thank you. Your SAYIT AI subscription is active", _shell(inner, user))


def send_sait_topup_email(user: models.User, db: Session, key: str, chars: int, price: str) -> bool:
    etype = f"sait_topup_{key}"[:40]
    if sait_already_sent(db, user.id, etype):
        return True
    inner = f"""{_hello(user)}
    <h1 style="font-family:{_SERIF};font-size:32px;font-weight:700;color:{_INK};margin:0 0 10px;line-height:1.15;">Your extra characters are ready.</h1>
    <p style="font-size:16px;color:{_MUTED};margin:0 0 24px;">We added <b>{chars:,}</b> characters{(' (' + _h.escape(price) + ')') if price else ''} to your account. They are used after your daily allowance and do not expire at midnight.</p>
    {_button(_link(SAIT_PATH), "Back to SAYIT AI &rarr;")}"""
    return _send(user, db, etype, f"{chars:,} extra characters added to your {BRAND} account", _shell(inner, user))


def send_sait_free_used_email(user: models.User, db: Session) -> bool:
    """After both free sentences: the plans. Promotional, so it is sent only to people who agreed to tips and offers, never twice in 24 hours."""
    if sait_already_sent(db, user.id, "sait_free_used"):
        return True
    if not getattr(user, "marketing_ok", False) or _promo_recent(db, user.id):
        return False
    inner = f"""{_hello(user)}
    <h1 style="font-family:{_SERIF};font-size:32px;font-weight:700;color:{_INK};margin:0 0 10px;line-height:1.15;">Keep going. Your voice is getting stronger.</h1>
    <p style="font-size:16px;color:{_MUTED};margin:0 0 24px;">You have used your 2 free sentences. Replays of those sentences stay free. To hear new sentences, choose a plan:</p>
    <div style="background:#FFFFFF;border:1px solid {_LINE};border-radius:12px;padding:18px 22px;margin:0 0 24px;">
      <p style="font-size:15px;color:{_INK};line-height:1.9;margin:0;">
        <b>Weekly</b> &nbsp;{_h.escape(_env('VM_PRICE_WEEKLY', '$4.99'))} / week<br>
        <b>Monthly</b> &nbsp;{_h.escape(_env('VM_PRICE_MONTHLY', '$9.99'))} / month &nbsp;<span style="color:{_GOLD};font-size:12px;font-family:{_SANS};">BEST VALUE</span><br>
        <span style="color:{_MUTED};font-size:14px;">1,000 characters per day &middot; unlimited replays &middot; cancel anytime</span>
      </p>
    </div>
    {_button(_link(SAIT_PATH + "#pricing"), "Choose a plan &rarr;")}"""
    return _send(user, db, "sait_free_used", "You've heard your two free sentences", _shell(inner, user, promo=True), unsubscribe=True)


# ───────────────────────────── admin notice ─────────────────────────────
def send_admin_new_user(user: models.User, db: Session, method: str = "email") -> bool:
    """To the site owner: a new person registered."""
    global SAIT_LAST_ERROR
    to = _env("ADMIN_EMAIL")
    if not to or _env("ADMIN_NOTIFY", "1") == "0":
        return False
    try:
        total = db.query(func.count(models.User.id)).scalar() or 0
        when = datetime.now(timezone(timedelta(hours=5))).strftime("%d %b %Y, %I:%M %p") + " (PKT)"
        rows = [("Name", user.name or "(not given)"), ("Email", user.email), ("Signed up with", method), ("Tips and offers", "yes" if user.marketing_ok else "no"),
                ("When", when), ("Total users now", str(total))]
        table = "".join(f'<tr><td style="padding:8px 0;border-bottom:1px solid {_LINE};font-size:14px;color:{_MUTED};font-family:{_SANS};">{_h.escape(k)}</td>'
                        f'<td style="padding:8px 0;border-bottom:1px solid {_LINE};font-size:14px;font-weight:600;color:{_INK};font-family:{_SANS};">{_h.escape(v)}</td></tr>' for k, v in rows)
        inner = (f'<div style="padding:28px 0 8px;"><h1 style="font-family:{_SERIF};font-size:26px;color:{_INK};margin:0 0 6px;">A new user has joined {BRAND}</h1>'
                 f'<p style="font-size:15px;color:{_MUTED};margin:0 0 18px;">{_h.escape(user.name or user.email)} just created an account.</p></div>'
                 f'<table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 24px;">{table}</table>')
        _smtp_send(to, f"New {BRAND} user: {user.name or user.email}", _shell(inner))
        db.add(models.EmailLog(user_id=user.id, email_type="admin_new_user", email_subject="admin: new user", status="sent"))
        db.commit()
        print(f"[email] admin_new_user -> {to}: sent")
        return True
    except Exception as e:
        SAIT_LAST_ERROR = f"{type(e).__name__}: {e}"
        try:
            db.rollback()
        except Exception:
            pass
        print(f"[email] admin_new_user FAILED {SAIT_LAST_ERROR}")
        return False