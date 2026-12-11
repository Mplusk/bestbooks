"""Synthetic tests for whole-book scaffolding, BookAutopilot orchestration, and sparse-canon LQE."""

from types import SimpleNamespace

from bookfactory import (
    automatic_consensus as consensus_gate,
    book_autopilot,
    campaigns,
    literature,
    lqe_quality,
    providers,
)
from bookfactory.lqe_metrics import KEYS
from test_private_workspace import P, login, site  # noqa: F401


def test_sparse_canon_lqe_allows_incomplete_characters_and_plot_when_enabled():
    text = "Мира вышла на крыльцо и посмотрела на фонарь у ворот."
    coverage = [
        {"criterion": key, "status": "INCOMPLETE" if key in {"characters", "plot"} else "CHECKED",
         "quote": "" if key in {"characters", "plot"} else text,
         "reason": "Нет предыстории в каноне" if key in {"characters", "plot"} else "Внутри сцены всё верно"}
        for key in KEYS
    ]
    output = {
        "spelling": "CLEAR",
        "punctuation": "CLEAR",
        "contradictions": "CLEAR",
        "coverage": coverage,
        "findings": [],
    }
    try:
        lqe_quality.assess(text, output, {})
        raise AssertionError("Default strict mode must reject INCOMPLETE")
    except ValueError:
        pass

    result = lqe_quality.assess(text, output, {"lqe_allow_sparse_canon": True})
    assert result["sparse_canon_criteria"] == ["plot", "characters"]
    assert result["blockers"] == []
    assert result["total"] == 100


def test_auto_consensus_can_ignore_minor_warnings_when_policy_enables_it(monkeypatch):
    monkeypatch.setattr(consensus_gate, "AUTO_CONSENSUS_PROMOTION_AVAILABLE", True)
    monkeypatch.setattr(consensus_gate, "enabled", lambda _: True)
    monkeypatch.setattr(consensus_gate, "_audit_provenance", lambda *_: None)
    monkeypatch.setattr(consensus_gate, "_provider_call", lambda *_: None)

    from bookfactory import qualification
    from bookfactory.fact_span_coverage import METHOD

    monkeypatch.setattr(qualification, "qualifies_for_automatic_acceptance", lambda *_: True)

    revision = SimpleNamespace(id="rev-1", scene_id="s-1", text="Мира открыла дверь.")
    coverage = {
        "story_events": [],
        "extraction_span_coverage": {},
        "not_run": [],
        "blocked_facts": [],
        "triage": {"version": "triage-v1", "hard_blockers": [], "soft_warnings": [{"description": "Повтор слова"}]},
    }
    issues = [{"category": "REPETITION", "severity": "minor", "description": "Повтор слова"}]
    report = SimpleNamespace(id="rep-1", scene_id="s-1", coverage=coverage, issues=issues)
    run = SimpleNamespace(
        id="run-1",
        status="succeeded",
        error=None,
        routing={
            "bindings": {
                "extractor": {"provider": "ollama", "model": "a"},
                "continuity_reviewer": {"provider": "deepseek", "model": "b"},
                "style_reviewer": {"provider": "openai", "model": "c"},
            },
            "extraction_span_method": METHOD,
            "triage_method": "triage-v1",
            "configuration": {"policies": {"values": {"autopilot_ignore_minor_warnings": True}}},
        },
        source={"project_id": "p", "scene_id": "s-1", "scene_revision_id": "rev-1", "branch_id": "b", "text": revision.text},
        steps=[
            {"role": "extractor", "status": "succeeded"},
            {"role": "continuity_reviewer", "status": "succeeded"},
            {"role": "style_reviewer", "status": "succeeded"},
            {"role": "final_validate", "status": "PASS", "output": {"id": "rep-1"}},
        ],
    )

    class DB:
        def scalars(self, stmt):
            entity = stmt.column_descriptions[0]["entity"]
            return SimpleNamespace(all=lambda: [] if entity is literature.Fact else [run])

        def get(self, cls, key):
            if cls is literature.Scene:
                return SimpleNamespace(project_id="p", book_id="book-1", accepted_revision_id=None)
            if cls is literature.Revision:
                return revision
            raise AssertionError(cls)

    audit = SimpleNamespace(
        binding={"provider": "openai"},
        verification_binding={"provider": "deepseek"},
    )
    consensus_gate.require_consensus(
        DB(), "p", "b", audit, ["s-1"], {"s-1": "rev-1"}, {"s-1": report}, {"s-1": []}, {"s-1": []}, lambda f: f.id
    )


