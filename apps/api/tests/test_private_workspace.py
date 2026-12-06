import base64
import json
import os
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

os.environ.setdefault("DATABASE_URL", "sqlite://")
from bookfactory import auth, db, jobs, providers
from bookfactory.adapters import GeminiAdapter, Result
from bookfactory.main import app


@pytest.fixture
def site(isolated_engine, monkeypatch):
    monkeypatch.setenv("APP_SECRET", base64.urlsafe_b64encode(os.urandom(32)).decode())
    monkeypatch.setenv("PUBLIC_URL", "https://testserver")
    engine = isolated_engine
    factory = sessionmaker(engine, expire_on_commit=False)

    def sessions():
        with factory() as session:
            yield session

    app.dependency_overrides[db.get_db] = sessions
    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(providers, "SessionLocal", factory)
    monkeypatch.setattr(jobs, "SessionLocal", factory)
    mailbox = []
    monkeypatch.setattr(auth, "send_link", mailbox.append)
    with TestClient(
        app, base_url="https://testserver", headers={"Origin": "https://testserver"}
    ) as client:
        yield client, mailbox, factory
    app.dependency_overrides.clear()
    engine.dispose()


P = "/api/v1"


def login(client, mailbox):
    assert client.post(P + "/auth/request", json={"email": auth.OWNER.upper()}).status_code == 202
    result = client.post(P + "/auth/verify", json={"token": mailbox[-1]})
    assert result.status_code == 200, result.text
    assert "HttpOnly" in result.headers["set-cookie"]
    client.headers["X-CSRF-Token"] = result.json()["csrf_token"]


def test_closed_auth_and_single_use(site):
    client, mailbox, factory = site
    for path in (
        "/projects",
        "/jobs",
        "/routing",
        "/providers",
        "/system/status",
        "/jobs/private/events",
        "/projects/private/archive-export",
        "/projects/private/books/book/export",
        "/projects/private/files/file",
        "/projects/private/branches",
        "/qualifications/current",
    ):
        assert client.get(P + path).status_code == 401
    assert client.post(P + "/auth/request", json={"email": "other@example.org"}).status_code == 202
    assert not mailbox
    login(client, mailbox)
    assert client.get(P + "/auth/me").json()["email"] == auth.OWNER
    with factory() as session:
        assert not session.get(auth.Credential, mailbox[-1])
    assert client.post(P + "/auth/verify", json={"token": mailbox[-1]}).status_code == 401
    for headers in ({"Origin": "https://other.example"}, {"X-CSRF-Token": "x"}):
        assert (
            client.post(P + "/projects", json={"title": "Роман"}, headers=headers).status_code
            == 403
        )
    assert client.post(P + "/auth/logout").status_code == 200
    assert client.get(P + "/projects").status_code == 401


def test_system_status_only_reports_recorded_allowed_restore_fields(site, monkeypatch, tmp_path):
    client, mailbox, _ = site
    monkeypatch.setenv("STATE_DIR", str(tmp_path))
    (tmp_path / "restore-drill.json").write_text(json.dumps({
        "status": "completed", "timestamp": "2026-12-06T12:00:00Z",
        "public_table_contents_verified": True, "snapshot": "private-snapshot-name",
    }))
    assert client.get(P + "/system/status").status_code == 401
    login(client, mailbox)
    data = client.get(P + "/system/status").json()
    assert data["restore_drill"]["public_table_contents_verified"] is True
    assert "snapshot" not in data["restore_drill"]
    assert data["backup"]["status"] == "not_recorded"
    assert data["backup_success"]["status"] == "not_recorded"
    (tmp_path / "backup-success.json").write_text(json.dumps({
        "timestamp": "2026-12-06T12:00:00Z", "size_bytes": 2048,
        "path": "private-snapshot-name",
    }))
    assert client.get(P + "/system/status").json()["backup_success"] == {
        "timestamp": "2026-12-06T12:00:00Z", "size_bytes": 2048,
    }
    (tmp_path / "restore-drill.json").write_text("{")
    assert client.get(P + "/system/status").json()["restore_drill"] == {"status": "not_recorded"}


def test_gigachat_connection_private_and_scope_preserved(site):
    client, mailbox, factory = site
    login(client, mailbox)
    key = "test-gigachat-secret-012345"
    response = client.post(P + "/providers", json={"provider": "gigachat", "name": "GigaChat", "api_key": key, "gigachat_scope": "GIGACHAT_API_B2B"})
    assert response.status_code == 201
    data = response.json()
    assert data["gigachat_scope"] == "GIGACHAT_API_B2B"
    assert key not in response.text
    assert key not in client.get(P + "/providers").text
    with factory() as session:
        row = session.get(providers.Connection, data["id"])
        assert row.secret != key
        assert providers.decrypt(row) == key
    assert client.post(P + "/providers", json={"provider": "gemini", "name": "Wrong", "api_key": key, "gigachat_scope": "GIGACHAT_API_B2B"}).status_code == 422


