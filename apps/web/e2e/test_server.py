"""Loopback-only test server with an isolated database and a test-only mail sink."""
import os
from pathlib import Path
import uvicorn

os.environ.setdefault('REDIS_URL', 'redis://127.0.0.1:6379/15')
from bookfactory import auth  # noqa: E402
from bookfactory.db import Base, engine  # noqa: E402
from bookfactory.main import app  # noqa: E402
from bookfactory.campaigns import tick_campaigns  # noqa: E402
from bookfactory.db import SessionLocal  # noqa: E402

sink = Path(os.environ['BOOKFACTORY_TEST_MAIL_SINK'])
auth.send_link = lambda token: sink.write_text(token, encoding='utf-8')
Base.metadata.create_all(engine)

@app.post('/test/tick')
def tick():
    with SessionLocal() as db:
        tick_campaigns(db)
    return {'ok': True}

if os.environ.get('BOOKFACTORY_TEST_PROVIDER') == 'synthetic':
    from fake_models import install

    install(app)

uvicorn.run(app, host='127.0.0.1', port=int(os.environ['BOOKFACTORY_TEST_API_PORT']), log_level='warning')