def test_scaffold_from_plan_and_whole_book_autopilot_flow(site, monkeypatch):
    client, mailbox, factory = site
    login(client, mailbox)

    project_id = client.post(P + "/projects", json={"title": "Хроники ветра"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Книга первая"}).json()["id"]

    style = client.post(
        P + f"/projects/{project_id}/documents",
        json={"kind": "style", "title": "Стиль", "content": "Ясная динамичная проза."},
    ).json()
    assert client.post(P + f"/projects/{project_id}/documents/{style['id']}/approve").status_code == 200

    # 1. Scaffold chapters, scenes, approved scene plans, scopes, and entities in one call.
    scaffold_resp = client.post(
        P + f"/projects/{project_id}/books/{book_id}/scaffold-plan",
        json={
            "entities": [{"name": "Ключ от башни", "kind": "item", "description": "Старый медный ключ"}],
            "chapters": [
                {
                    "title": "Глава 1. Письмо",
                    "scenes": [
                        {
                            "title": "Утренняя встреча",
                            "plan_text": "Мира получает письмо на станции.",
                            "pov_name": "Мира",
                            "location_name": "Станция",
                        }
                    ],
                },
                {
                    "title": "Глава 2. Башня",
                    "scenes": [
                        {
                            "title": "Закрытая дверь",
                            "plan_text": "Мира находит ключ от башни.",
                            "pov_name": "Мира",
                            "location_name": "Старая башня",
                        }
                    ],
                },
            ],
        },
    )
    assert scaffold_resp.status_code == 201, scaffold_resp.text
    scaffold_data = scaffold_resp.json()
    assert len(scaffold_data["chapters"]) == 2
    entity_names = {e["name"] for e in scaffold_data["created_entities"]}
    assert {"Ключ от башни", "Мира", "Станция", "Старая башня"} <= entity_names

    chapters = client.get(P + f"/projects/{project_id}/books/{book_id}/chapters").json()
    assert len(chapters) == 2

    # 2. Start whole-book autopilot across both chapters with EPUB + TXT auto-export.
    # Avoid touching real provider connections by mocking campaign creation/tick and book audit.
    with factory.begin() as db:
        conn_id = providers.uid()
        db.add(providers.Connection(id=conn_id, provider="openai", name="Mock OpenAI"))
        db.flush()
        db.add(
            providers.Catalog(
                connection_id=conn_id,
                model="mock-writer",
                name="mock-writer",
                raw={},
                methods=["completion"],
                probes={"responses/writer": {"result": "supported", "generation": 1}},
            )
        )

    started = client.post(
        P + f"/projects/{project_id}/books/{book_id}/autopilot",
        headers={"Idempotency-Key": "book-auto-1"},
        json={
            "workflow_mode": "semi_auto",
            "instructions": "Пиши живо и точно по плану.",
            "auto_audit_book": False,
            "auto_export": True,
            "export_formats": ["epub", "txt"],
        },
    )
    assert started.status_code == 202, started.text
    auto_id = started.json()["id"]
    assert started.json()["total_chapters"] == 2
    assert started.json()["status"] == "queued"

    # Idempotency check
    again = client.post(
        P + f"/projects/{project_id}/books/{book_id}/autopilot",
        headers={"Idempotency-Key": "book-auto-1"},
        json={
            "workflow_mode": "semi_auto",
            "instructions": "Пиши живо и точно по плану.",
            "auto_audit_book": False,
            "auto_export": True,
            "export_formats": ["epub", "txt"],
        },
    )
    assert again.status_code == 202 and again.json()["id"] == auto_id

    # Simulate campaign progression across Chapter 1 -> Chapter 2 -> Auto Export.
    monkeypatch.setattr(
        campaigns,
        "create_campaign",
        lambda body, idempotency_key=None, db=None: _create_stub_campaign(db, body, idempotency_key),
    )

    with factory() as db:
        book_autopilot.tick_book_autopilots(db)
        row = db.get(book_autopilot.BookAutopilotRun, auto_id)
        assert row.status == "running" and row.cursor == 0
        camp1 = db.get(campaigns.Campaign, row.current_campaign_id)
        assert camp1.chapter_id == chapters[0]["id"]
        # Pause propagation check
        camp1.status = "paused_review"
        camp1.reason = "Требуется уточнение сцены 1"
        db.commit()

        book_autopilot.tick_book_autopilots(db)
        row = db.get(book_autopilot.BookAutopilotRun, auto_id)
        assert row.status == "paused_review"
        assert "Требуется уточнение" in row.reason

    # Resume autopilot after fixing issue
    monkeypatch.setattr(
        campaigns,
        "campaign_action",
        lambda cid, act, db=None: _resume_stub_campaign(db, cid, act),
    )
    resumed = client.post(P + f"/book-autopilots/{auto_id}/resume")
    assert resumed.status_code == 200 and resumed.json()["status"] == "running"

    with factory() as db:
        row = db.get(book_autopilot.BookAutopilotRun, auto_id)
        camp1 = db.get(campaigns.Campaign, row.current_campaign_id)
        # Complete Chapter 1 and populate chapter scenes text for export
        _fill_scene_text(db, chapters[0]["scene_ids"][0], "Мира стояла на перроне и держала письмо.")
        camp1.status = "accepted"
        db.commit()

        # Tick 1: moves cursor to Chapter 2 and sets status='queued'
        book_autopilot.tick_book_autopilots(db)
        # Tick 2: starts Chapter 2 campaign
        book_autopilot.tick_book_autopilots(db)
        row = db.get(book_autopilot.BookAutopilotRun, auto_id)
        assert row.status == "running" and row.cursor == 1
        camp2 = db.get(campaigns.Campaign, row.current_campaign_id)
        assert camp2.chapter_id == chapters[1]["id"]

        _fill_scene_text(db, chapters[1]["scene_ids"][0], "У башни она достала старый медный ключ.")
        camp2.status = "accepted"
        db.commit()

        # Tick 3: cursor -> 2, queued
        book_autopilot.tick_book_autopilots(db)
        # Tick 4: queued -> exporting
        book_autopilot.tick_book_autopilots(db)
        # Tick 5: exporting -> succeeded + EPUB/TXT stored
        book_autopilot.tick_book_autopilots(db)

    final_state = client.get(P + f"/book-autopilots/{auto_id}").json()
    assert final_state["status"] == "succeeded"
    assert final_state["completed_chapters"] == 2
    assert len(final_state["exported_files"]) == 2
    assert {f["name"].rsplit(".", 1)[-1] for f in final_state["exported_files"]} == {"epub", "txt"}

    # Verify files exist in project file storage
    project_files = client.get(P + f"/projects/{project_id}/files").json()
    assert len(project_files) >= 2


def test_book_autopilot_pause_cancel_and_ai_scaffold_with_mock_adapter(site, monkeypatch):
    client, mailbox, factory = site
    login(client, mailbox)

    project_id = client.post(P + "/projects", json={"title": "AI-планирование"}).json()["id"]
    book_id = client.post(
        P + f"/projects/{project_id}/books",
        json={"title": "Тестовая книга", "description": "История о путешествии по маякам."},
    ).json()["id"]

    style = client.post(
        P + f"/projects/{project_id}/documents",
        json={"kind": "style", "title": "Стиль", "content": "Лаконичная проза."},
    ).json()
    assert client.post(P + f"/projects/{project_id}/documents/{style['id']}/approve").status_code == 200

    plan = client.post(
        P + f"/projects/{project_id}/documents",
        json={"kind": "plan", "title": "План книги", "content": "Глава 1: Маяк у моря. Герой: Лев."},
    ).json()
    assert client.post(P + f"/projects/{project_id}/documents/{plan['id']}/approve").status_code == 200

    with factory.begin() as db:
        conn_id = providers.uid()
        db.add(providers.Connection(id=conn_id, provider="openai", name="Mock OpenAI"))
        db.flush()
        db.add(
            providers.Catalog(
                connection_id=conn_id,
                model="mock-planner",
                name="mock-planner",
                raw={},
                methods=["completion"],
                probes={
                    "responses/text": {"result": "supported", "generation": 1},
                    "responses/structured": {"result": "supported", "generation": 1},
                },
            )
        )
        db.add(
            providers.Profile(
                scope="workspace",
                preset="custom",
                bindings={"planner": {"connection_id": conn_id, "model": "mock-planner", "family": "responses"}},
            )
        )

    class FakePlannerAdapter:
        def generate(self, model, family, prompt, payload, budget, schema=None):
            assert model == "mock-planner"
            assert schema is not None
            return SimpleNamespace(
                text='{"entities":[{"name":"Лев","kind":"character","description":"Смотритель","aliases":[]}],'
                '"chapters":[{"title":"Глава 1. Маяк","scenes":[{"title":"Сигнал в тумане",'
                '"plan_text":"Лев зажигает маяк в шторм.","pov_name":"Лев","location_name":"Маяк"}]}]}'
            )

        def close(self):
            pass

    monkeypatch.setattr(providers, "adapter", lambda _conn: FakePlannerAdapter())

    scaffold = client.post(
        P + f"/projects/{project_id}/books/{book_id}/scaffold-plan",
        json={"plan_document_id": plan["id"], "instructions": "Одна глава для пробы"},
    )
    assert scaffold.status_code == 201, scaffold.text
    assert scaffold.json()["chapters"][0]["title"] == "Глава 1. Маяк"
    assert any(e["name"] == "Лев" for e in scaffold.json()["created_entities"])

    monkeypatch.setattr(
        campaigns,
        "create_campaign",
        lambda body, idempotency_key=None, db=None: _create_stub_campaign(db, body, idempotency_key),
    )

    started = client.post(
        P + f"/projects/{project_id}/books/{book_id}/autopilot",
        json={"workflow_mode": "batch_draft", "auto_audit_book": False, "auto_export": False},
    )
    assert started.status_code == 202
    auto_id = started.json()["id"]

    with factory() as db:
        book_autopilot.tick_book_autopilots(db)
        assert db.get(book_autopilot.BookAutopilotRun, auto_id).status == "running"

    paused = client.post(P + f"/book-autopilots/{auto_id}/pause")
    assert paused.status_code == 200 and paused.json()["status"] == "pause_requested"

    with factory() as db:
        row = db.get(book_autopilot.BookAutopilotRun, auto_id)
        camp = db.get(campaigns.Campaign, row.current_campaign_id)
        camp.status = "paused_user"
        db.commit()
        book_autopilot.tick_book_autopilots(db)
        assert db.get(book_autopilot.BookAutopilotRun, auto_id).status == "paused_user"

    cancelled = client.post(P + f"/book-autopilots/{auto_id}/cancel")
    assert cancelled.status_code == 200 and cancelled.json()["status"] == "cancel_requested"

    with factory() as db:
        row = db.get(book_autopilot.BookAutopilotRun, auto_id)
        camp = db.get(campaigns.Campaign, row.current_campaign_id)
        camp.status = "cancelled"
        db.commit()
        book_autopilot.tick_book_autopilots(db)
        assert db.get(book_autopilot.BookAutopilotRun, auto_id).status == "cancelled"


def _create_stub_campaign(db, body, key):
    obj = campaigns.Campaign(
        id=literature.uid(),
        project_id=body.project_id,
        chapter_id=body.chapter_id,
        branch_id=body.branch_id,
        kind=body.kind,
        scene_ids=body.scene_ids,
        instructions=body.instructions,
        request_key=key,
        body_hash=literature.digest(key),
        config_snapshot={"campaign_workflow_mode": body.workflow_mode},
        status="queued",
    )
    db.add(obj)
    db.commit()
    return {"id": obj.id, "status": obj.status}


def _resume_stub_campaign(db, cid, action):
    camp = db.get(campaigns.Campaign, cid)
    if action == "resume":
        camp.status = "running"
        camp.reason = None
    db.commit()
    return {"id": camp.id, "status": camp.status}


def _fill_scene_text(db, scene_id, text):
    sc = db.get(literature.Scene, scene_id)
    rev = literature.Revision(
        id=literature.uid(),
        scene_id=scene_id,
        parent_id=sc.revision_id,
        text=text,
        sha256=literature.digest(text),
        source="ai",
        provider="openai",
    )
    db.add(rev)
    db.flush()
    sc.revision_id = rev.id
    sc.accepted_revision_id = rev.id


def test_book_autopilot_injects_rolling_chapter_recap_and_entity_roster(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Хроники моста"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Том 1"}).json()["id"]
    scaffold = client.post(
        P + f"/projects/{project_id}/books/{book_id}/scaffold-plan",
        json={
            "entities": [
                {"name": "Мира", "kind": "character", "aliases": ["Мирка"]},
                {"name": "Птичий мост", "kind": "place"},
            ],
            "chapters": [
                {"title": "Глава 1", "scenes": [{"title": "Сцена 1", "plan_text": "Мира находит ключ."}]},
                {"title": "Глава 2", "scenes": [{"title": "Сцена 2", "plan_text": "Мира открывает башню."}]},
            ],
        },
    )
    assert scaffold.status_code == 201
    ch1, ch2 = scaffold.json()["chapters"]

    with factory() as db:
        _fill_scene_text(db, ch1["scenes"][0]["scene_id"], "Мира подобрала медный ключ у парапета Птичьего моста.")
        run = book_autopilot.BookAutopilotRun(
            id=literature.uid(),
            project_id=project_id,
            book_id=book_id,
            request_key="recap-test",
            body_hash=literature.digest("recap-test"),
            status="queued",
            workflow_mode="semi_auto",
            chapter_ids=[ch1["chapter_id"], ch2["chapter_id"]],
            cursor=1,
            instructions="Сохраняй плотный ритм.",
            config_snapshot={},
        )
        db.add(run)
        db.commit()
        instructions = book_autopilot._build_chapter_autopilot_instructions(db, run)

    assert "Сохраняй плотный ритм." in instructions
    assert "Контекст предыдущих глав" in instructions
    assert "Глава «Глава 1»" in instructions
    assert "медный ключ" in instructions
    assert "Мира (character)" in instructions
    assert "Птичий мост (place)" in instructions
    assert len(instructions) <= 7800


def test_chapter_pending_scenes_selects_review_for_non_empty_unaccepted_drafts(site):
    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Черновик"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Том 1"}).json()["id"]
    scaffold = client.post(
        P + f"/projects/{project_id}/books/{book_id}/scaffold-plan",
        json={
            "chapters": [
                {
                    "title": "Глава 1",
                    "scenes": [
                        {"title": "Сцена 1", "plan_text": "Первая сцена."},
                        {"title": "Сцена 2", "plan_text": "Вторая сцена."},
                    ],
                },
            ],
        },
    )
    ch1 = scaffold.json()["chapters"][0]
    s1, s2 = ch1["scenes"][0]["scene_id"], ch1["scenes"][1]["scene_id"]
    with factory() as db:
        sc1 = db.get(literature.Scene, s1)
        rev = literature.Revision(
            id=literature.uid(),
            scene_id=s1,
            parent_id=sc1.revision_id,
            text="Уже написанный, но не принятый черновик.",
            sha256=literature.digest("Уже написанный, но не принятый черновик."),
            source="human",
        )
        db.add(rev)
        db.flush()
        sc1.revision_id = rev.id
        db.commit()

        batch, kind = book_autopilot._chapter_pending_scenes(db, project_id, ch1["chapter_id"], "semi_auto")
        assert batch == [s1] and kind == "review"

        sc1.accepted_revision_id = rev.id
        db.commit()
        batch2, kind2 = book_autopilot._chapter_pending_scenes(db, project_id, ch1["chapter_id"], "semi_auto")
        assert batch2 == [s2] and kind2 == "write"


