"""Legacy disclosure evidence retains its original hashed payload on restore."""
import hashlib
import io
import json
import os
import zipfile

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

os.environ.setdefault("DATABASE_URL", "sqlite://")

from bookfactory.anchor_disclosure_archive import AnchorDisclosureArchive
from bookfactory.anchor_disclosure import DisclosureTask
from bookfactory.anchor_disclosure_continuation import Continuation
from bookfactory.anchor_local_certificate import LocalCertificate
from bookfactory.literature import manifest_hash
from test_restore_original_ids import client_for, post_archive


def _edit_zip(content, edit):
    with zipfile.ZipFile(io.BytesIO(content)) as original:
        project = json.loads(original.read("project.json"))
        manifest = json.loads(original.read("manifest.json"))
        edit(project)
        payload = json.dumps(project, ensure_ascii=False).encode()
        manifest["sha256"] = hashlib.sha256(payload).hexdigest()
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w") as result:
            for name in original.namelist():
                result.writestr(name, payload if name == "project.json" else
                                json.dumps(manifest) if name == "manifest.json" else original.read(name))
        return out.getvalue()


def test_original_history_restores_twice_and_copy_rejected(tmp_path):
    source, engine = client_for(tmp_path / "source.db")
    clients = [source]
    engines = [engine]
    try:
        pid = source.post("/api/v1/projects", json={"title": "Книга"}).json()["id"]
        bid = source.post(f"/api/v1/projects/{pid}/books", json={"title": "Книга"}).json()["id"]
        scene = source.post(f"/api/v1/projects/{pid}/books/{bid}/scenes",
                            json={"title": "Сцена", "text": "Кот нашёл письмо."}).json()
        snapshot = {"canon_head_id": "old-canon", "scene_id": scene["id"], "quote": "Кот нашёл письмо."}
        certificate = {"scene_id": scene["id"], "revision_id": scene["revision_id"]}
        rows = [
            {"id": "t1", "project_id": pid, "scene_id": scene["id"], "snapshot": snapshot,
             "snapshot_hash": manifest_hash(snapshot)},
            {"id": "c1", "project_id": pid, "payload": certificate,
             "certificate_sha256": manifest_hash(certificate)},
        ]
        with Session(engine) as db:
            for table, payload in zip(("anchor_disclosure_tasks", "anchor_disclosure_local_certificates"), rows):
                db.add(AnchorDisclosureArchive(source_table=table, payload=payload, archived_at=1))
            db.commit()
        exported = source.get(f"/api/v1/projects/{pid}/archive-export?include_evidence=true")
        assert exported.status_code == 200, exported.text

        # A regular copy cannot rebind the original signed JSON.
        with zipfile.ZipFile(io.BytesIO(exported.content)) as bundle:
            project = json.loads(bundle.read("project.json"))
        assert [x["payload"] for x in project["anchor_disclosure_archive"]] == rows
        plain = source.get(f"/api/v1/projects/{pid}/archive-export")
        blocked = source.post("/api/v1/archives/import",
                              files={"file": ("project.zip", plain.content, "application/zip")})
        assert blocked.status_code == 409 and "сохранением ID" in blocked.text

        # Changing a nested proof and recomputing its outer hash is still rejected.
        def tamper(project):
            proof = project["anchor_disclosure_archive"][0]
            proof["payload"]["snapshot"]["canon_head_id"] = "forged"
            proof["payload_sha256"] = manifest_hash(proof["payload"])

        check, check_engine = client_for(tmp_path / "tamper.db")
        clients.append(check)
        engines.append(check_engine)
        rejected = post_archive(check, _edit_zip(exported.content, tamper))
        assert rejected.status_code == 422 and "исходный снимок" in rejected.text

        content = exported.content
        for n in range(2):
            client, current_engine = client_for(tmp_path / f"restore-{n}.db")
            clients.append(client)
            engines.append(current_engine)
            response = post_archive(client, content)
            assert response.status_code == 201, response.text
            with Session(current_engine) as db:
                restored = db.scalars(select(AnchorDisclosureArchive).order_by(AnchorDisclosureArchive.seq)).all()
                assert [x.payload for x in restored] == rows
                assert all(x.imported for x in restored)
                assert manifest_hash(restored[0].payload["snapshot"]) == restored[0].payload["snapshot_hash"]
                assert manifest_hash(restored[1].payload["payload"]) == restored[1].payload["certificate_sha256"]
            again = client.get(f"/api/v1/projects/{pid}/archive-export?include_evidence=true")
            assert again.status_code == 200, again.text
            content = again.content
    finally:
        for client in clients:
            client.close()
        for current_engine in engines:
            current_engine.dispose()