def test_deepseek_probe_allows_reasoning_budget_and_protects_key(site, monkeypatch):
    client, mailbox, factory = site
    login(client, mailbox)
    key = "test-deepseek-secret-012345"
    created = client.post(P + "/providers", json={"provider": "deepseek", "name": "DeepSeek", "api_key": key})
    assert created.status_code == 201 and key not in created.text
    provider_id = created.json()["id"]
    with factory.begin() as session:
        row = session.get(providers.Connection, provider_id)
        assert row.secret != key and providers.decrypt(row) == key
        session.add(providers.Catalog(connection_id=provider_id, model="deepseek-flash", name="DeepSeek", raw={}, methods=[], state="available", probes={}, output_limit=2048))
    calls = []
    class Fake:
        def generate(self, model, family, instruction, payload, limit, schema, stream):
            calls.append((model, family, limit))
            return Result('{"ok":true}', model, "fake")
        def close(self):
            pass
    monkeypatch.setattr(providers, "adapter", lambda c: Fake())
    response = client.post(P + "/providers/" + provider_id + "/probe", json={"model": "deepseek-flash", "operation": "structured"})
    assert response.status_code == 200 and response.json()["result"] == "supported"
    assert calls == [("deepseek-flash", "chatCompletions", 2048)]
    assert key not in client.get(P + "/providers").text


def test_expiry_and_throttle(site, monkeypatch):
    client, mailbox, _ = site
    for _ in range(8):
        client.post(P + "/auth/request", json={"email": auth.OWNER})
    assert len(mailbox) == 5
    stamp = auth.time.time()
    monkeypatch.setattr(auth.time, "time", lambda: stamp + 901)
    assert client.post(P + "/auth/verify", json={"token": mailbox[-1]}).status_code == 401