def test_book_autopilot_tick_isolates_source_guard_db_error(site, monkeypatch):
    from sqlalchemy.exc import DBAPIError

    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Защита барьера"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Том 1"}).json()["id"]
    style = client.post(
        P + f"/projects/{project_id}/documents",
        json={"kind": "style", "title": "Стиль", "content": "Ясный стиль."},
    ).json()
    assert client.post(P + f"/projects/{project_id}/documents/{style['id']}/approve").status_code == 200
    assert (
        client.post(
            P + f"/projects/{project_id}/books/{book_id}/scaffold-plan",
            json={"chapters": [{"title": "Глава 1", "scenes": [{"title": "Сцена 1", "plan_text": "План."}]}]},
        ).status_code
        == 201
    )

    started = client.post(
        P + f"/projects/{project_id}/books/{book_id}/autopilot",
        json={"workflow_mode": "semi_auto", "auto_audit_book": False, "auto_export": False},
    )
    assert started.status_code == 202
    auto_id = started.json()["id"]

    class FakeGuardError(Exception):
        sqlstate = "55000"

    def _raise_guard(*_args, **_kwargs):
        raise DBAPIError("INSERT INTO literature_branches ...", {}, FakeGuardError("Semantic source guard active"))

    monkeypatch.setattr(book_autopilot.branches, "create_branch", _raise_guard)
    with factory() as db:
        book_autopilot.tick_book_autopilots(db)
        row = db.get(book_autopilot.BookAutopilotRun, auto_id)
        assert row.status == "paused_provider"
        assert "Подтвердите остановку" in (row.reason or "") or "подтвердите остановку" in (row.reason or "")


def test_book_autopilot_start_rejects_when_specialist_source_fence_open(site):
    from bookfactory import jobs
    from bookfactory.specialist_source_guard import SpecialistSourceFence

    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Открытый барьер"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Том 1"}).json()["id"]
    style = client.post(
        P + f"/projects/{project_id}/documents",
        json={"kind": "style", "title": "Стиль", "content": "Ясный стиль."},
    ).json()
    assert client.post(P + f"/projects/{project_id}/documents/{style['id']}/approve").status_code == 200
    scaffold = client.post(
        P + f"/projects/{project_id}/books/{book_id}/scaffold-plan",
        json={"chapters": [{"title": "Глава 1", "scenes": [{"title": "Сцена 1", "plan_text": "План."}]}]},
    )
    assert scaffold.status_code == 201
    scene_id = scaffold.json()["chapters"][0]["scenes"][0]["scene_id"]

    with factory.begin() as db:
        run_id = literature.uid()
        db.add(
            jobs.Run(
                id=run_id,
                project_id=project_id,
                scene_id=scene_id,
                kind="write",
                request_key="fence-test",
                body_hash="0" * 64,
                status="unknown_remote_outcome",
                source={},
                routing={},
                steps=[],
            )
        )
        db.flush()
        db.add(
            SpecialistSourceFence(
                id=literature.uid(),
                project_id=project_id,
                run_id=run_id,
                fence=1,
                wire_id=literature.uid(),
                wire_hash="0" * 64,
                status="unknown_remote_outcome",
            )
        )

    blocked = client.post(
        P + f"/projects/{project_id}/books/{book_id}/autopilot",
        json={"workflow_mode": "semi_auto", "auto_audit_book": False, "auto_export": False},
    )
    assert blocked.status_code == 409
    assert "неизвестным исходом" in blocked.json()["detail"]


