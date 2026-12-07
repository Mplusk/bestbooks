import hashlib
import hmac
import os
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import BigInteger, Integer, String, delete, select, update
from sqlalchemy.orm import Mapped, Session, mapped_column

from .db import Base, get_db

router = APIRouter(prefix="/auth")
COOKIE = "__Host-bf_session"
OWNER = "maksim@kuchermg.ru"


class Credential(Base):
    __tablename__ = "login_credentials"
    digest: Mapped[str] = mapped_column(String(64), primary_key=True)
    purpose: Mapped[str] = mapped_column(String(10), index=True)
    expires: Mapped[int] = mapped_column(BigInteger, index=True)
    touched: Mapped[int] = mapped_column(BigInteger)


class Window(Base):
    __tablename__ = "login_limits"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    count: Mapped[int] = mapped_column(Integer)
    expires: Mapped[int] = mapped_column(BigInteger, index=True)


class EmailInput(BaseModel):
    email: str = Field(min_length=1, max_length=320)


class LinkInput(BaseModel):
    token: str = Field(min_length=30, max_length=128)


class AccountSession(BaseModel):
    email: str
    csrf_token: str


class LoginNotice(BaseModel):
    message: str


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def origin() -> str:
    return os.environ["PUBLIC_URL"].rstrip("/")


def check_origin(request: Request) -> None:
    if request.headers.get("origin") != origin():
        raise HTTPException(403, "Источник запроса не разрешён")


def send_link(token: str) -> None:
    message = EmailMessage()
    message["From"] = os.environ["SMTP_USER"]
    message["To"] = OWNER
    message["Subject"] = "Вход в BookFactory"
    message.set_content(
        "Чтобы открыть свою редакцию, перейдите по ссылке:\n\n"
        + origin()
        + "/login#token="
        + token
        + "\n\nСсылка действует 15 минут и сработает один раз. "
        "Если вы не запрашивали вход, пропустите это письмо."
    )
    with smtplib.SMTP_SSL(
        os.environ["SMTP_HOST"],
        int(os.getenv("SMTP_PORT", "465")),
        timeout=15,
        context=ssl.create_default_context(),
    ) as client:
        client.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        client.send_message(message)


def deliver(token: str) -> None:
    from .db import SessionLocal

    try:
        send_link(token)
        import logging

        logging.getLogger("uvicorn.error").info("SpaceWeb accepted owner sign-in email")
    except (OSError, smtplib.SMTPException):
        import logging

        logging.getLogger(__name__).error("SpaceWeb declined login email delivery")
        with SessionLocal.begin() as db:
            db.execute(delete(Credential).where(Credential.digest == digest(token)))


def throttle(db: Session, scope: str, now: int, maximum: int) -> bool:
    # Each window has its own row. PostgreSQL serializes concurrent increments.
    from sqlalchemy.dialects.postgresql import insert as pg_insert
    from sqlalchemy.dialects.sqlite import insert as sqlite_insert

    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    bucket = now // 300
    key = digest(f"{bucket}:{scope}")
    stmt = insert(Window).values(key=key, count=1, expires=(bucket + 1) * 300)
    count = db.scalar(
        stmt.on_conflict_do_update(
            index_elements=[Window.key], set_={"count": Window.count + 1}
        ).returning(Window.count)
    )
    return count <= maximum


@router.post(
    "/request", status_code=202, response_model=LoginNotice, dependencies=[Depends(check_origin)]
)
def request_link(
    data: EmailInput, request: Request, background: BackgroundTasks, db: Session = Depends(get_db)
):
    now = int(time.time())
    db.execute(delete(Window).where(Window.expires <= now))
    db.execute(delete(Credential).where(Credential.expires <= now))
    ip = request.client.host if request.client else "unknown"
    allowed = throttle(db, "ip:" + ip, now, 12)
    is_owner = hmac.compare_digest(data.email.strip().casefold().encode(), OWNER.encode())
    if allowed and is_owner and throttle(db, "owner", now, 5):
        token = secrets.token_urlsafe(32)
        db.add(Credential(digest=digest(token), purpose="link", expires=now + 900, touched=now))
        db.commit()
        background.add_task(deliver, token)
    else:
        db.commit()
    return {"message": "Если адресу разрешён вход, на него придёт письмо."}


def csrf(token: str) -> str:
    return hmac.new(os.environ["APP_SECRET"].encode(), token.encode(), hashlib.sha256).hexdigest()


@router.post("/verify", response_model=AccountSession, dependencies=[Depends(check_origin)])
def verify(data: LinkInput, response: Response, db: Session = Depends(get_db)):
    now = int(time.time())
    used = db.execute(
        delete(Credential).where(
            Credential.digest == digest(data.token),
            Credential.purpose == "link",
            Credential.expires > now,
        )
    ).rowcount
    if used != 1:
        raise HTTPException(401, "Ссылка истекла или уже использована")
    token = secrets.token_urlsafe(32)
    db.add(Credential(digest=digest(token), purpose="session", expires=now + 604800, touched=now))
    db.commit()
    response.set_cookie(
        COOKIE, token, max_age=604800, secure=True, httponly=True, samesite="lax", path="/"
    )
    return {"email": OWNER, "csrf_token": csrf(token)}


def owner(request: Request, db: Session = Depends(get_db)) -> str:
    token = request.cookies.get(COOKIE, "")
    if len(token) != 43:
        raise HTTPException(401, "Требуется вход")
    now = int(time.time())
    valid = db.execute(
        update(Credential)
        .where(
            Credential.digest == digest(token),
            Credential.purpose == "session",
            Credential.expires > now,
            Credential.touched > now - 43200,
        )
        .values(touched=now)
    ).rowcount
    if valid != 1:
        raise HTTPException(401, "Сессия истекла")
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        check_origin(request)
        if not hmac.compare_digest(
            request.headers.get("X-CSRF-Token", "").encode(), csrf(token).encode()
        ):
            raise HTTPException(403, "Проверка безопасности запроса не пройдена")
    db.commit()
    return token


def owner_readonly(request: Request, db: Session = Depends(get_db)) -> str:
    """Authenticate a read-only request without extending session activity."""
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        raise HTTPException(405, "Метод недоступен")
    token = request.cookies.get(COOKIE, "")
    if len(token) != 43:
        raise HTTPException(401, "Требуется вход")
    now = int(time.time())
    valid = db.scalar(select(Credential.digest).where(
        Credential.digest == digest(token), Credential.purpose == "session",
        Credential.expires > now, Credential.touched > now - 43200,
    ))
    if not valid:
        raise HTTPException(401, "Сессия истекла")
    return token


@router.get("/me", response_model=AccountSession)
def me(token: str = Depends(owner)):
    return {"email": OWNER, "csrf_token": csrf(token)}


@router.post("/logout")
def logout(response: Response, token: str = Depends(owner), db: Session = Depends(get_db)):
    db.execute(delete(Credential).where(Credential.digest == digest(token)))
    db.commit()
    response.delete_cookie(COOKIE, secure=True, httponly=True, samesite="lax", path="/")
    return {"ok": True}