@pytest.mark.parametrize(
    "preset,required_repairs,scenario",
    [
        ("openai_gemini", 0, "normal"),
        ("gemini_openai", 0, "normal"),
        ("openai", 0, "normal"),
        ("gemini", 0, "normal"),
        ("openai_gemini", 1, "normal"),
        ("gemini_openai", 2, "normal"),
        ("gemini_openai", 4, "limit"),
        ("openai_gemini", 2, "cumulative"),
        ("openai", 1, "same_model"),
        ("openai_gemini", 1, "no_edits"),
        ("openai_gemini", 1, "protected"),
        ("openai_gemini", 1, "stale"),
        ("openai_gemini", 0, "legacy_quality"),
        ("openai_gemini", 0, "legacy_unblind"),
        ("openai_gemini", 0, "independent_blocker"),
        ("openai_deepseek", 1, "local_pipeline"),
    ],
)
def test_catalog_routing_and_durable_jobs(
    site, monkeypatch, preset, required_repairs, scenario
):
    from test_lqe_regression import passing_review

    from bookfactory.lqe_metrics import KEYS

    client, mailbox, factory = site
    login(client, mailbox)
    continuity_checks = []
    pairs = []
    bad_quotes = []
    review_findings = []
    specialists = preset == "openai_gemini" and required_repairs == 1 and scenario == "normal"
    # Synthetic transport. Each local correction changes one word. Use the
    # immutable first text to detect cumulative loss even after two local wins.
    originals = ["вчерась", "оттудова", "здеся", "ихний"]
    replacements = ["вчера", "оттуда", "здесь", "их"]
    versions = [
        "В архив легла серебряная нить. Писарь прочёл вслух четыре слова в тетради. "
        + ", ".join(originals)
        + "."
    ]
    for old, new in zip(originals, replacements, strict=True):
        versions.append(versions[-1].replace(old, new))

    class Transport:
        def __init__(self, p):
            self.provider = p

        def close(self):
            pass

        def list_models(self):
            yield "fixture-model-" + self.provider, "Test", {}, [], 16000, 1000
            yield "fixture-critic-" + self.provider, "Test critic", {}, [], 16000, 1000

        def count_tokens(self, *args):
            return 50

        def generate(
            self, model, family, instructions, payload, limit, schema=None, stream=False
        ):
            if not schema:
                content = versions[0]
            elif "ok" in schema["properties"]:
                content = json.dumps({"ok": True})
            elif "facts" in schema["properties"]:
                content = json.dumps({"facts": []})
            elif "checks" in schema["properties"]:
                assert "диалог" in instructions.lower()
                content = json.dumps({
                    "coverage": {"criterion":"dialogue","status":"NOT_APPLICABLE",
                                 "quote":"","reason":"Нет реплик"},
                    "checks":[], "findings":[],
                })
            elif "coverage" in schema["properties"]:
                quote = bad_quotes.pop(0) if bad_quotes else "серебряная нить"
                if specialists and "итоговое заключение" in instructions:
                    assert [x["role"] for x in json.loads(payload)["источники"]["specialist_reports"]] == [
                        "dialogue_expert","literary_critic"
                    ]
                findings = list(review_findings)
                is_verifier = "повторно и независимо оцени исходную сцену" in instructions.lower()
                if is_verifier:
                    source = json.loads(payload)["источники"]
                    assert "initial_quality_review" not in source
                    assert "specialist_reviews" not in source
                    assert "specialist_reports" not in source
                if scenario == "independent_blocker" and is_verifier:
                    findings.append(dict(criterion="style", severity="HIGH", quote=originals[0],
                                         explanation="Тестовое существенное замечание", recommendation="Проверить"))
                content = json.dumps(
                    {
                        "spelling": "CLEAR",
                        "punctuation": "CLEAR",
                        "contradictions": "CLEAR",
                        "coverage": [
                            {
                                "criterion": key,
                                "status": "NOT_APPLICABLE" if specialists and key=="dialogue" else "CHECKED",
                                "quote": "" if specialists and key=="dialogue" else quote,
                                "reason": "Синтетическая проверка",
                            }
                            for key in KEYS
                        ],
                        "findings": findings,
                    }
                )
            elif "edits" in schema["properties"]:
                index = len(continuity_checks) - 1
                edits = [
                    {"original": originals[index], "replacement": replacements[index]}
                ]
                content = json.dumps({"edits": [] if scenario == "no_edits" else edits})
            elif "preferred" in schema["properties"]:
                pair = json.loads(payload)
                assert set(pair) == {"versions", "targets", "context"}
                index = len(continuity_checks)
                label = next(
                    k for k, v in pair["versions"].items() if v == versions[index]
                )
                other = "B" if label == "A" else "A"
                reference = versions.index(pair["versions"][other])
                pairs.append((reference, index))
                current = client.get(scene_url).json()
                assert current["text"] == versions[0]
                review = passing_review(pair, label)
                if scenario == "cumulative" and (reference, index) == (0, 2):
                    style = next(
                        d
                        for d in review["dimensions"]
                        if d["dimension"] == "author_style"
                    )
                    style.update(
                        stronger=other,
                        explanation="Потеря голоса при последовательной правке.",
                    )
                if scenario == "stale":
                    changed = client.put(
                        scene_url,
                        json={
                            "expected_revision_id": current["revision_id"],
                            "text": "Авторская версия.",
                        },
                    )
                    assert changed.status_code == 200
                content = json.dumps(review)
            else:
                output = {"findings": [], "summary": "Тест транспорта"}
                if "extraction_span_assessments" in schema["properties"]:
                    output["extraction_span_assessments"] = [
                        {"span_id": part["id"], "status": "NO_SIGNIFICANT_FACTS",
                         "reason": "Синтетическая фикстура", "extracted_quotes": [], "omissions": []}
                        for part in json.loads(payload)["проверяемые_фрагменты"]
                    ]
                if "plan_compliance" in schema["properties"]:
                    if len(continuity_checks) < required_repairs:
                        output["findings"].append(
                            {
                                "severity": "major",
                                "category": "continuity",
                                "quote": originals[len(continuity_checks)],
                                "message": f"Исправить слово номер {len(continuity_checks) + 1}.",
                                "suggestion": "Исправить.",
                            }
                        )
                    continuity_checks.append(True)
                    output["extraction_coverage"] = {
                        "status": "PASS",
                        "reason": "Проверка фикстуры",
                    }
                    output["plan_compliance"] = {
                        "status": "PASS",
                        "reason": "Проверка фикстуры",
                        "quote": "серебряная нить",
                    }
                content = json.dumps(output)
            return Result(content, "version-" + model, "response", {"fixture": True})

    factory_adapter = lambda c: Transport(c.provider)
    monkeypatch.setattr(providers, "adapter", factory_adapter)
    monkeypatch.setattr(jobs, "adapter", factory_adapter)
    ids = {}
    sides = preset.split("_")
    for kind in sides:
        response = client.post(
            P + "/providers",
            json={"provider": kind, "name": kind, "api_key": "synthetic-secret"},
        )
        assert response.status_code == 201, response.text
        assert "synthetic-secret" not in response.text
        id = ids[kind] = response.json()["id"]
        with factory() as dbs:
            assert "synthetic-secret" not in dbs.get(providers.Connection, id).secret
        providers.sync_one(id)
        assert {item["id"] for item in client.get(P + f"/providers/{id}/models").json()["items"]} == {
            "fixture-model-" + kind, "fixture-critic-" + kind}
        for operation in ("stream", "structured"):
            checked = client.post(
                P + f"/providers/{id}/probe",
                json={"model": "fixture-model-" + kind, "operation": operation},
            )
            assert checked.json()["result"] == "supported"
        checked = client.post(P + f"/providers/{id}/probe", json={"model": "fixture-critic-" + kind, "operation": "structured"})
        assert checked.json()["result"] == "supported"
    bindings = {
        role: {
            "connection_id": ids[
                sides[-1] if role in (*providers.REVIEWERS, "extractor", "regression_reviewer") else sides[0]
            ],
            "model": ("fixture-critic-" if role == "continuity_reviewer" else "fixture-model-") + (sides[-1] if role in (*providers.REVIEWERS, "extractor", "regression_reviewer") else sides[0]),
        }
        for role in providers.ROLES if role not in providers.SPECIALISTS
    }
    if scenario == "independent_blocker":
        bindings.pop("editor", None)
    if specialists:
        for role in ("dialogue_expert","literary_critic","final_reviewer"):
            bindings[role] = bindings["style_reviewer"]
    result = client.put(P + "/routing", json={"preset": "custom" if scenario == "local_pipeline" else preset, "bindings": bindings})
    assert result.status_code == 200, result.text
    project = client.post(P + "/projects", json={"title": "Архив"}).json()["id"]
    book = client.post(
        P + f"/projects/{project}/books", json={"title": "Книга"}
    ).json()["id"]
    path = P + f"/projects/{project}/books/{book}/scenes"
    initial = versions[0] if scenario == "protected" else ""
    created = client.post(path, json={"title": "Порог", "text": initial}).json()
    scene = created["id"]
    scene_url = P + f"/projects/{project}/scenes/{scene}"
    if scenario == "protected":
        assert (
            client.post(
                scene_url + "/protected",
                json={"revision_id": created["revision_id"], "quote": originals[0]},
            ).status_code
            == 201
        )
    path = P + f"/projects/{project}/documents"
    for kind in ("style", "plan"):
        doc = client.post(
            path, json={"kind": kind, "title": kind, "content": "Для теста"}
        ).json()
        assert client.post(path + "/" + doc["id"] + "/approve").status_code == 200
    assert (
        client.put(
            P + f"/projects/{project}/scenes/{scene}/scope", json={"plan_id": doc["id"]}
        ).status_code
        == 200
    )
    data = {"project_id": project, "scene_id": scene, "kind": "write"}
    if scenario == "local_pipeline": data['scene_pipeline'] = 'local-preflight-v1'
    req = lambda data: client.post(
        P + "/jobs", json=data, headers={"Idempotency-Key": "test-run"}
    )
    result = req(data)
    if preset in {"openai", "gemini"}:
        assert result.status_code == 409 and ("другую модель" in result.text or "разные модели" in result.text)
        return
    assert result.status_code == 202, result.text
    run = result.json()["id"]
    if scenario == "legacy_quality":
        with factory.begin() as db:
            obj = db.get(jobs.Run, run)
            obj.routing = {**obj.routing, "sequence": [role for role in obj.routing["sequence"] if role != "quality_verifier"]}
    if scenario == "legacy_unblind":
        with factory.begin() as db:
            obj = db.get(jobs.Run, run)
            obj.routing = {k: v for k, v in obj.routing.items() if k != "quality_verifier_method"}
    assert req(data).json()["id"] == run
    assert req({**data, "kind": "review"}).status_code == 409
    for _ in range(35):
        jobs.execute.run(run)
        if client.get(P + "/jobs/" + run).json()["status"] != "queued":
            break
    result = client.get(P + "/jobs/" + run).json()
    # This integration suite uses a fake transport. It may exercise all stages,
    # but it cannot yield a production-proven final scene PASS.
    expected = {"normal": "paused_review", "stale": "paused_stale", "legacy_unblind": "paused_provider"}.get(
        scenario, "paused_review"
    )
    assert result["status"] == expected, (
        result["error"],
        [s["role"] for s in result["steps"]],
    )
    steps = result["steps"]
    roles = [s["role"] for s in steps]
    if scenario == "legacy_unblind":
        assert result["error"] == "obsolete_literary_review_method"
        assert "final_validate" not in roles
        return
    if scenario in {"legacy_quality", "independent_blocker"}:
        assert "final_validate" not in roles
        assert result["status"] == "paused_review"
        if scenario == "independent_blocker":
            assert next(s for s in steps if s["role"] == "quality_verifier")["verification_quality"]["blockers"]
        return
    if specialists:
        assert roles.count("dialogue_expert") == roles.count("literary_critic") == 2
        for step in steps:
            if step["role"] == "quality":
                assert step["reviewer_role"] == "final_reviewer"
                assert len(step["specialist_hashes"]) == 2
    assert roles.count("writer") == int(not initial)
    for step in steps:
        if "provider" in step:
            assert (
                step["provider"]
                == sides[0 if step["role"] in {"writer", "editor"} else -1]
            )
    head = client.get(scene_url).json()
    assert head["accepted_revision_id"] is None
    if scenario == "stale":
        assert head["text"] == "Авторская версия."
        return
    if scenario in {"protected", "same_model", "no_edits"}:
        assert head["text"] == versions[0]
        assert steps[-1]["regression"]["status"] == "REVIEW"
        return
    if scenario == "cumulative":
        assert pairs == [(0, 1), (1, 2), (0, 2)]
        assert head["text"] == versions[0]
        report = steps[-1]["regression"]
        assert report["status"] == "REJECT"
        assert [c["verdict"]["status"] for c in report["comparisons"]] == [
            "PASS",
            "FAIL",
        ]
        return
    applied = min(required_repairs, 3)
    # Proposed edits remain provisional while test transport cannot establish
    # the production review required to promote them.
    assert head["text"] == versions[0]
    assert roles.count("editor") == applied
    assert roles.count("quality") == roles.count("extractor") == applied + 1
    assert roles.count("regression_previous") == applied
    assert roles.count("regression_original") == max(0, applied - 1)
    # A passing regression creates a new revision. Never reuse citations or
    # fact extraction from the version before the edit.
    for index, step in enumerate(steps):
        if step.get("role") in {"regression_previous", "regression_original"} and step.get("result_revision_id"):
            following = steps[index + 1:index + (5 if scenario == 'local_pipeline' else 4)]
            if scenario == 'local_pipeline':
                assert following[0]['role'] == 'scene_local_preflight'
                assert following[0]['revision_id'] == step['result_revision_id']
                following = following[1:]
            assert [item["role"] for item in following] == ["extractor", "continuity_reviewer", "style_reviewer"]
            assert all(item.get("target_revision_id") == step["result_revision_id"] for item in following)
    assert roles[-1] == "final_validate"
    if scenario == 'local_pipeline':
        assert roles.count('scene_local_preflight') == applied + 1
        import io, zipfile
        exported = client.get(P + f'/projects/{project}/archive-export?include_evidence=true')
        assert exported.status_code == 200, exported.text
        with zipfile.ZipFile(io.BytesIO(exported.content)) as archive:
            data = json.loads(archive.read('project.json'))
        local_history = [h['data']['archived_scene_preflight']['record'] for h in data['history'] if h['kind'] == 'scene_preflight']
        assert len(local_history) == 2
        assert local_history[0]['revision_id'] != local_history[1]['revision_id']
        assert local_history[0]['source_snapshot']['text'] != local_history[1]['source_snapshot']['text']
    if scenario == "normal":
        assert steps[-1]["status"] == "INCONCLUSIVE"
        assert "independent_review" in steps[-1]["output"]["coverage"]["not_run"]
    if preset == "openai_gemini" and not required_repairs:
        review_findings.append(dict(criterion="style",severity="LOW",quote=originals[0],
                                    explanation="Проверить оборот",recommendation="Уточнить формулировку"))
        for misses in (1, 2):
            bad_quotes.extend(["Несуществующая цитата"] * misses)
            check = client.post(P + "/jobs", json={**data, "kind": "quality"}).json()
            assert check["scene_title"]
            for _ in range(3):
                jobs.execute.run(check["id"])
            report = client.get(P + "/jobs/" + check["id"]).json()
            assert len(report["steps"]) == (3 if misses == 1 else 2)
            assert report["steps"][0]["status"] == "invalid_quote"
            assert report["steps"][0]["retry_instruction"]
            assert report["status"] == ("succeeded" if misses == 1 else "paused_review")
            assert client.get(scene_url).json()["revision_id"] == head["revision_id"]
        proposal = dict(expected_revision_id=head["revision_id"], original=originals[0],
                        replacement=replacements[0], goal="Проверить уместность наречия")
        compare = dict(**{**data, "kind": "compare"}, comparison=proposal)
        stale = {**compare, "comparison": {**proposal, "expected_revision_id": "stale"}}
        assert client.post(P + "/jobs", json=stale).status_code == 409
        check = client.post(P + "/jobs", json=compare)
        assert check.status_code == 202, check.text
        assert check.json()["routing_snapshot"]["voice_precheck_method"] == "voice-observations-v1"
        jobs.execute.run(check.json()["id"])
        result = client.get(P + "/jobs/" + check.json()["id"]).json()
        assert result["status"] == "succeeded", result["error"]
        assert result["steps"][0]["role"] == "author_proposal"
        assert result["steps"][-1]["regression"]["status"] == "PASS"
        assert client.get(scene_url).json()["revision_id"] == head["revision_id"]
        history = client.get(P + f"/projects/{project}/books/{book}/lqe/history").json()
        assert any(row["id"] == result["id"] for row in history)
        issue = next(i for r in history for i in r["issues"] if i["quote"] == originals[0])
        assert issue["status"] == "OPEN" and issue["confidence"] is None
        issue_url = scene_url + "/lqe/" + issue["run_id"] + "/decisions"
        mark = dict(revision_id=head["revision_id"],target=issue["id"],reason="Сверено с текстом")
        assert client.post(issue_url,json={**mark,"action":"fixed"}).status_code == 409
        confirmed = client.post(issue_url,json={**mark,"action":"confirm"})
        assert confirmed.status_code == 200, confirmed.text
        url = scene_url + "/lqe/" + result["id"] + "/decisions"
        choice = dict(revision_id=head["revision_id"],target="comparison",reason="Проверено автором")
        rejected = client.post(url,json={**choice,"action":"reject"})
        assert rejected.status_code == 200, rejected.text
        assert client.post(url,json={**choice,"action":"apply"}).status_code == 409
        applied = client.post(url,json={**choice,"action":"apply","previous_id":rejected.json()["id"]})
        assert applied.status_code == 200, applied.text
        current = client.get(scene_url).json()
        assert current["revision_id"] == applied.json()["result_id"]
        assert current["text"] == versions[1] and current["accepted_revision_id"] is None
        fixed = client.post(issue_url,json={**mark,"action":"fixed","previous_id":confirmed.json()["id"],
                                            "expected_current_revision":current["revision_id"]})
        assert fixed.status_code == 200, fixed.text
        report_url = P + f"/projects/{project}/books/{book}/lqe/report"
        exported = client.get(report_url)
        assert "no-store" in exported.headers["cache-control"]
        assert next(i for r in exported.json()["runs"] for i in r["issues"] if i["id"]==issue["id"])["status"]=="FIXED"
        row = next(r for r in exported.json()["runs"] if r["id"] == result["id"])
        assert [d["action"] for d in row["decisions"]] == ["reject", "apply"]
        change = row["changes"][0]
        assert change["before"] == head["revision_id"]
        assert change["after"] == current["revision_id"]
        assert change["after_score"] is None
        assert change["regressions"][-1]["status"] == "PASS"
        md = client.get(report_url + "?format=md")
        assert "Проверено автором" in md.text and current["revision_id"] in md.text
        assert client.get(report_url+"?format=html").status_code == 422
        import io
        import sys
        import zipfile

        for fmt in ("txt", "docx", "epub"):
            response = client.get(report_url + "?format=" + fmt)
            assert response.status_code == 200
            assert "no-store" in response.headers["cache-control"]
            assert "lqe-report." + fmt in response.headers["content-disposition"]
            assert "x-bookfactory-quality" not in response.headers
            content = response.content
            if fmt != "txt":
                with zipfile.ZipFile(io.BytesIO(content)) as archive:
                    content = b" ".join(archive.read(n) for n in archive.namelist()
                                        if n.endswith((".xml", ".xhtml")))
            assert "Проверено автором".encode() in content
            assert current["revision_id"].encode() in content
            assert "Готовность к публикации".encode() in content
        # Linux CI ships native Pango libraries. Windows developer machines may lack them.
        if sys.platform != "win32":
            pdf = client.get(report_url + "?format=pdf")
            assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")