def test_branch_pipeline_rejects_overlapping_style_reviewer_and_literary_critic(site, monkeypatch):
    import pytest
    from fastapi import HTTPException
    from bookfactory import jobs, scene_pipeline_intent

    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Независимость критика"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Том 1"}).json()["id"]
    style = client.post(
        P + f"/projects/{project_id}/documents",
        json={"kind": "style", "title": "Стиль", "content": "Ясный стиль."},
    ).json()
    assert client.post(P + f"/projects/{project_id}/documents/{style['id']}/approve").status_code == 200
    scaffold = client.post(
        P + f"/projects/{project_id}/books/{book_id}/scaffold-plan",
        json={"chapters": [{"title": "Глава 1", "scenes": [{"title": "Сцена 1", "plan_text": "План."}]}]},
    )
    assert scaffold.status_code == 201
    scene_id = scaffold.json()["chapters"][0]["scenes"][0]["scene_id"]
    branch = client.post(P + f"/projects/{project_id}/branches", json={"title": "Ветка"}).json()

    with factory.begin() as db:
        conn_id = providers.uid()
        db.add(providers.Connection(id=conn_id, provider="ollama", name="Mock Ollama"))
        db.flush()
        for model in ("glm-5.4", "glm-5.3", "deepseek-v4-pro", "kimi-k3.1-pro"):
            db.add(
                providers.Catalog(
                    connection_id=conn_id,
                    model=model,
                    name=model,
                    raw={},
                    methods=["completion"],
                    probes={
                        "chatCompletions/text": {"result": "supported", "generation": 1},
                        "chatCompletions/stream": {"result": "supported", "generation": 1},
                        "chatCompletions/structured": {"result": "supported", "generation": 1},
                        "resolved/chatCompletions": model,
                    },
                )
            )
        db.add(
            providers.Profile(
                scope="workspace",
                preset="custom",
                bindings={
                    "writer": {"connection_id": conn_id, "model": "glm-5.4", "family": "chatCompletions"},
                    "editor": {"connection_id": conn_id, "model": "glm-5.4", "family": "chatCompletions"},
                    "extractor": {"connection_id": conn_id, "model": "kimi-k3.1-pro", "family": "chatCompletions"},
                    "continuity_reviewer": {"connection_id": conn_id, "model": "deepseek-v4-pro", "family": "chatCompletions"},
                    "style_reviewer": {"connection_id": conn_id, "model": "glm-5.3", "family": "chatCompletions"},
                    "literary_critic": {"connection_id": conn_id, "model": "glm-5.3", "family": "chatCompletions"},
                },
            )
        )

    from bookfactory import (
        scene_branch_contract,
        scene_stage_evidence,
        scene_writer_provenance,
        specialist_source_guard,
    )

    monkeypatch.setattr(scene_branch_contract, "ENABLED", True)
    monkeypatch.setattr(scene_stage_evidence, "ENABLED", True)
    monkeypatch.setattr(scene_writer_provenance, "ENABLED", True)
    monkeypatch.setattr(specialist_source_guard, "installed", lambda *_a, **_kw: True)
    with factory() as db:
        with pytest.raises(HTTPException) as exc:
            jobs.start(
                db,
                jobs.TaskInput(
                    project_id=project_id,
                    scene_id=scene_id,
                    kind="write",
                    branch_id=branch["id"],
                    scene_pipeline=scene_pipeline_intent.METHOD,
                ),
            )
        assert exc.value.status_code == 409
        assert "Для проверки стиля и литературной оценки назначьте разные модели" in str(exc.value.detail)


def test_lqe_autopilot_minor_warnings_allows_single_medium_on_95_criterion_and_blocks_high_or_double_medium():
    text = "Мира вышла на мост, заметила жёлтую тесёмку у перил и запомнила низкую ступень."
    coverage = [
        {"criterion": key, "status": "CHECKED", "quote": text, "reason": "Оценено"}
        for key in KEYS
    ]
    single_medium = {
        "spelling": "CLEAR",
        "punctuation": "CLEAR",
        "contradictions": "CLEAR",
        "coverage": coverage,
        "findings": [
            {
                "criterion": "plot",
                "severity": "MEDIUM",
                "quote": "заметила жёлтую тесёмку у перил",
                "explanation": "Можно чуть усилить акцент на мотиве находки.",
                "recommendation": "Добавить короткую реплику или внутренний отклик.",
            }
        ],
    }
    strict_res = lqe_quality.assess(text, single_medium, {})
    assert strict_res["scores"]["plot"] == 93
    assert "plot" in strict_res["blockers"]

    auto_res = lqe_quality.assess(text, single_medium, {"autopilot_ignore_minor_warnings": True})
    assert auto_res["scores"]["plot"] == 93
    assert auto_res["blockers"] == []

    # Two MEDIUM remarks on plot (86 < 90) or any HIGH defect must still block even in autopilot.
    double_medium = {
        **single_medium,
        "findings": [
            single_medium["findings"][0],
            {
                "criterion": "plot",
                "severity": "MEDIUM",
                "quote": "запомнила низкую ступень",
                "explanation": "Второй нюанс мотивации.",
                "recommendation": "Уточнить, зачем Мире нужна отметка.",
            },
        ],
    }
    double_res = lqe_quality.assess(text, double_medium, {"autopilot_ignore_minor_warnings": True})
    assert double_res["scores"]["plot"] == 86
    assert "plot" in double_res["blockers"]

    high_defect = {
        **single_medium,
        "findings": [{**single_medium["findings"][0], "severity": "HIGH"}],
    }
    high_res = lqe_quality.assess(text, high_defect, {"autopilot_ignore_minor_warnings": True})
    assert any(b.startswith("HIGH:plot:") for b in high_res["blockers"])

    # Minor punctuation ISSUES with zero HIGH/CRITICAL and CLEAR contradictions
    # passes under autopilot_ignore_minor_warnings, while contradictions=ISSUES always blocks.
    minor_punct = {**single_medium, "punctuation": "ISSUES"}
    assert "punctuation" in lqe_quality.assess(text, minor_punct, {})["blockers"]
    assert lqe_quality.assess(text, minor_punct, {"autopilot_ignore_minor_warnings": True})["blockers"] == []

    contradiction_fail = {**single_medium, "contradictions": "ISSUES"}
    assert "contradictions" in lqe_quality.assess(
        text, contradiction_fail, {"autopilot_ignore_minor_warnings": True}
    )["blockers"]


def test_lqe_edits_targets_include_medium_findings_that_block_criterion_threshold():
    from bookfactory import lqe_edits

    run = SimpleNamespace(
        source={"scene_revision_id": "rev-1"},
        steps=[
            {
                "role": "quality_verifier",
                "status": "succeeded",
                "revision_id": "rev-1",
                "verification_quality": {
                    "blockers": ["plot"],
                    "evidence": [
                        {
                            "criterion": "plot",
                            "severity": "MEDIUM",
                            "quote": "заметила жёлтую тесёмку",
                            "explanation": "Нужен акцент на мотиве.",
                            "recommendation": "Уточнить реакцию героини.",
                        },
                        {
                            "criterion": "narrative",
                            "severity": "MEDIUM",
                            "quote": "вышла на мост",
                            "explanation": "Мелкий нюанс темпа.",
                            "recommendation": "Оставить без правки.",
                        },
                    ],
                },
            }
        ],
    )
    items = lqe_edits.targets(run)
    assert len(items) == 1
    assert items[0]["category"] == "plot"
    assert items[0]["quote"] == "заметила жёлтую тесёмку"

    branch_run = SimpleNamespace(
        routing={"scene_branch_pipeline": "scene-branch-pipeline-v1"},
        source=run.source,
        steps=run.steps,
    )
    assert lqe_edits.targets(branch_run) == []