def test_live_history_is_project_scoped_read_only_and_round_trips(tmp_path):
    source, engine = client_for(tmp_path / "live.db")
    clients, engines = [source], [engine]
    try:
        pid = source.post("/api/v1/projects", json={"title": "Свой"}).json()["id"]
        other = source.post("/api/v1/projects", json={"title": "Чужой"}).json()["id"]
        snapshot = {"canon_head_id": "original-head", "quote": "Свой текст"}
        certificate = {"anchor_id": "a1", "canon_head_id": "original-head"}
        with Session(engine) as db:
            for project, task in ((pid, "task1"), (pid, "task2"), (other, "foreign")):
                db.add(DisclosureTask(
                    id=task, project_id=project, scene_id="scene", revision_id="revision",
                    anchor_id="a1", request_key=task, body_hash="b" * 64, status="succeeded",
                    phase="second", snapshot=snapshot, snapshot_hash=manifest_hash(snapshot),
                    first_result={"provider": "one"}, second_result={"provider": "two"},
                    lease=0, fence=0, due=0, created_at=1))
            db.add(Continuation(
                id="cont1", project_id=pid, source_task_id="task1", child_task_id="task2",
                request_key="continuation", output_limit=100, operator="owner",
                source_snapshot_hash="a" * 64, first_result_hash="b" * 64,
                source_terminal_hash="c" * 64, created_at=2))
            db.add(LocalCertificate(
                id="cert1", task_id="task1", project_id=pid, scene_id="scene",
                revision_id="revision", anchor_id="a1", source_canon_head_id="original-head",
                payload=certificate, certificate_sha256=manifest_hash(certificate), created_at=3))
            db.commit()
        plain = source.get(f"/api/v1/projects/{pid}/archive-export")
        with zipfile.ZipFile(io.BytesIO(plain.content)) as bundle:
            assert not json.loads(bundle.read("project.json"))["anchor_disclosure_archive"]
        full = source.get(f"/api/v1/projects/{pid}/archive-export?include_evidence=true")
        assert full.status_code == 200, full.text
        with zipfile.ZipFile(io.BytesIO(full.content)) as bundle:
            records = json.loads(bundle.read("project.json"))["anchor_disclosure_archive"]
        assert len(records) == 4
        assert all(r["payload"]["project_id"] == pid for r in records)
        assert "foreign" not in json.dumps(records)
        original_payloads = [x["payload"] for x in records]
        content = full.content
        for n in range(2):
            client, restore_engine = client_for(tmp_path / f"live-copy-{n}.db")
            clients.append(client)
            engines.append(restore_engine)
            response = post_archive(client, content)
            assert response.status_code == 201, response.text
            with Session(restore_engine) as db:
                history = db.scalars(select(AnchorDisclosureArchive).order_by(AnchorDisclosureArchive.seq)).all()
                assert [x.payload for x in history] == original_payloads
                assert all(x.imported for x in history)
                assert db.scalars(select(DisclosureTask)).all() == []
                assert db.scalars(select(Continuation)).all() == []
                assert db.scalars(select(LocalCertificate)).all() == []
            again = client.get(f"/api/v1/projects/{pid}/archive-export?include_evidence=true")
            assert again.status_code == 200, again.text
            content = again.content
    finally:
        for client in clients:
            client.close()
        for current_engine in engines:
            current_engine.dispose()


@pytest.mark.parametrize("secret", [
    {"metadata": {"api_key": "test-key-not-real"}},
    {"metadata": ["Bearer test-credential-not-real"]},
])
def test_secret_in_history_blocks_export_and_import_without_disclosure(tmp_path, secret):
    source, engine = client_for(tmp_path / "secret-source.db")
    target, target_engine = client_for(tmp_path / "secret-target.db")
    try:
        pid = source.post("/api/v1/projects", json={"title": "Свой"}).json()["id"]
        # A normal usage counter is not treated as an access token.
        snapshot = {"usage": {"prompt_tokens": 17, "completion_tokens": 9}}
        payload = {"id": "t1", "project_id": pid, "snapshot": snapshot,
                   "snapshot_hash": manifest_hash(snapshot)}
        with Session(engine) as db:
            row = AnchorDisclosureArchive(source_table="anchor_disclosure_tasks",
                                          payload=payload, archived_at=1)
            db.add(row)
            db.commit()
            row_id = row.seq
        clean = source.get(f"/api/v1/projects/{pid}/archive-export?include_evidence=true")
        assert clean.status_code == 200, clean.text

        def inject(project):
            proof = project["anchor_disclosure_archive"][0]
            inner = proof["payload"]["snapshot"]
            inner.update(secret)
            proof["payload"]["snapshot_hash"] = manifest_hash(inner)
            proof["payload_sha256"] = manifest_hash(proof["payload"])

        forged = post_archive(target, _edit_zip(clean.content, inject))
        assert forged.status_code == 422
        assert "test-key-not-real" not in forged.text
        assert "test-credential-not-real" not in forged.text

        with Session(engine) as db:
            row = db.get(AnchorDisclosureArchive, row_id)
            changed = dict(row.payload)
            changed["snapshot"] = {**snapshot, **secret}
            changed["snapshot_hash"] = manifest_hash(changed["snapshot"])
            row.payload = changed
            db.commit()
        for suffix in ("", "?include_evidence=true"):
            blocked = source.get(f"/api/v1/projects/{pid}/archive-export{suffix}")
            assert blocked.status_code == 409
            assert "test-key-not-real" not in blocked.text
            assert "test-credential-not-real" not in blocked.text
    finally:
        source.close()
        target.close()
        engine.dispose()
        target_engine.dispose()