def test_interactions_controlled_continuation():
    responses = iter(
        [
            SimpleNamespace(
                output_text="Бу",
                status="requires_continuation",
                continuation_token="next",
                model="m",
                id="first",
                usage=None,
            ),
            SimpleNamespace(
                output_text="ква", status="completed", model="m", id="second", usage=None
            ),
        ]
    )
    requests = []

    def create(**kwargs):
        requests.append(kwargs)
        return next(responses)

    client = object.__new__(GeminiAdapter)
    client.client = SimpleNamespace(interactions=SimpleNamespace(create=create))
    output = client.interact("m", "s", "original", 128, None, False)
    assert output.text == "Буква" and len(output.hops) == 2
    assert requests[0]["store"] is False and requests[1]["automatic_continuation"] is False
    assert requests[1]["input"] == "original" and requests[1]["continuation_token"] == "next"
    assert "previous_interaction_id" not in requests[1]


def test_routing_inheritance_run_override_and_neighbor_isolation(site):
    client, mailbox, factory = site
    login(client, mailbox)
    from bookfactory.literature import uid

    connection_id = uid()
    models = ("workspace-model", "series-model", "book-model", "run-model")
    with factory.begin() as dbs:
        dbs.add(
            providers.Connection(
                id=connection_id,
                provider="openai",
                name="Synthetic",
                secret="fixture",
                generation=1,
                enabled=True,
                status="ready",
            )
        )
        dbs.flush()
        for name in models:
            dbs.add(
                providers.Catalog(
                    connection_id=connection_id,
                    model=name,
                    name=name,
                    raw={},
                    methods=[],
                    input_limit=16000,
                    output_limit=1000,
                    state="available",
                    probes={"responses/structured": {"result": "supported", "generation": 1}},
                )
            )
    target = lambda model: {"connection_id": connection_id, "model": model}
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    other_project = client.post(P + "/projects", json={"title": "Другая серия"}).json()["id"]
    books = [
        client.post(P + f"/projects/{project}/books", json={"title": name}).json()["id"]
        for name in ("Книга A", "Книга B")
    ]
    scenes = [
        client.post(
            P + f"/projects/{project}/books/{book}/scenes", json={"title": "Сцена", "text": "Текст"}
        ).json()["id"]
        for book in books
    ]
    neighbor_scene = client.post(
        P + f"/projects/{project}/books/{books[0]}/scenes",
        json={"title": "Соседняя", "text": "Другой текст"},
    ).json()["id"]
    base = {
        "writer": target(models[0]),
        "extractor": target(models[0]),
        "continuity_reviewer": target(models[0]),
        "style_reviewer": target(models[0]),
    }
    assert (
        client.put(P + "/routing", json={"preset": "custom", "bindings": base}).status_code == 200
    )
    assert (
        client.put(
            P + "/routing",
            json={
                "preset": "custom",
                "project_id": project,
                "bindings": {"continuity_reviewer": target(models[1])},
            },
        ).status_code
        == 200
    )
    assert (
        client.put(
            P + "/routing",
            json={
                "preset": "custom",
                "project_id": project,
                "book_id": books[0],
                "bindings": {"extractor": target(models[2])},
            },
        ).status_code
        == 200
    )
    primary = client.post(
        P + "/jobs",
        json={
            "project_id": project,
            "scene_id": scenes[0],
            "kind": "review",
            "routing_override": {"style_reviewer": target(models[3])},
        },
        headers={"Idempotency-Key": "scope-primary"},
    )
    assert primary.status_code == 202, primary.text
    route = primary.json()["routing_snapshot"]
    assert {
        k: route["bindings"][k]["model"]
        for k in ("writer", "continuity_reviewer", "extractor", "style_reviewer")
    } == {
        "writer": models[0],
        "continuity_reviewer": models[1],
        "extractor": models[2],
        "style_reviewer": models[3],
    }
    assert {
        k: route["sources"][k]
        for k in ("writer", "continuity_reviewer", "extractor", "style_reviewer")
    } == {
        "writer": "workspace",
        "continuity_reviewer": "series",
        "extractor": "book",
        "style_reviewer": "run",
    }
    for scene, expected_extractor in ((neighbor_scene, models[2]), (scenes[1], models[0])):
        result = client.post(
            P + "/jobs",
            json={"project_id": project, "scene_id": scene, "kind": "review"},
            headers={"Idempotency-Key": "scope-" + scene},
        )
        assert result.status_code == 202, result.text
        snapshot = result.json()["routing_snapshot"]
        assert snapshot["bindings"]["extractor"]["model"] == expected_extractor
        assert snapshot["bindings"]["continuity_reviewer"]["model"] == models[1]
        assert snapshot["bindings"]["style_reviewer"]["model"] == models[0]
        assert snapshot["sources"]["style_reviewer"] == "workspace"
    unrelated = client.get(P + "/routing", params={"project_id": other_project}).json()
    assert all(value["model"] == models[0] for value in unrelated["bindings"].values())
    stored = client.get(P + "/jobs/" + primary.json()["id"]).json()["routing_snapshot"]
    assert (
        stored["bindings"]["style_reviewer"]["model"] == models[3]
        and stored["sources"]["style_reviewer"] == "run"
    )