def test_sparse_autopilot_final_validate_defers_open_world_proposals_and_blocks_real_conflicts(site, monkeypatch):
    from sqlalchemy import select
    from bookfactory import fact_span_coverage, jobs, review_triage, semantic, story_event_review

    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Автопилот канон"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Том 1"}).json()["id"]
    style = client.post(
        P + f"/projects/{project_id}/documents",
        json={"kind": "style", "title": "Стиль", "content": "Ясная проза."},
    ).json()
    assert client.post(P + f"/projects/{project_id}/documents/{style['id']}/approve").status_code == 200
    scaffold = client.post(
        P + f"/projects/{project_id}/books/{book_id}/scaffold-plan",
        json={
            "entities": [
                {"name": "Мира", "kind": "character"},
                {"name": "Птичий мост", "kind": "place"},
                {"name": "жёлтая тесёмка", "kind": "item"},
            ],
            "chapters": [
                {
                    "title": "Глава 1",
                    "scenes": [
                        {
                            "title": "Сцена 1",
                            "plan_text": "Мира снимает жёлтую тесёмку на Птичьем мосту.",
                            "pov_name": "Мира",
                            "location_name": "Птичий мост",
                        }
                    ],
                }
            ],
        },
    )
    assert scaffold.status_code == 201
    scene_id = scaffold.json()["chapters"][0]["scenes"][0]["scene_id"]
    text = (
        "Вечерний ветер гулял по доскам. "
        "Мира сняла жёлтую тесёмку с перил Птичьего моста. "
        "Она сразу поняла, зачем здесь оставили знак."
    )
    with factory.begin() as db:
        sc = db.get(literature.Scene, scene_id)
        rev = literature.Revision(
            id=literature.uid(),
            scene_id=scene_id,
            parent_id=sc.revision_id,
            text=text,
            sha256=literature.digest(text),
            source="ai",
            provider="ollama",
        )
        db.add(rev)
        db.flush()
        sc.revision_id = rev.id
        entities = db.scalars(select(semantic.Entity).where(semantic.Entity.project_id == project_id)).all()
        world_snapshot = {
            "entities": [
                {"id": e.id, "project_id": e.project_id, "kind": e.kind, "name": e.name, "aliases": e.aliases or []}
                for e in entities
            ],
            "events": [],
            "assertion_time_anchors": [],
        }
        source = {
            "project_id": project_id,
            "scene_id": scene_id,
            "scene_revision_id": rev.id,
            "text": text,
            "plan": {"id": "p"},
            "style": {"id": "s"},
            "minor_details": "allow_after_review",
            "canon": [],
            "world": {
                "frame": {"at": 0, "reading_order": 0, "layer": "reality", "calendar_id": "story"},
                "source_hash": literature.manifest_hash(world_snapshot),
            },
        }
        q_story = "Мира сняла жёлтую тесёмку с перил Птичьего моста."
        q_unclass = "Вечерний ветер гулял по доскам."
        q_knows = "Она сразу поняла, зачем здесь оставили знак."
        raw_facts = [
            {
                "subject": "Мира",
                "predicate": story_event_review.PREDICATE,
                "value": "Мира сняла жёлтую тесёмку",
                "quote": q_story,
                "modality": "narrated_observation",
                "holder": None,
                "basis_event_id": None,
            },
            {
                "subject": "ветер",
                "predicate": "unclassified",
                "value": "Ветер гулял по доскам",
                "quote": q_unclass,
                "modality": "narrated_observation",
                "holder": None,
                "basis_event_id": None,
            },
            {
                "subject": "Мира",
                "predicate": "knows",
                "value": "зачем оставили знак",
                "quote": q_knows,
                "modality": "narrated_observation",
                "holder": "Мира",
                "basis_event_id": None,
            },
            {
                "subject": "Мира",
                "predicate": "location",
                "value": "у перил Птичьего моста",
                "quote": q_story,
                "modality": "narrated_observation",
                "holder": None,
                "basis_event_id": None,
            },
            {
                "subject": "Мира",
                "predicate": story_event_review.PREDICATE,
                "value": "Мира оглядела доски моста",
                "quote": q_unclass,
                "modality": "narrated_observation",
                "holder": None,
                "basis_event_id": None,
            },
            {
                "subject": "Мира",
                "predicate": "scene_occurrence",
                "value": "Показалось, что тесёмка шевельнулась",
                "quote": q_knows,
                "modality": "character_belief",
                "holder": "Мира",
                "basis_event_id": None,
            },
            {
                "subject": "Мира",
                "predicate": "scene_occurrence",
                "value": "Мира сняла жёлтую тесёмку",
                "quote": q_story,
                "modality": "narrated_observation",
                "holder": None,
                "basis_event_id": None,
            },
        ]
        fact_ids = []
        for rf in raw_facts:
            start = text.index(rf["quote"])
            row = literature.Fact(
                id=literature.uid(),
                project_id=project_id,
                subject=rf["subject"],
                predicate=rf["predicate"],
                value=rf["value"],
                source_type="model_extraction",
                status="proposal",
                source_revision_id=rev.id,
                quote=rf["quote"],
                quote_sha256=literature.digest(rf["quote"]),
                start_offset=start,
                end_offset=start + len(rf["quote"]),
                modality=rf["modality"],
                holder=rf["holder"],
                basis_event_id=rf["basis_event_id"],
            )
            db.add(row)
            fact_ids.append(row.id)
        db.flush()

        digest_hash = literature.manifest_hash(source)
        span_manifest = fact_span_coverage.manifest(text)
        span_ids = [chunk["id"] for chunk in fact_span_coverage.spans(text)]
        story_assess = [
            {
                "subject": "Мира",
                "quote": q_story,
                "value": "Мира сняла жёлтую тесёмку",
                "status": "PASS",
                "actor_reason": "Мира",
                "event_reason": "Сняла тесёмку",
                "consequence_reason": "Локальное действие",
            }
        ]
        run_id = literature.uid()
        routing_base = {
            "bindings": {
                "extractor": {"provider": "openai", "model": "gpt-6.2-sol"},
                "continuity_reviewer": {"provider": "ollama", "model": "deepseek-v4.1-flash"},
                "style_reviewer": {"provider": "ollama", "model": "glm-5.3"},
            },
            "story_event_world_snapshot": world_snapshot,
            "extraction_span_method": fact_span_coverage.METHOD,
            "triage_method": review_triage.METHOD,
            "configuration": {
                "policies": {
                    "values": {
                        "mode": "autopilot",
                        "lqe_allow_sparse_canon": True,
                        "autopilot_ignore_minor_warnings": True,
                    }
                }
            },
        }
        run = SimpleNamespace(id=run_id, project_id=project_id, scene_id=scene_id, source=source, routing=routing_base)
        steps = [
            {
                "role": "extractor",
                "status": "succeeded",
                "provider": "openai",
                "model": "gpt-6.2-sol",
                "actual_model": "gpt-6.2-sol",
                "transport": "provider",
                "target_revision_id": rev.id,
                "source_manifest_hash": digest_hash,
                "output": {"facts": raw_facts},
                "extraction": {"ids": fact_ids, "rejected": []},
            },
            {
                "role": "continuity_reviewer",
                "status": "succeeded",
                "provider": "ollama",
                "model": "deepseek-v4.1-flash",
                "actual_model": "deepseek-v4.1-flash",
                "transport": "provider",
                "target_revision_id": rev.id,
                "source_manifest_hash": digest_hash,
                "extraction_span_method": fact_span_coverage.METHOD,
                "extraction_span_manifest": span_manifest,
                "output": {
                    "findings": [],
                    "plan_compliance": {"status": "PASS", "reason": "Ок", "quote": q_story},
                    "extraction_coverage": {"status": "PASS", "reason": "Ок"},
                    "story_event_assessments": story_assess,
                    "occurrence_assessments": [
                        {
                            "subject": "Мира",
                            "quote": q_story,
                            "status": "FAIL",
                            "reason": "Уже извлечено как story_event.",
                        }
                    ],
                    "extraction_span_assessments": [
                        {"span_id": sid, "status": "COVERED", "extracted_quotes": [q_story], "omissions": [], "reason": "Ок"}
                        for sid in span_ids
                    ],
                },
            },
            {
                "role": "style_reviewer",
                "status": "succeeded",
                "provider": "ollama",
                "model": "glm-5.3",
                "actual_model": "glm-5.3",
                "transport": "provider",
                "target_revision_id": rev.id,
                "source_manifest_hash": digest_hash,
                "extraction_span_method": fact_span_coverage.METHOD,
                "extraction_span_manifest": span_manifest,
                "output": {
                    "findings": [
                        {
                            "severity": "minor",
                            "category": "clarity",
                            "quote": q_unclass,
                            "description": "Можно короче.",
                        }
                    ],
                    "story_event_assessments": story_assess,
                    "occurrence_assessments": [
                        {
                            "subject": "Мира",
                            "quote": q_story,
                            "status": "FAIL",
                            "reason": "Уже извлечено как story_event.",
                        }
                    ],
                    "extraction_span_assessments": [
                        {
                            "span_id": sid,
                            "status": "MISSING",
                            "extracted_quotes": [],
                            "omissions": [
                                {"quote": q_unclass, "description": "Помечено unclassified", "suggestion": "Уточнить тип"}
                            ],
                            "reason": "unclassified",
                        }
                        for sid in span_ids
                    ],
                },
            },
        ]
        monkeypatch.setattr(jobs, "scene_context", lambda *_a, **_kw: source)
        monkeypatch.setattr(literature, "independent_scene_review", lambda *_a, **_kw: True)

        # In sparse autopilot mode: PASS, only verified story_event enters canon_fact_ids,
        # while unclassified/knows/location proposals stay deferred as status="proposal".
        auto_report = literature.final_validate(db, project_id, scene_id, rev.id, source, steps, run=run)
        assert auto_report["status"] == "PASS"
        assert auto_report["coverage"]["canon_fact_ids"] == [fact_ids[0]]
        assert auto_report["coverage"]["sparse_autopilot_proposals"] is True
        assert len(auto_report["coverage"]["deferred_proposals"]) >= 4
        assert auto_report["coverage"]["deferred_span_notes"]
        assert len(auto_report["coverage"]["story_events"]) == 1

        # In strict default mode: still rejects unclassified / knows / omissions / unassessed story_event fail-closed.
        strict_run = SimpleNamespace(
            id=run_id,
            project_id=project_id,
            scene_id=scene_id,
            source=source,
            routing={**routing_base, "configuration": {"policies": {"values": {"mode": "assisted"}}}},
        )
        strict_report = literature.final_validate(db, project_id, scene_id, rev.id, source, steps, run=strict_run)
        assert strict_report["status"] in {"FAIL", "INCONCLUSIVE"}
        assert "ambiguous_or_unknown_entity" in strict_report["coverage"]["not_run"]
        assert "continuity_reviewer_story_event_coverage" in strict_report["coverage"]["not_run"]
        assert "continuity_reviewer_occurrence_coverage" in strict_report["coverage"]["not_run"]
        assert "occurrence_scope" in strict_report["coverage"]["not_run"]

        # Real major contradiction MUST still FAIL even in sparse autopilot mode.
        conflict_steps = [
            steps[0],
            {
                **steps[1],
                "output": {
                    **steps[1]["output"],
                    "findings": [
                        {
                            "severity": "major",
                            "category": "continuity",
                            "quote": q_story,
                            "description": "Прямое противоречие канону.",
                        }
                    ],
                },
            },
            steps[2],
        ]
        conflict_report = literature.final_validate(db, project_id, scene_id, rev.id, source, conflict_steps, run=run)
        assert conflict_report["status"] == "FAIL"

        # Verify require_current_scene_review_method accepts verified sparse_autopilot
        # deferred_span_notes and rejects tampering or strict-mode bypass.
        import pytest
        from fastapi import HTTPException
        from fastapi.encoders import jsonable_encoder

        encoded_report = jsonable_encoder(auto_report)
        persisted_run = jobs.Run(
            id=run_id,
            project_id=project_id,
            scene_id=scene_id,
            kind="write",
            request_key="sparse-verify-run",
            body_hash="0" * 64,
            status="succeeded",
            source=source,
            routing=routing_base,
            steps=[*steps, {"role": "final_validate", "status": "PASS", "output": encoded_report}],
        )
        db.add(persisted_run)
        db.flush()
        validation_row = db.get(literature.Validation, auto_report["id"])
        literature.require_current_scene_review_method(db, project_id, scene_id, validation_row)

        # Tampering with deferred_span_notes must still fail closed with 409.
        tampered = literature.Validation(
            id=literature.uid(),
            project_id=project_id,
            scene_id=scene_id,
            revision_id=rev.id,
            status="PASS",
            coverage={**validation_row.coverage, "deferred_span_notes": []},
            issues=validation_row.issues,
        )
        db.add(tampered)
        persisted_run.steps = [
            *steps,
            {"role": "final_validate", "status": "PASS", "output": {**encoded_report, "id": tampered.id, "coverage": tampered.coverage}},
        ]
        db.flush()
        with pytest.raises(HTTPException) as exc_info:
            literature.require_current_scene_review_method(db, project_id, scene_id, tampered)
        assert exc_info.value.status_code == 409


