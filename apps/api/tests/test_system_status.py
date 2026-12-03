import json
import os

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory.main import system_status


def test_system_status_exposes_retention_without_extra_state(tmp_path, monkeypatch):
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    (tmp_path / "backup-status.json").write_text(
        json.dumps(
            {
                "local_status": "completed",
                "offsite_status": "not_configured",
                "retention_status": "completed",
                "timestamp": "test",
                "private_path": "secret",
            }
        ),
        encoding="utf-8",
    )
    backup = system_status()["backup"]
    assert backup["retention_status"] == "completed" and "private_path" not in backup
    (tmp_path / "backup-status.json").write_text('{"local_status":"completed"}', encoding="utf-8")
    assert "retention_status" not in system_status()["backup"]