def test_author_rich_document_survives_writer_completion_race(site, monkeypatch):

    from bookfactory.branches import BranchHead, main_branch
    from bookfactory.editor import text_doc
    from bookfactory.literature import Revision, Scene, uid

    client, mailbox, factory = site
    login(client, mailbox)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    book = client.post(P + f"/projects/{project}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(
        P + f"/projects/{project}/books/{book}/scenes", json={"title": "Сцена", "text": "Начало"}
    ).json()
    path = P + f"/projects/{project}/scenes/{scene['id']}"
    original_document = text_doc("Начало", uid())
    original_document["content"][0]["content"][0]["marks"] = [{"type": "italic"}]
    prepared = client.put(
        path,
        json={
            "text": "Начало",
            "document": original_document,
            "expected_revision_id": scene["revision_id"],
        },
    )
    assert prepared.status_code == 200, prepared.text
    original_id = prepared.json()["revision_id"]
    connection_id = uid()
    run_id = uid()
    with factory.begin() as dbs:
        dbs.add(
            providers.Connection(
                id=connection_id,
                provider="openai",
                name="Synthetic",
                secret="fixture",
                generation=1,
                enabled=True,
                status="ready",
            )
        )
        dbs.flush()
        dbs.add(
            providers.Catalog(
                connection_id=connection_id,
                model="fixture-model",
                name="Fixture",
                raw={},
                methods=[],
                input_limit=16000,
                output_limit=1000,
                state="available",
                probes={"responses/stream": {"result": "supported", "generation": 1}},
            )
        )
        dbs.flush()
        snapshot = jobs.scene_context(dbs, project, scene["id"])
        binding = {
            "connection_id": connection_id,
            "model": "fixture-model",
            "family": "responses",
            "fallbacks": [],
        }
        dbs.add(
            jobs.Run(
                id=run_id,
                project_id=project,
                scene_id=scene["id"],
                kind="write",
                request_key="race-test",
                body_hash="x",
                status="queued",
                stage=0,
                source=snapshot,
                routing={"sequence": ["writer"], "bindings": {"writer": binding}},
                instructions="",
                steps=[],
            )
        )
    author_text = "Автор изменил текст."
    author_document = text_doc(author_text, uid())
    author_document["content"][0]["content"][0]["marks"] = [{"type": "bold"}]
    result_holder = {}

    def complete_after_author_edit(
        binding, connection, role, source, instructions, previous, configuration=None, on_delta=None
    ):
        saved = client.put(
            path,
            json={
                "text": author_text,
                "document": author_document,
                "expected_revision_id": original_id,
            },
        )
        assert saved.status_code == 200, saved.text
        result_holder["author_revision"] = saved.json()["revision_id"]
        return {
            "role": "writer",
            "status": "succeeded",
            "output": "Отдельный результат ИИ.",
            "provider": "openai",
            "model": "fixture-model",
            "actual_model": "fixture-model",
        }

    monkeypatch.setattr(jobs, "call", complete_after_author_edit)
    jobs.execute.run(run_id)
    current = client.get(path).json()
    assert (
        current["revision_id"] == result_holder["author_revision"]
        and current["text"] == author_text
    )
    assert current["document"]["content"][0]["content"][0]["marks"] == [{"type": "bold"}]
    history = client.get(path + "/revisions").json()
    variant = next(item for item in history if item["source"] == "ai_variant")
    assert (
        variant["text"] == "Отдельный результат ИИ."
        and variant["parent_id"] == original_id
        and variant["provider"] == "openai"
    )
    assert variant["document"]["content"][0]["content"][0]["text"] == "Отдельный результат ИИ."
    assert next(item for item in history if item["id"] == original_id)["document"]["content"][0][
        "content"
    ][0]["marks"] == [{"type": "italic"}]
    with factory.begin() as dbs:
        obj = dbs.get(Scene, scene["id"])
        head = dbs.get(BranchHead, (main_branch(dbs, project).id, scene["id"]))
        assert obj.revision_id == head.draft_revision_id == result_holder["author_revision"]
        assert dbs.get(Revision, result_holder["author_revision"]).document == current["document"]
        run = dbs.get(jobs.Run, run_id)
        assert (
            run.status == "paused_stale" and run.steps[-1]["variant_revision_id"] == variant["id"]
        )