def test_superseded_invalid_quote_retry_passes_qualification_and_provider_verification(site, monkeypatch):
    import copy
    from types import SimpleNamespace
    from bookfactory import campaigns, qualification, scene_pipeline_preflight as local

    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Ретрай цитат"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Книга"}).json()["id"]
    scene = client.post(
        P + f"/projects/{project_id}/books/{book_id}/scenes",
        json={"title": "Сцена", "text": "Мира сняла тесёмку с перил."},
    ).json()
    source = {
        "project_id": project_id,
        "scene_id": scene["id"],
        "scene_revision_id": scene["revision_id"],
        "text": scene["text"],
        "protected": [],
    }
    sequence = [
        "writer",
        "scene_local_preflight",
        "extractor",
        "continuity_reviewer",
        "style_reviewer",
        "quality",
        "quality_verifier",
    ]
    routes = {
        "writer": {"provider": "ollama", "model": "glm-5.4", "resolved": "glm-5.4"},
        "extractor": {"provider": "openai", "model": "gpt-6.2-sol", "resolved": "gpt-6.2-sol"},
        "continuity_reviewer": {"provider": "ollama", "model": "deepseek-v4.1-flash", "resolved": "deepseek-v4.1-flash"},
        "style_reviewer": {"provider": "ollama", "model": "glm-5.3", "resolved": "glm-5.3"},
        "literary_critic": {"provider": "ollama", "model": "kimi-k3.1-pro", "resolved": "kimi-k3.1-pro"},
    }
    config = {"bindings": routes}
    bindings = {role: {"provider": route["provider"], "model": route["model"], "resolved_model": route["resolved"]} for role, route in routes.items()}
    steps = [
        {"role": "writer", "stage_index": 0, "status": "succeeded", "provider": "ollama", "model": "glm-5.4", "actual_model": "glm-5.4", "transport": "provider"},
        local.build(source, project_id, scene["id"], 1),
        {"role": "extractor", "stage_index": 2, "status": "succeeded", "provider": "openai", "model": "gpt-6.2-sol", "actual_model": "gpt-6.2-sol", "transport": "provider"},
        {"role": "continuity_reviewer", "stage_index": 3, "status": "succeeded", "provider": "ollama", "model": "deepseek-v4.1-flash", "actual_model": "deepseek-v4.1-flash", "transport": "provider"},
        {"role": "style_reviewer", "stage_index": 4, "status": "succeeded", "provider": "ollama", "model": "glm-5.3", "actual_model": "glm-5.3", "transport": "provider"},
        {"role": "quality", "reviewer_role": "literary_critic", "stage_index": 5, "status": "succeeded", "provider": "ollama", "model": "kimi-k3.1-pro", "actual_model": "kimi-k3.1-pro", "transport": "provider"},
        {"role": "quality_verifier", "stage_index": 6, "status": "invalid_quote", "provider": "ollama", "model": "deepseek-v4.1-flash", "actual_model": "deepseek-v4.1-flash", "transport": "provider"},
        {"role": "quality_verifier", "stage_index": 6, "status": "succeeded", "provider": "ollama", "model": "deepseek-v4.1-flash", "actual_model": "deepseek-v4.1-flash", "transport": "provider"},
        {"role": "final_validate", "status": "PASS"},
    ]
    run = SimpleNamespace(
        id="synthetic-quote-retry-run",
        status="succeeded",
        project_id=project_id,
        scene_id=scene["id"],
        source=source,
        routing={
            "qualification_hash": qualification.manifest_hash(config),
            "sequence": sequence,
            "bindings": bindings,
            "quality_verifier_role": "continuity_reviewer",
        },
        steps=steps,
    )
    monkeypatch.setattr(qualification, "configuration", lambda *_: config)
    monkeypatch.setattr(qualification, "current", lambda *_: {"status": "qualified"})

    with factory() as db:
        assert campaigns.provider_steps_verified(run, db)
        assert qualification.qualifies_for_automatic_acceptance(db, run, book_id)

        # Without a succeeding retry on the same stage_index, invalid_quote must fail closed.
        unretried = copy.deepcopy(run)
        unretried.steps.pop(7)
        assert not campaigns.provider_steps_verified(unretried, db)
        assert not qualification.qualifies_for_automatic_acceptance(db, unretried, book_id)

        # Two invalid_quote attempts or a test-transport attempt must fail closed.
        test_transport = copy.deepcopy(run)
        test_transport.steps[6]["transport"] = "test"
        assert not campaigns.provider_steps_verified(test_transport, db)
        assert not qualification.qualifies_for_automatic_acceptance(db, test_transport, book_id)


