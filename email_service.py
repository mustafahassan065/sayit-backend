"""SAYIT AI emails, sent through SMTP (Hostinger). Nothing is hard-coded: everything comes from the backend .env file.

  SMTP_HOST       smtp.hostinger.com
  SMTP_PORT       465 (SSL)   or 587 (STARTTLS)
  SMTP_USER       the mailbox login, e.g. info@sayitai.tech
  SMTP_PASS       that mailbox's password
  FROM_EMAIL      the sender address (default: SMTP_USER)
  FROM_NAME       the sender name (default: SAYIT AI)
  SUPPORT_EMAIL   shown in the footer and used as Reply-To (default support@sayitai.tech)
  ADMIN_EMAIL     receives "new user" notices (set ADMIN_NOTIFY=0 to switch them off)
  SAYIT_URL       https://sayitai.tech (all email buttons and the logo)   API_URL   https://api.sayitai.tech

Emails: welcome (after registration) | subscription thank-you + payment summary | extra minutes | plans after the 2 free sentences (only for people who
agreed to tips and offers) | "new user" notice to the admin. Every customer email starts with the SAYIT AI logo (the seals image is served by the website:
SAYIT_URL/say-it-ai-seals.png). Every email is recorded in email_log; one event never sends twice.
"""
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

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

import models

BRAND = "SAYIT AI"
SAIT_PATH = "/"
SAIT_LAST_ERROR = ""

_BG, _INK, _MUTED, _FAINT, _LINE, _GOLD = "#ffffff", "#123524", "#5d6b62", "#8a9690", "#e3d6b0", "#c39a46"
_SERIF = "Georgia,'Times New Roman',serif"
_SANS = "Helvetica,Arial,sans-serif"


def _env(name, default=""):
    return os.getenv(name, default) or default


def frontend_url():
    return _env("FRONTEND_URL", "https://sayitai.tech").rstrip("/")


def sayit_url():
    """The SAYIT website. Every button in the customer emails points here (never to the old voicecontrol.tech/how-to-say-it page)."""
    return _env("SAYIT_URL", "https://sayitai.tech").rstrip("/")


def api_url():
    return _env("API_URL", "https://api.sayitai.tech").rstrip("/")


def support_email():
    return _env("SUPPORT_EMAIL", "support@sayitai.tech")


def smtp_configured():
    return bool(_env("SMTP_HOST") and _env("SMTP_USER") and _env("SMTP_PASS"))


SAIT_FROM = f"{_env('FROM_NAME', BRAND)} <{_env('FROM_EMAIL') or _env('SMTP_USER') or 'info@sayitai.tech'}>"


def _founder_url() -> str:
    return _env("WHATSAPP_URL", "https://wa.me/17786366633")


URL_VOICE_AI = "https://voicecontrol.tech/"
URL_ACADEMY = "https://voicecontrol.tech/academy"
URL_BOOK = "https://www.sevilvelsha.com/voice-control-book"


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


def _smtp_send(to: str, subject: str, html: str, unsubscribe: str = "", reply_to: str = "") -> str:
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
    msg["Reply-To"] = reply_to or support_email()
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
                                                               or_(models.EmailLog.email_type == "sait_free_used", models.EmailLog.email_type.like("sait_seq_%"),
                                                                      models.EmailLog.email_type.like("sait_idle_%"), models.EmailLog.email_type.like("sait_expired_%")), models.EmailLog.sent_at >= since).scalar() > 0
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
    return sayit_url() + (path if path.startswith("/") else "/" + path)


def _logo() -> str:
    """The website logo, centred: the golden seals, a thin gold line, SAYIT AI and the tagline. The words are real text, so the logo reads even if images are blocked."""
    return (f'<div style="padding:34px 0 0;text-align:center;">'
            f'<table role="presentation" align="center" cellpadding="0" cellspacing="0" style="margin:0 auto;"><tr>'
            f'<td style="padding:0 14px 0 0;vertical-align:middle;"><img src="{sayit_url()}/say-it-ai-seals.png" width="84" height="53" alt="" style="display:block;border:0;width:84px;height:53px;"></td>'
            f'<td style="border-left:1px solid {_GOLD};padding:2px 0 2px 14px;text-align:left;vertical-align:middle;">'
            f'<p style="font-family:{_SERIF};font-size:30px;font-weight:700;color:#08391f;margin:0;line-height:1.05;">{BRAND}</p>'
            f'<p style="font-family:{_SERIF};font-size:15px;font-style:italic;color:{_GOLD};margin:4px 0 0;">Every voice matters.</p>'
            f'</td></tr></table></div>')