def test_long_retry_after_waits_in_queue_without_blocking_other_provider(site, monkeypatch):
    from bookfactory import adapters, dispatcher
    from bookfactory.adapters import Result
    from bookfactory.literature import uid

    client, mailbox, factory = site
    login(client, mailbox)
    clock = {"now": 1_800_000_000}
    monkeypatch.setattr(jobs, "now", lambda: clock["now"])
    monkeypatch.setattr(dispatcher, "now", lambda: clock["now"])
    ids = {"openai": uid(), "gemini": uid()}
    with factory.begin() as dbs:
        for provider, cid in ids.items():
            dbs.add(
                providers.Connection(
                    id=cid,
                    provider=provider,
                    name=provider,
                    secret="fixture",
                    generation=1,
                    enabled=True,
                    status="ready",
                )
            )
        dbs.flush()
        for provider, cid in ids.items():
            family = "responses" if provider == "openai" else "interactions"
            dbs.add(
                providers.Catalog(
                    connection_id=cid,
                    model="fixture",
                    name="Fixture",
                    raw={},
                    methods=[],
                    input_limit=16000,
                    output_limit=1000,
                    state="available",
                    probes={f"{family}/text": {"result": "supported", "generation": 1}},
                )
            )
        critic = providers.Connection(id=uid(), provider="deepseek", name="fixture reviewer", secret="fixture", generation=1, enabled=True, status="ready")
        dbs.add(critic)
        dbs.flush()
        dbs.add(providers.Catalog(connection_id=critic.id, model="reviewer", name="fixture", raw={}, methods=[], state="available",
                                  probes={"chatCompletions/structured": {"result": "supported", "generation": 1}}))
    calls = []
    force_limit = {"on": False}

    class Transport:
        def __init__(self, connection):
            self.provider = connection.provider

        def close(self):
            pass

        def count_tokens(self, *args):
            return 10

        def generate(self, model, family, instructions, payload, limit, schema=None, stream=False):
            def send():
                calls.append(self.provider)
                if self.provider == "deepseek":
                    review = {k: {"status": "PASS", "reason": "Соответствует"} for k in ("canon", "source_fidelity", "completeness")}
                    return Result(json.dumps({**review, "findings": []}), model, "response", {})
                if self.provider == "openai" and (force_limit["on"] or calls.count("openai") <= 2):
                    exc = RuntimeError("synthetic 429")
                    exc.status_code = 429
                    exc.response = SimpleNamespace(headers={"retry-after": "120"})
                    raise exc
                return Result("Готовая сводка", model, "response", {})

            return adapters.request_hop(self, send, "fixture_generation")

    monkeypatch.setattr(jobs, "adapter", Transport)
    project = client.post(P + "/projects", json={"title": "Серия"}).json()["id"]
    books = [
        client.post(P + f"/projects/{project}/books", json={"title": provider}).json()["id"]
        for provider in ids
    ]
    scenes = [
        client.post(
            P + f"/projects/{project}/books/{book}/scenes",
            json={"title": "Сцена", "text": "Рукопись"},
        ).json()["id"]
        for book in books
    ]
    for (provider, cid), book in zip(ids.items(), books):
        res = client.put(
            P + "/routing",
            json={
                "project_id": project,
                "book_id": book,
                "preset": "custom",
                "bindings": {"summarizer": {"connection_id": cid, "model": "fixture"},
                             "style_reviewer": {"connection_id": critic.id, "model": "reviewer"}},
            },
        )
        assert res.status_code == 200, res.text
    runs = []
    for scene in scenes:
        response = client.post(
            P + "/jobs",
            json={"project_id": project, "scene_id": scene, "kind": "summarize"},
            headers={"Idempotency-Key": "retry-" + scene},
        )
        assert response.status_code == 202, response.text
        runs.append(response.json()["id"])
    jobs.execute.run(runs[0])
    first = client.get(P + "/jobs/" + runs[0]).json()
    assert first["status"] == "waiting_retry" and first["next_attempt_at"] and calls == ["openai"]
    with factory() as dbs:
        assert dbs.get(jobs.Run, runs[0]).due == clock["now"] + 120
    jobs.execute.run(runs[1])
    assert client.get(P + "/jobs/" + runs[1]).json()["status"] == "queued" and calls == [
        "openai",
        "gemini",
    ]
    jobs.execute.run(runs[1])
    assert client.get(P + "/jobs/" + runs[1]).json()["status"] == "succeeded"
    paused = client.post(P + f"/jobs/{runs[0]}/pause").json()
    assert (
        paused["status"] == "paused_user" and paused["next_attempt_at"] == first["next_attempt_at"]
    )
    resumed = client.post(P + f"/jobs/{runs[0]}/resume").json()
    assert (
        resumed["status"] == "waiting_retry"
        and resumed["next_attempt_at"] == first["next_attempt_at"]
    )
    dispatched = []
    monkeypatch.setattr(dispatcher, "SessionLocal", factory)
    monkeypatch.setattr(
        dispatcher.execute, "apply_async", lambda args, retry=False: dispatched.extend(args)
    )
    clock["now"] += 119
    dispatcher.dispatch()
    assert runs[0] not in dispatched and calls.count("openai") == 1
    clock["now"] += 1
    dispatcher.dispatch()
    assert dispatched == [runs[0]]
    jobs.execute.run(runs[0])
    assert (
        client.get(P + "/jobs/" + runs[0]).json()["status"] == "waiting_retry"
        and calls.count("openai") == 2
    )
    clock["now"] += 120
    dispatcher.dispatch()
    jobs.execute.run(runs[0])
    assert client.get(P + "/jobs/" + runs[0]).json()["status"] == "queued"
    jobs.execute.run(runs[0])
    final = client.get(P + "/jobs/" + runs[0]).json()
    assert final["status"] == "succeeded" and calls.count("openai") == 3
    assert [s["status"] for s in final["steps"]] == ["deferred", "deferred", "succeeded", "succeeded"]
    assert sum(len(s.get("attempts", [])) for s in final["steps"][:3]) == 3
    assert [s["attempts"][0]["attempt"] for s in final["steps"][:3]] == [1, 2, 3]
    force_limit["on"] = True

    def new_waiting(key):
        response = client.post(
            P + "/jobs",
            json={"project_id": project, "scene_id": scenes[0], "kind": "summarize"},
            headers={"Idempotency-Key": key},
        )
        assert response.status_code == 202, response.text
        id = response.json()["id"]
        jobs.execute.run(id)
        assert client.get(P + "/jobs/" + id).json()["status"] == "waiting_retry"
        return id

    exhausted = new_waiting("retry-exhausted")
    clock["now"] += 120
    dispatcher.dispatch()
    jobs.execute.run(exhausted)
    clock["now"] += 120
    dispatcher.dispatch()
    jobs.execute.run(exhausted)
    exhausted_state = client.get(P + "/jobs/" + exhausted).json()
    assert (
        exhausted_state["status"] == "paused_provider"
        and sum(len(s.get("attempts", [])) for s in exhausted_state["steps"]) == 3
    )
    attempts_before = len(calls)
    assert client.post(P + f"/jobs/{exhausted}/resume").status_code == 200
    jobs.execute.run(exhausted)
    assert (
        len(calls) == attempts_before
        and client.get(P + "/jobs/" + exhausted).json()["error"] == "attempt_budget_exhausted"
    )
    assert client.post(P + f"/jobs/{exhausted}/resume").status_code == 409
    cancelled = new_waiting("retry-cancel")
    assert client.post(P + f"/jobs/{cancelled}/cancel").json()["status"] == "cancelled"
    archived = new_waiting("retry-archive")
    assert client.post(P + f"/projects/{project}/archive").status_code == 200
    assert client.get(P + "/jobs/" + archived).json()["status"] == "cancelled"
    dispatched.clear()
    clock["now"] += 120
    dispatcher.dispatch()
    assert cancelled not in dispatched and archived not in dispatched
