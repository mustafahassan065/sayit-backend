"""Customer profile and email history. The Say It tables (generations, subscriptions, top-ups) are in voice_model.py."""
from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, func
from database import Base


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, default="")
    email = Column(String, unique=True, index=True, nullable=False)
    password_hash = Column(String, nullable=False)
    marketing_ok = Column(Boolean, default=False)           # agreed to tips and offers (transactional emails are always sent)
    signup_source = Column(String, default="sayit")
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class EmailLog(Base):
    """Every email sent (or failed). Also the 'already sent' record, so one event never sends twice."""
    __tablename__ = "email_log"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True)
    email_type = Column(String, index=True)
    email_subject = Column(String)
    status = Column(String)                                 # sent | failed
    message_id = Column(String, default="")
    sent_at = Column(DateTime(timezone=True), server_default=func.now())


class UserInterest(Base):
    """Interest CATEGORIES only (never the customer's sentences): dating, leadership, interview, speaking, learning ..."""
    __tablename__ = "user_interest"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), index=True, nullable=False)
    category = Column(String, index=True)
    hits = Column(Integer, default=0)
    updated_at = Column(DateTime(timezone=True), server_default=func.now(), onupdate=func.now())