def test_branch_chapter_audit_uses_workspace_review_output_limit(site, monkeypatch):
    from types import SimpleNamespace
    from bookfactory import chapter_audits

    client, mailbox, factory = site
    login(client, mailbox)
    limits_resp = client.put(
        P + "/settings/technical-limits",
        json={"context_tokens": 128000, "writer_output": 128000, "review_output": 64000, "max_scenes": 20, "call_concurrency": 2, "network_attempts": 3},
    )
    assert limits_resp.status_code == 200, limits_resp.text

    captured = {}

    class FakeAdapter:
        def count_tokens(self, _model, _material):
            return 500

        def generate(self, _model, _family, _system, _payload, output_limit, _schema):
            captured["output_limit"] = output_limit
            return SimpleNamespace(
                text=(
                    '{"summary":"Ок","findings":[],'
                    '"continuity":{"status":"PASS","reason":"Ок"},'
                    '"repetition":{"status":"PASS","reason":"Ок"},'
                    '"pace":{"status":"PASS","reason":"Ок"},'
                    '"reveals":{"status":"PASS","reason":"Ок"},'
                    '"final_states":{"status":"PASS","reason":"Ок"},'
                    '"plan_compliance":{"status":"PASS","reason":"Ок"},'
                    '"intention_coverage":[]}'
                ),
                model="kimi-k3.1-pro",
                response_id="resp-1",
            )

        def close(self):
            pass

    work = {
        "id": "audit-1",
        "binding": {"provider": "ollama", "model": "kimi-k3.1-pro", "family": "chatCompletions", "input_limit": 128000, "catalog_output_limit": 128000},
        "manifest": {"project_id": "p1", "scenes": [{"revision_id": "r1", "text": "Тест."}]},
        "fence": 1,
        "automatic_campaign_id": None,
        "retry_instruction": "",
        "segments": None,
    }

    monkeypatch.setattr(chapter_audits, "claim", lambda _db, _id: work)
    monkeypatch.setattr(
        chapter_audits,
        "get_binding",
        lambda _db, _b: (SimpleNamespace(provider="ollama"), SimpleNamespace(input_limit=128000, output_limit=128000), "chatCompletions"),
    )
    monkeypatch.setattr(chapter_audits, "adapter", lambda _c: FakeAdapter())
    monkeypatch.setattr(chapter_audits, "complete", lambda *_a, **_kw: None)
    monkeypatch.setattr(chapter_audits, "SessionLocal", factory)
    monkeypatch.setattr(chapter_audits, "heartbeat", lambda *_a, **_kw: __import__("contextlib").nullcontext())

    chapter_audits.audit_chapter.run("audit-1")
    assert captured["output_limit"] == 64000


def test_semi_auto_branch_autopilot_auto_repairs_quality_blocked_draft_within_budget(site, monkeypatch):
    from bookfactory import branches, campaigns, jobs, literature

    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Автоповтор ветки"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Книга"}).json()["id"]
    chapter = client.post(P + f"/projects/{project_id}/books/{book_id}/chapters", json={"title": "Глава 1"}).json()
    scene = client.post(P + f"/projects/{project_id}/books/{book_id}/scenes", json={"title": "Сцена 1", "text": ""}).json()
    branch = client.post(P + f"/projects/{project_id}/branches", json={"title": "Ветка"}).json()

    with factory.begin() as db:
        head = db.get(branches.BranchHead, (branch["id"], scene["id"]))
        ai_draft = literature.Revision(
            id=literature.uid(),
            scene_id=scene["id"],
            parent_id=head.draft_revision_id,
            text="Мира прошла по мосту. В сумерках тесёмку не видно, но она яркая издалека.",
            sha256=literature.digest("Мира прошла по мосту. В сумерках тесёмку не видно, но она яркая издалека."),
            source="ai",
            provider="ollama",
        )
        db.add(ai_draft)
        db.flush()
        head.draft_revision_id = ai_draft.id
        run = jobs.Run(
            id=literature.uid(),
            project_id=project_id,
            scene_id=scene["id"],
            kind="write",
            request_key="camp-repair-1",
            body_hash="0" * 64,
            status="paused_review",
            error="Остаются замечания или не достигнуты пороги качества",
            source={"scene_revision_id": ai_draft.id, "branch_id": branch["id"]},
            routing={"bindings": {}},
            steps=[
                {
                    "role": "quality_verifier",
                    "status": "succeeded",
                    "verification_quality": {
                        "blockers": ["HIGH:plot:1", "contradictions"],
                        "evidence": [
                            {
                                "criterion": "plot",
                                "severity": "HIGH",
                                "quote": "В сумерках тесёмку не видно",
                                "explanation": "Противоречит утверждению, что тесёмка яркая издалека.",
                                "recommendation": "Согласовать видимость тесёмки в сумерках.",
                            }
                        ],
                    },
                }
            ],
        )
        camp = campaigns.Campaign(
            id=literature.uid(),
            project_id=project_id,
            chapter_id=chapter["id"],
            branch_id=branch["id"],
            scene_ids=[scene["id"]],
            kind="write",
            status="running",
            cursor=0,
            job_id=run.id,
            request_key="camp-key-repair",
            body_hash="0" * 64,
            config_snapshot={
                "campaign_workflow_mode": "semi_auto",
                "policies": {"values": {"mode": "autopilot", "repair_rounds": 2}},
            },
        )
        db.add(run)
        db.add(camp)
        db.flush()
        monkeypatch.setattr(campaigns, "_require_campaign_run_route", lambda *_a, **_kw: None)

        # Attempt 1: cleanly queues repair, creates immutable empty reset revision, preserves failed AI draft.
        assert campaigns._queue_semi_auto_branch_repair(db, camp, run) is True
        assert camp.status == "queued"
        assert camp.job_id is None
        repairs = camp.config_snapshot["scene_repairs"]["0"]
        assert repairs["attempts"] == 1
        assert "Противоречит утверждению" in repairs["notes"]
        refreshed_head = db.get(branches.BranchHead, (branch["id"], scene["id"]))
        assert refreshed_head.draft_revision_id == repairs["reset_revision_id"]
        reset_rev = db.get(literature.Revision, repairs["reset_revision_id"])
        assert reset_rev.text == ""
        assert reset_rev.parent_id == ai_draft.id
        assert reset_rev.source == "human"
        assert reset_rev.provider is None
        assert db.get(literature.Revision, ai_draft.id).text.startswith("Мира прошла")

        # Exhaust budget (attempts == repair_rounds == 2): must refuse further auto-repair and fall back to paused_review.
        camp.config_snapshot = {**camp.config_snapshot, "scene_repairs": {"0": {**repairs, "attempts": 2}}}
        run.source = {"scene_revision_id": refreshed_head.draft_revision_id, "branch_id": branch["id"]}
        assert campaigns._queue_semi_auto_branch_repair(db, camp, run) is False

        # Human prose or assisted mode must never be auto-repaired.
        human_rev = literature.Revision(
            id=literature.uid(),
            scene_id=scene["id"],
            parent_id=refreshed_head.draft_revision_id,
            text="Авторский текст.",
            sha256=literature.digest("Авторский текст."),
            source="human",
        )
        db.add(human_rev)
        db.flush()
        refreshed_head.draft_revision_id = human_rev.id
        camp.config_snapshot = {
            **camp.config_snapshot,
            "scene_repairs": {},
        }
        run.source = {"scene_revision_id": human_rev.id, "branch_id": branch["id"]}
        assert campaigns._queue_semi_auto_branch_repair(db, camp, run) is False