def _shell(inner: str, user: models.User = None, promo: bool = False, logo: bool = True, footer: bool = True) -> str:
    unsub = (f'&nbsp;&middot;&nbsp;<a href="{unsub_link(user.id)}" style="color:{_FAINT};text-decoration:none;">Unsubscribe from tips and offers</a>'
             if (user is not None and promo) else "")
    foot = f"""    <div style="border-top:1px solid {_LINE};margin-top:12px;padding:22px 0 0;text-align:center;">
      <p style="font-size:12px;color:{_FAINT};margin:0;font-family:{_SANS};line-height:1.7;">
        {BRAND} &middot; One sentence. One button.<br>
        Questions? <a href="mailto:{support_email()}" style="color:{_FAINT};">{support_email()}</a>{unsub}
      </p>
    </div>""" if footer else ""
    return f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"></head>
<body style="margin:0;padding:0;background:{_BG};font-family:{_SERIF};">
  <div style="max-width:560px;margin:0 auto;padding:0 24px 40px;">
{_logo() if logo else ""}
{inner}
{foot}
  </div>
</body></html>"""


def _button(href: str, label: str) -> str:
    return (f'<a href="{href}" style="display:block;background:#08391f;color:#FFFFFF;padding:17px 32px;border-radius:999px;font-size:17px;'
            f'font-weight:600;text-decoration:none;text-align:center;font-family:{_SERIF};margin:0 0 16px;">{label}</a>')


def _hello(user: models.User) -> str:
    if not _verified_first_name(user):
        return ""
    return (f'<div style="padding:28px 0 8px;"><p style="font-size:24px;color:{_INK};line-height:1.4;margin:0 0 12px;">'
            f'Hi {_h.escape(_verified_first_name(user))},</p></div>')


# ───────────────────────────── customer emails ─────────────────────────────
def send_sait_welcome_email(user: models.User, db: Session, sentence: str = "") -> bool:
    """Welcome, sent right after registration (free account). Short on purpose: one button and three discreet links."""
    if sait_already_sent(db, user.id, "sait_welcome"):
        return True
    small = f"font-family:{_SANS};font-size:13px;line-height:2;color:{_MUTED};text-decoration:none;"
    inner = f"""
    <div style="padding:30px 0 0;">
      {('<p style="font-size:22px;color:' + _INK + ';line-height:1.4;margin:0 0 14px;">Hi ' + _h.escape(_verified_first_name(user)) + ',</p>') if _verified_first_name(user) else ''}
      <p style="font-size:26px;font-weight:700;color:{_INK};line-height:1.25;margin:0 0 14px;">Know what to say. Hear how to say it.</p>
      <p style="font-size:16px;color:{_MUTED};line-height:1.7;margin:0 0 14px;">A job interview. A business meeting. A first date.<br>Speak with confidence when it matters most.</p>
      <p style="font-size:16px;color:{_INK};line-height:1.7;margin:0 0 22px;"><i>One sentence. One button.</i><br>Your first two sentences are free.</p>
      {_button(_link(SAIT_PATH), "Try SAYIT AI &rarr;")}
      <p style="font-family:{_SANS};font-size:11px;letter-spacing:0.18em;text-transform:uppercase;color:{_FAINT};font-weight:600;margin:22px 0 4px;text-align:center;">Discover more</p>
      <p style="margin:0 0 24px;text-align:center;">
        <a href="{URL_VOICE_AI}" style="{small}">Voice Control AI &mdash; Analyze your voice &rarr;</a><br>
        <a href="{URL_ACADEMY}" style="{small}">Voice Control Academy &mdash; Train your voice &rarr;</a><br>
        <a href="{URL_BOOK}" style="{small}">Voice Control Book &mdash; Discover the science &rarr;</a>
      </p>
      <p style="font-size:17px;font-weight:700;color:{_INK};margin:0;">Sevil Velsha</p>
      <p style="font-size:14px;color:{_MUTED};margin:2px 0 10px;">Founder &amp; CEO, SAYIT AI</p>
      <p style="font-family:{_SANS};font-size:13px;margin:0;"><a href="{_founder_url()}" style="color:{_INK};">Talk to the Founder</a> <span style="color:{_FAINT};">&middot;</span> <a href="mailto:{support_email()}" style="color:{_INK};">Support</a></p>
    </div>"""
    return _send(user, db, "sait_welcome", f"Welcome to {BRAND}", _shell(inner, user, footer=False))


def _verified_first_name(user) -> str:
    """First name only when the account really has one (not empty, not an email address). Otherwise "" and the greeting is left out."""
    n = (getattr(user, "name", "") or "").strip()
    if not n or "@" in n or not re.search(r"[^\W\d_]{2}", n):
        return ""
    return n.split()[0]


def send_sait_subscription_email(user: models.User, db: Session, key: str, plan_label: str, price: str, renews_text: str = "",
                                 chars: int = 1000, currency: str = "USD", auto_renew: bool = True) -> bool:
    """Welcome + confirmation after a subscription: one sentence, one button, then the subscription facts (all dynamic). `key` makes it once per payment."""
    etype = f"sait_sub_{key}"[:40]
    if sait_already_sent(db, user.id, etype):
        return True
    amount, _, per = (price or "").partition("/")
    amount, per = amount.strip(), per.strip()
    price_txt = f"{amount}/{per}" if per else amount
    try:
        chars_txt = f"{int(chars):,} characters"
    except (TypeError, ValueError):
        chars_txt = "1,000 characters"
    rows = [("Weekly plan" if str(plan_label).lower().startswith("week") else f"{plan_label} plan", price_txt),
            ("Weekly allowance" if str(plan_label).lower().startswith("week") else "Daily allowance", chars_txt), ("Replays", "Unlimited")]
    if renews_text:
        rows.append(("Next renewal" if auto_renew else "Access until", renews_text))
    cell = f"padding:11px 0;border-bottom:1px solid {_LINE};font-family:{_SANS};font-size:15px;"
    table = "".join(f'<tr><td style="{cell}color:{_MUTED};">{_h.escape(k)}</td><td align="right" style="{cell}font-weight:600;color:{_INK};">{_h.escape(v)}</td></tr>' for k, v in rows)
    fine = (f"Billed in {_h.escape(currency)}. Your plan renews automatically{(' every ' + _h.escape(per)) if per else ''} until you cancel. Cancel any time in Manage Subscription."
            if auto_renew else f"Billed in {_h.escape(currency)}. Your plan is set to end and will not renew.")
    fn = _verified_first_name(user)
    hello = f'<p style="font-size:17px;color:{_MUTED};margin:0 0 6px;">Hi {_h.escape(fn)},</p>' if fn else ""
    small = f"font-family:{_SANS};font-size:14px;color:{_INK};"
    inner = f"""
    <div style="padding:26px 0 0;text-align:center;">
      <p style="font-family:{_SANS};font-size:11px;letter-spacing:0.18em;text-transform:uppercase;color:{_GOLD};font-weight:600;margin:0 0 10px;">One sentence. One button.</p>
      {hello}
      <h1 style="font-family:{_SERIF};font-size:32px;font-weight:700;color:{_INK};margin:0 0 6px;line-height:1.15;">Welcome to SAYIT!</h1>
      <p style="font-size:17px;color:{_MUTED};margin:0 0 14px;">Thank you for joining us.</p>
      <p style="font-size:16px;color:{_INK};line-height:1.65;margin:0 0 22px;text-align:left;">Whether you&rsquo;re preparing for a job interview, an important presentation or a meaningful conversation, SAYIT is here to help you find the right delivery.</p>
      {_button(_link("/"), "Start Using SAYIT")}
    </div>
    <div style="padding:10px 0 0;">
      <p style="font-family:{_SANS};font-size:11px;letter-spacing:0.18em;text-transform:uppercase;color:{_FAINT};font-weight:600;margin:0 0 4px;">Your subscription</p>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="margin:0 0 10px;border-top:2px solid {_GOLD};">{table}</table>
      <p style="font-family:{_SANS};font-size:12px;color:{_FAINT};line-height:1.6;margin:0 0 16px;">{fine}</p>
      <p style="margin:0 0 26px;text-align:center;"><a href="{_link('/?account=1')}" style="display:inline-block;border:1.5px solid {_INK};color:{_INK};padding:11px 26px;border-radius:999px;font-family:{_SERIF};font-size:15px;font-weight:600;text-decoration:none;">Manage Subscription</a></p>
      <p style="font-size:16px;color:{_INK};line-height:1.65;margin:0 0 14px;">I created SAYIT to make the science of effective communication accessible to everyone. I&rsquo;m delighted to have you with us.</p>
      <p style="font-size:18px;font-weight:700;color:{_INK};margin:0;">Sevil Velsha</p>
      <p style="font-size:14px;color:{_MUTED};margin:2px 0 14px;">Founder &amp; CEO, SAYIT</p>
      <p style="margin:0;"><a href="{_founder_url()}" style="{small}">Talk to the Founder</a> <span style="color:{_GOLD};">&middot;</span> <a href="mailto:{support_email()}" style="{small}">Customer Support</a></p>
    </div>"""
    return _send(user, db, etype, "Your SAYIT subscription is active", _shell(inner, user, footer=False))


def send_sait_topup_email(user: models.User, db: Session, key: str, chars: int, price: str) -> bool:
    etype = f"sait_topup_{key}"[:40]
    if sait_already_sent(db, user.id, etype):
        return True
    try:
        mins = max(1, round(chars / max(1, int(_env("VM_CHARS_PER_MIN", "1000")))))
    except ValueError:
        mins = max(1, round(chars / 1000))
    inner = f"""{_hello(user)}
    <h1 style="font-family:{_SERIF};font-size:32px;font-weight:700;color:{_INK};margin:0 0 10px;line-height:1.15;">Your extra practice time is ready.</h1>
    <p style="font-size:16px;color:{_MUTED};margin:0 0 24px;">We added <b>{mins} minutes</b> of voice generation{(' (' + _h.escape(price) + ')') if price else ''} to your account. They are used after your daily allowance, they carry over, and replaying audio is always free.</p>
    {_button(_link(SAIT_PATH), "Back to SAYIT AI &rarr;")}"""
    return _send(user, db, etype, f"{mins} extra minutes added to your {BRAND} account", _shell(inner, user))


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
        <span style="color:{_MUTED};font-size:14px;">Weekly: 5 minutes a week &middot; Monthly: 1 minute a day &middot; unlimited replays &middot; cancel anytime</span>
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
        _smtp_send(to, f"New {BRAND} user: {user.name or user.email}", _shell(inner, logo=False))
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


# ───────────────────────────── marketing sequence (Emails 2-6) ─────────────────────────────
def _sig(short: bool = False) -> str:
    role = "Founder &amp; CEO of SAYIT" if short else "Author of Voice Control<br>Founder &amp; CEO of SAYIT"
    return (f'<p style="font-size:18px;font-weight:700;color:{_INK};margin:22px 0 0;">Sevil Velsha</p>'
            f'<p style="font-size:14px;color:{_MUTED};margin:2px 0 0;line-height:1.6;">{role}</p>')


def _p(t: str) -> str:
    return f'<p style="font-size:16px;color:{_INK};line-height:1.7;margin:0 0 16px;">{t}</p>'


# (step, subject, paragraphs, bullets, button label, button URL key, sells the Academy?)
SEQUENCE = {
    2: ("What if you could speak like this naturally?",
        ["You&rsquo;ve heard how your words can sound with the right intonation, rhythm and emphasis.",
         "But what if you could produce that same effect with your own voice, without relying on technology?",
         "That&rsquo;s why I created Voice Control Academy.",
         "Start with one free lesson and discover how a small change in your delivery can transform the way people perceive you."],
        [], "Take Your First Lesson Free", "academy", True),
    3: ("Why do some voices command instant respect?",
        ["Two people can say exactly the same words. One commands attention. The other sounds uncertain.",
         "What makes the difference?",
         "For eight years, I researched the science of English intonation, studying how pitch, rhythm, pauses and emphasis influence communication.",
         "That research became the foundation of my book, Voice Control, and Voice Control Academy.",
         "Now you can learn how to apply these principles to your own voice."],
        [], "Explore the Free Lesson", "academy", True),
    4: ("Your voice could be your greatest professional advantage",
        ["Imagine walking into a job interview, leading a meeting or delivering a presentation knowing exactly how to use your voice.",
         "Voice Control Academy is designed to help you develop that ability through structured, practical training.",
         "<b>Your US$69 enrollment includes</b>"],
        ["Complete Voice Control Academy training.", "Practical exercises with an AI voice coach.", "Scientific explanations from eight years of research.",
         "My digital book Voice Control, valued at $39, included at no additional cost.", "Direct access to me through WhatsApp."],
        "Join Voice Control Academy — US$69", "academy", True),
    5: ("Can you hear the difference in your own voice?",
        ["Let&rsquo;s try a simple experiment.", "Record yourself saying:", "<i>&ldquo;I have the experience you&rsquo;re looking for.&rdquo;</i>",
         "Now enter the same sentence into SAYIT. Listen carefully. Then record yourself again.", "Compare the two recordings.",
         "Did your voice sound more confident? Did you change your pace, emphasis or intonation?", "This is where real progress begins.",
         "In Voice Control Academy, I guide you through this process step by step, helping you develop greater control over your own voice."],
        [], "Start Your Free Lesson", "academy", True),
    6: ("Why I created SAYIT",
        ["After years of teaching and researching human speech, I wanted to make the science of communication accessible to everyone.",
         "That ambition became SAYIT.", "But there is a deeper purpose behind this company.",
         "An encounter with a mother seal and her baby on the Pacific coast inspired my commitment to using technological innovation to help protect natural habitats.",
         "My mission is simple.", "Helping people find their voice. Giving a voice to those who cannot speak.", "Thank you for being part of this journey."],
        [], "Continue Practicing with SAYIT", "sayit", False),
}
SEQUENCE_DELAYS = {2: timedelta(hours=24), 3: timedelta(days=3), 4: timedelta(days=5), 5: timedelta(days=7), 6: timedelta(days=10)}


def sequence_sells_academy(n: int) -> bool:
    return bool(SEQUENCE[n][5])


def send_sait_sequence_email(user: models.User, db: Session, n: int) -> bool:
    """Marketing Emails 2-6. Promotional: the caller only sends to people who agreed to tips and offers; the footer has the unsubscribe link."""
    etype = f"sait_seq_{n}"
    if n not in SEQUENCE or sait_already_sent(db, user.id, etype):
        return True
    subject, paras, bullets, label, where, _sells = SEQUENCE[n]
    fn = _verified_first_name(user)
    hi = f'<p style="font-size:22px;color:{_INK};line-height:1.4;margin:0 0 16px;">Hi {_h.escape(fn)},</p>' if fn else ""
    lis = ("<ul style=\"margin:0 0 20px;padding-left:22px;\">" + "".join(f'<li style="font-size:16px;color:{_INK};line-height:1.7;margin:0 0 6px;">{_h.escape(b)}</li>' for b in bullets) + "</ul>") if bullets else ""
    href = URL_ACADEMY if where == "academy" else _link("/")
    inner = f"""
    <div style="padding:30px 0 0;">{hi}{''.join(_p(t) for t in paras)}{lis}
      <div style="margin:26px 0 8px;">{_button(href, _h.escape(label) + " &rarr;")}</div>
      {_sig(short=(n == 6))}
    </div>"""
    return _send(user, db, etype, subject, _shell(inner, user, promo=True, footer=True), unsubscribe=True)


# ───────────────────────────── triggered emails ─────────────────────────────
def _plain_block(user, head, paras, label="", href="", promo=False, sign=True):
    fn = _verified_first_name(user)
    hi = f'<p style="font-size:20px;color:{_INK};margin:0 0 12px;">Hi {_h.escape(fn)},</p>' if fn else ""
    btn = f'<div style="margin:22px 0 8px;">{_button(href, _h.escape(label) + " &rarr;")}</div>' if label else ""
    return (f'<div style="padding:28px 0 0;">{hi}<h1 style="font-family:{_SERIF};font-size:28px;font-weight:700;color:{_INK};margin:0 0 14px;line-height:1.2;">{head}</h1>'
            + "".join(_p(t) for t in paras) + btn + (_sig(True) if sign else "") + "</div>")


def send_sait_low_email(user, db, key: str, left_txt: str) -> bool:
    et = f"sait_low_{key}"[:50]
    if sait_already_sent(db, user.id, et):
        return True
    inner = _plain_block(user, "You&rsquo;re running low on voice generation time.",
                         [f"You have about <b>{_h.escape(left_txt)}</b> of voice generation left. Replaying audio you already created is always free.",
                          "Add extra minutes whenever you need them, and keep practising without interruption."], "Get More Minutes", _link("/?packs=1"))
    return _send(user, db, et, "You're running low on voice generation time", _shell(inner, user))


def send_sait_empty_email(user, db, key: str) -> bool:
    et = f"sait_empty_{key}"[:50]
    if sait_already_sent(db, user.id, et):
        return True
    inner = _plain_block(user, "Ready for more practice?",
                         ["You have used all of your voice generation time for now. Your recordings stay in My Recordings, and you can replay them as often as you like at no cost.",
                          "Your allowance renews with your plan, or you can add extra minutes right away."], "Get More Minutes", _link("/?packs=1"))
    return _send(user, db, et, "Ready for more practice?", _shell(inner, user))


def send_sait_renew_email(user, db, key: str, renews_text: str, price: str) -> bool:
    et = f"sait_renew_{key}"[:50]
    if sait_already_sent(db, user.id, et):
        return True
    inner = _plain_block(user, "Your SAYIT subscription renews tomorrow.",
                         [f"Your weekly plan renews on <b>{_h.escape(renews_text)}</b> for {_h.escape(price)}, and your 5 minutes of voice generation start fresh.",
                          "You do not need to do anything. To change or cancel your plan, open Manage Subscription."], "Manage Subscription", _link("/?account=1"))
    return _send(user, db, et, "Your SAYIT subscription renews tomorrow", _shell(inner, user))


def send_sait_failed_email(user, db, key: str) -> bool:
    et = f"sait_failed_{key}"[:50]
    if sait_already_sent(db, user.id, et):
        return True
    inner = _plain_block(user, "Please update your payment details.",
                         ["We could not process your latest SAYIT payment, so your subscription may pause.",
                          "Updating your payment details takes less than a minute and keeps your practice going."], "Update Payment Details", _link("/?account=1"))
    return _send(user, db, et, "Please update your payment details", _shell(inner, user))


def send_sait_cancelled_email(user, db, key: str, until_text: str = "") -> bool:
    et = f"sait_cancel_{key}"[:50]
    if sait_already_sent(db, user.id, et):
        return True
    line = f"Your plan stays active until <b>{_h.escape(until_text)}</b>, and you will not be charged again." if until_text else "You will not be charged again."
    inner = _plain_block(user, "Your SAYIT cancellation is confirmed.",
                         [line, "Your recordings stay in your account and replaying them is always free. If you change your mind, you can resume your plan at any time."],
                         "Back to SAYIT", _link("/"))
    return _send(user, db, et, "Your SAYIT cancellation is confirmed", _shell(inner, user))


def send_sait_idle_email(user, db, key: str) -> bool:
    """Seven days without practice. Promotional: only for people who agreed to tips and offers."""
    et = f"sait_idle_{key}"[:50]
    if sait_already_sent(db, user.id, et):
        return True
    inner = _plain_block(user, "Let&rsquo;s get your voice back into practice.",
                         ["It has been a week since your last sentence. A few minutes of practice is all it takes to keep your delivery sharp.",
                          "Choose the sentence you need for your next interview, meeting or conversation, and hear how to say it."], "Practise a sentence", _link("/"), promo=True)
    return _send(user, db, et, "Let's get your voice back into practice", _shell(inner, user, promo=True), unsubscribe=True)


def send_sait_expired_email(user, db, key: str) -> bool:
    """Expired subscription: an invitation to renew. Promotional (people who agreed to tips and offers), once per ended period."""
    et = f"sait_expired_{key}"[:50]
    if sait_already_sent(db, user.id, et):
        return True
    inner = _plain_block(user, "We&rsquo;d love to have you back.",
                         ["Your SAYIT subscription has ended, but your recordings are still in your account and replaying them is always free.",
                          "Renew any time to keep preparing for interviews, presentations, meetings and conversations."], "Renew my subscription", _link("/#pricing"), promo=True)
    return _send(user, db, et, "Your SAYIT subscription has ended", _shell(inner, user, promo=True), unsubscribe=True)