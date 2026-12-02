"""Initialize a developer configuration without replacing existing secrets."""

import base64
import os
from pathlib import Path
import secrets

base = Path(__file__).resolve().parents[1]
state = base / ".runtime/state"
state.mkdir(parents=True, exist_ok=True)
path = base / ".env"
pw = secrets.token_urlsafe(27)
items = {
    "POSTGRES_USER": "bestbooks",
    "POSTGRES_DB": "bestbooks",
    "POSTGRES_PASSWORD": pw,
    "DATABASE_URL": f"postgresql+psycopg://bestbooks:{pw}@postgres:5432/bestbooks",
    "REDIS_URL": "redis://redis:6379/0",
    "APP_SECRET": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
    "PUBLIC_URL": "https://localhost:8443",
    "OWNER_EMAIL": "maksim@kuchermg.ru",
    "SMTP_HOST": "smtp.spaceweb.ru",
    "SMTP_PORT": "465",
    "SMTP_USER": "",
    "SMTP_PASSWORD": "",
    "BOOKFACTORY_GATEWAY_BIND": "127.0.0.1",
    "BOOKFACTORY_STATE_DIR": "./.runtime/state",
    "BOOKFACTORY_DEMO_ENABLED": "true",
}
try:
    fd = os.open(path, os.O_EXCL | os.O_CREAT | os.O_WRONLY, 0o600)
except FileExistsError:
    print("Существующая .env сохранена.")
else:
    with os.fdopen(fd, "w", encoding="utf-8") as file:
        file.writelines(f"{key}={value}\n" for key, value in items.items())
    print("Создана локальная .env. Для доставки писем задайте SMTP_USER и SMTP_PASSWORD.")