def test_qualified_runs_resolves_repaired_scene_request_key(site, monkeypatch):
    from bookfactory import campaigns, jobs, literature, qualification

    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Ключ повтора"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Книга"}).json()["id"]
    chapter = client.post(P + f"/projects/{project_id}/books/{book_id}/chapters", json={"title": "Глава 1"}).json()
    scene = client.post(P + f"/projects/{project_id}/books/{book_id}/scenes", json={"title": "Сцена 1", "text": ""}).json()
    assert client.post(
        P + f"/projects/{project_id}/chapters/{chapter['id']}/scenes",
        json={"scene_id": scene["id"]},
    ).status_code == 201
    branch = client.post(P + f"/projects/{project_id}/branches", json={"title": "Ветка"}).json()

    with factory.begin() as db:
        camp = campaigns.Campaign(
            id=literature.uid(),
            project_id=project_id,
            chapter_id=chapter["id"],
            branch_id=branch["id"],
            scene_ids=[scene["id"]],
            kind="write",
            status="running",
            cursor=0,
            request_key="camp-key-qual",
            body_hash="0" * 64,
            config_snapshot={
                "campaign_workflow_mode": "semi_auto",
                "policies": {"values": {"mode": "autopilot", "repair_rounds": 3}},
                "scene_repairs": {"0": {"attempts": 1, "notes": "fix"}},
            },
        )
        old_run = jobs.Run(
            id=literature.uid(),
            project_id=project_id,
            scene_id=scene["id"],
            kind="write",
            request_key=f"campaign:{camp.id}:0",
            body_hash="0" * 64,
            status="paused_review",
            source={"branch_id": branch["id"]},
            routing={},
            steps=[],
        )
        repaired_run = jobs.Run(
            id=literature.uid(),
            project_id=project_id,
            scene_id=scene["id"],
            kind="write",
            request_key=f"campaign:{camp.id}:0:repair:1",
            body_hash="1" * 64,
            status="succeeded",
            source={"branch_id": branch["id"]},
            routing={},
            steps=[],
        )
        db.add_all([camp, old_run, repaired_run])
        db.flush()
        monkeypatch.setattr(
            qualification,
            "qualifies_for_automatic_acceptance",
            lambda _db, r, _b: r.id == repaired_run.id,
        )
        found = campaigns.qualified_runs(db, camp)
        assert found is not None and len(found) == 1 and found[0].id == repaired_run.id


def test_semi_auto_branch_autopilot_retries_unverified_quote_and_incomplete_criteria(site, monkeypatch):
    from bookfactory import book_autopilot, branches, campaigns, jobs, literature

    client, mailbox, factory = site
    login(client, mailbox)
    project_id = client.post(P + "/projects", json={"title": "Автоповтор цитаты"}).json()["id"]
    book_id = client.post(P + f"/projects/{project_id}/books", json={"title": "Книга"}).json()["id"]
    chapter = client.post(P + f"/projects/{project_id}/books/{book_id}/chapters", json={"title": "Глава 1"}).json()
    chapter2 = client.post(P + f"/projects/{project_id}/books/{book_id}/chapters", json={"title": "Глава 2"}).json()
    scene = client.post(P + f"/projects/{project_id}/books/{book_id}/scenes", json={"title": "Сцена 1", "text": ""}).json()
    branch = client.post(P + f"/projects/{project_id}/branches", json={"title": "Ветка"}).json()

    with factory.begin() as db:
        auto = book_autopilot.BookAutopilotRun(
            id=literature.uid(),
            project_id=project_id,
            book_id=book_id,
            workflow_mode="semi_auto",
            status="running",
            cursor=0,
            chapter_ids=[chapter["id"], chapter2["id"]],
            instructions="Держи спокойный ритм.",
        )
        instr = book_autopilot._build_chapter_autopilot_instructions(db, auto)
        assert "Границы главы (1 из 2)" in instr
        assert "события следующих глав" in instr

        head = db.get(branches.BranchHead, (branch["id"], scene["id"]))
        ai_draft = literature.Revision(
            id=literature.uid(),
            scene_id=scene["id"],
            parent_id=head.draft_revision_id,
            text="Мира прошла по Птичьему мосту в сумерках.",
            sha256=literature.digest("Мира прошла по Птичьему мосту в сумерках."),
            source="ai",
            provider="ollama",
        )
        db.add(ai_draft)
        db.flush()
        head.draft_revision_id = ai_draft.id
        run = jobs.Run(
            id=literature.uid(),
            project_id=project_id,
            scene_id=scene["id"],
            kind="write",
            request_key="camp-quote-retry",
            body_hash="0" * 64,
            status="paused_review",
            error="Проверяющий не подтвердил цитату",
            source={"scene_revision_id": ai_draft.id, "branch_id": branch["id"]},
            routing={"bindings": {}},
            steps=[],
        )
        camp = campaigns.Campaign(
            id=literature.uid(),
            project_id=project_id,
            chapter_id=chapter["id"],
            branch_id=branch["id"],
            scene_ids=[scene["id"]],
            kind="write",
            status="running",
            cursor=0,
            job_id=run.id,
            request_key="camp-key-quote-retry",
            body_hash="0" * 64,
            config_snapshot={
                "campaign_workflow_mode": "semi_auto",
                "policies": {"values": {"mode": "autopilot", "repair_rounds": 3}},
            },
        )
        db.add_all([run, camp])
        db.flush()
        monkeypatch.setattr(campaigns, "_require_campaign_run_route", lambda *_a, **_kw: None)

        assert campaigns._queue_semi_auto_branch_repair(db, camp, run) is True
        assert camp.status == "queued"
        assert camp.job_id is None
        assert "Проверяющий не подтвердил цитату" in camp.config_snapshot["scene_repairs"]["0"]["notes"]










