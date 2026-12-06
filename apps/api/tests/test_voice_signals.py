"""Synthetic local voice signals; no external model or provider calls."""

from types import SimpleNamespace
import pytest

from bookfactory import literature, lqe_edits, voice_signals
from bookfactory.branches import BranchHead, CanonCommit, main_branch
from test_literature import client, make_scene  # noqa: F401
from test_writer_context import prepared  # noqa: F401


TEXT = ("Тим осторожно поднял старый конверт с деревянной скамейки. "
        "Ветер тихонько шевелил траву у маленькой калитки. "
        "Кот задумался и пошёл искать хозяина потерянного письма.")


def accepted(client):
    project, book, scene = make_scene(client)
    base = "/api/v1/projects/" + project["id"]
    updated = client.put(base + "/scenes/" + scene["id"], json={
        "expected_revision_id": scene["revision_id"], "text": TEXT}).json()
    with client.factory.begin() as db:
        obj = db.get(literature.Scene, scene["id"])
        main = main_branch(db, project["id"])
        db.flush()
        head = db.get(BranchHead, (main.id, obj.id))
        obj.accepted_revision_id = updated["revision_id"]
        head.draft_revision_id = head.accepted_revision_id = updated["revision_id"]
        validation = literature.Validation(id=literature.uid(), project_id=project["id"], scene_id=obj.id,
            revision_id=updated["revision_id"], status="PASS", coverage={"kind": "final_validation"}, issues=[])
        db.add(validation)
        db.flush()
        commit = CanonCommit(id=literature.uid(), project_id=project["id"], branch_id=main.id,
            parent_id=None, scene_id=obj.id, revision_id=updated["revision_id"], validation_id=validation.id,
            snapshot={obj.id: {"accepted_revision_id": updated["revision_id"]}}, fact_ids=[])
        db.add(commit)
        main.canon_head_id = commit.id
    source = {"project_id": project["id"], "scene_id": scene["id"],
              "scene_revision_id": updated["revision_id"], "text": TEXT}
    return project["id"], scene["id"], source


def test_observations_are_descriptive_and_never_mutate_text():
    text = "Как по волшебству кот кот открыл дверь. " + "Слово " * 31 + "конец."
    result = voice_signals.observations(text)
    assert result["possible_cliches"][0]["phrase"] == "Как по волшебству"
    assert result["adjacent_repeated_words"][0]["text"] == "кот кот"
    assert result["long_sentences"] and result["sentence_count"] == 2
    assert "status" not in result and "score" not in result
    assert text.startswith("Как по волшебству кот кот")


def test_adjacent_sentence_repetition_has_offsets_and_excludes_common_words():
    text = "Дождь тихо шёл над крышей. Дождь снова застучал по крыше, и он не кончался."
    result = voice_signals.observations(text)
    repeated = result["adjacent_sentence_repetitions"]
    assert [item["word"] for item in repeated] == ["дождь"]
    for item in repeated:
        assert text[item["first"]["start"]:item["first"]["end"]].casefold() == item["word"]
        assert text[item["second"]["start"]:item["second"]["end"]].casefold() == item["word"]
    assert "status" not in result and "score" not in result


def test_sentence_length_observations_handle_empty_and_small_samples():
    empty = voice_signals.observations("")
    assert empty["sentence_count"] == 0 and empty["short_sentence_count"] == 0
    assert empty["short_sentence_fraction"] is None and empty["long_sentence_fraction"] is None
    small = voice_signals.observations("Тук! Кто там? Это кот.")
    assert small["sentence_count"] == 3 and small["short_sentence_count"] == 3
    assert small["short_sentence_fraction"] == 1 and small["long_sentence_fraction"] == 0
    assert "status" not in small and "score" not in small


def test_samples_require_accepted_same_revision_in_current_canon(client):  # noqa: F811
    project, scene, source = accepted(client)
    with client.factory.begin() as db:
        result = voice_signals.accepted_reference(db, project, scene, None, source)
        assert result["revision_id"] == source["scene_revision_id"]
        assert result["revision_sha256"] == literature.digest(TEXT)
        assert len(result["samples"]) == 3
        for sample in result["samples"]:
            assert TEXT[sample["start"]:sample["end"]] == sample["quote"]
        assert voice_signals.accepted_reference(db, "other-project", scene, None, source) is None
        assert voice_signals.accepted_reference(db, project, scene, "other-branch", source) is None
        assert voice_signals.accepted_reference(db, project, scene, None, {**source, "text": TEXT + "!"}) is None
        project_row = db.get(literature.Project, project)
        project_row.restored_unverified = True
        assert voice_signals.accepted_reference(db, project, scene, None, source) is None


def test_blind_reference_uses_only_unchanged_shared_examples(client, monkeypatch):  # noqa: F811
    project, scene, source = accepted(client)
    with client.factory() as db:
        reference = voice_signals.accepted_reference(db, project, scene, None, source)
        sample = reference["samples"][0]["quote"]
        modified = TEXT.replace(sample, "Другой фрагмент.")
        assert len(voice_signals.comparison_reference(reference, TEXT, modified, source)["samples"]) == 2
        assert voice_signals.comparison_reference(reference, TEXT, "Совсем другой текст.", source) is None
        assert voice_signals.comparison_reference(reference, TEXT, modified, {**source, "scene_id": "other"}) is None
        monkeypatch.setattr(lqe_edits, "lineage", lambda *_: {source["scene_revision_id"]: TEXT})
        edit = {"regression": {"previous_revision_id": source["scene_revision_id"]},
                "candidate": modified, "targets": ["Проверить переход"], "labels": {"regression_previous": "A"}}
        monkeypatch.setattr(lqe_edits, "editor_step", lambda *_: edit)
        source["style_cards"] = {"samples": [{"text": sample}],
                                 "character_voices": {"Тим": {"samples": [{"text": sample}], "fields": {"tone": "мягкий"}}}}
        source["style"] = {"fields": {"tone": "живой"}, "samples": [{"text": sample}]}
        source["voice"] = {"fields": {"tone": "мягкий"}, "samples": [{"text": sample}]}
        run = SimpleNamespace(source=source, scene_id=scene,
            routing={"voice_precheck_method": voice_signals.METHOD, "voice_reference": reference})
        first = lqe_edits.comparison_input(db, run, "regression_previous")
        edit["labels"]["regression_previous"] = "B"
        second = lqe_edits.comparison_input(db, run, "regression_previous")
        assert first["context"]["accepted_voice_examples"] == second["context"]["accepted_voice_examples"]
        sent = first["context"]["accepted_voice_examples"]
        assert "revision_id" not in sent and "revision_sha256" not in sent
        assert all(set(item) == {"quote"} for item in sent["samples"])
        assert "samples" not in first["context"]["style_cards"]
        assert "samples" not in first["context"]["style_cards"]["character_voices"]["Тим"]
        assert "samples" not in first["context"]["style"] and "samples" not in first["context"]["voice"]
        assert source["style_cards"]["samples"][0]["text"] == sample
        assert first["context"]["voice_observations"]["A"] == second["context"]["voice_observations"]["B"]
        run.routing = {}
        with pytest.raises(Exception) as exc:
            lqe_edits.comparison_input(db, run, "regression_previous")
        assert getattr(exc.value, "detail", None) == "UNSAFE_LEGACY_BLIND"
        # A legacy run with only unchanged shared examples keeps its old input.
        shared = reference["samples"][-1]["quote"]
        source["style_cards"]["samples"] = [{"text": shared}]
        source["style_cards"]["character_voices"]["Тим"]["samples"] = [{"text": shared}]
        source["style"]["samples"] = source["voice"]["samples"] = [{"text": shared}]
        legacy = lqe_edits.comparison_input(db, run, "regression_previous")
        assert legacy["context"]["style_cards"]["samples"][0]["text"] == shared
        assert "voice_observations" not in legacy["context"]


def test_blind_reference_order_does_not_expose_original_after_reordering(client):  # noqa: F811
    project, scene, source = accepted(client)
    with client.factory() as db:
        reference = voice_signals.accepted_reference(db, project, scene, None, source)
        sentences = [item['quote'] for item in reference['samples']]
        reordered = ' '.join(reversed(sentences))
        left = voice_signals.comparison_reference(reference, TEXT, reordered, source)
        right = voice_signals.comparison_reference(reference, reordered, TEXT, source)
        assert left == right
        assert [x['quote'] for x in left['samples']] == sorted(sentences)
        assert all(set(item) == {'quote'} for item in left['samples'])


def test_style_precheck_is_frozen_opt_in_and_does_not_change_legacy_payload(client, monkeypatch):  # noqa: F811
    import json
    from bookfactory import jobs
    from bookfactory.adapters import Result

    project, scene, source = accepted(client)
    with client.factory() as db:
        reference = voice_signals.accepted_reference(db, project, scene, None, source)
    sent = []
    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            sent.append(json.loads(payload))
            return Result('{"findings": [], "summary": "Проверено"}', "fixture", "test")
        def close(self): pass
    monkeypatch.setattr(jobs, "adapter", lambda _: Transport())
    binding = {"model": "fixture", "family": "chatCompletions", "input_limit": 64000}
    provider = SimpleNamespace(provider="ollama")
    legacy = jobs.call(binding, provider, "style_reviewer", source, "", [], {})
    assert "voice_precheck" not in legacy and "наблюдения_без_оценки" not in sent[-1]
    current = jobs.call(binding, provider, "style_reviewer", source, "", [],
                        {"voice_precheck_method": voice_signals.METHOD, "voice_reference": reference})
    assert current["voice_precheck"]["method"] == voice_signals.METHOD
    assert current["voice_precheck"]["source_sha256"] == literature.digest(TEXT)
    assert sent[-1]["наблюдения_без_оценки"]["method"] == voice_signals.METHOD
    assert len(sent[-1]["принятые_образцы_голоса"]["samples"]) == 3
    assert "voice_reference" not in sent[-1]["источники"]


def test_frozen_original_remains_valid_after_provisional_edit(client, monkeypatch):  # noqa: F811
    import json
    from bookfactory import jobs
    from bookfactory.adapters import Result

    project, scene, original = accepted(client)
    with client.factory.begin() as db:
        reference = voice_signals.accepted_reference(db, project, scene, None, original)
        altered = TEXT.replace(reference["samples"][0]["quote"], "Тим поднял конверт.")
        candidate_id = literature.save_ai_draft(db, project, scene, original["scene_revision_id"], altered, "fixture")
        run = SimpleNamespace(project_id=project, scene_id=scene,
            source={**original, "scene_revision_id": candidate_id, "text": altered},
            routing={"voice_precheck_method": voice_signals.METHOD, "voice_reference": reference,
                     "voice_reference_sha256": literature.manifest_hash(reference)})
        assert voice_signals.frozen_reference_current(db, run)
        origin = voice_signals.reference_source(db, run)
        assert origin["scene_revision_id"] == original["scene_revision_id"] and origin["text"] == TEXT
        newer = altered + " Новое предложение."
        monkeypatch.setattr(lqe_edits, "lineage", lambda *_: {candidate_id: altered})
        monkeypatch.setattr(lqe_edits, "editor_step", lambda *_: {
            "regression": {"previous_revision_id": candidate_id}, "candidate": newer,
            "targets": ["Проверить переход"], "labels": {"regression_previous": "A"}})
        pair = lqe_edits.comparison_input(db, run, "regression_previous")
        assert len(pair["context"]["accepted_voice_examples"]["samples"]) == 2
        sent = []
        class Transport:
            def count_tokens(self, *_): return 100
            def generate(self, model, family, system, payload, limit, schema, stream=False):
                sent.append(json.loads(payload))
                return Result('{"findings": [], "summary": "Проверено"}', "fixture", "test")
            def close(self): pass
        monkeypatch.setattr(jobs, "adapter", lambda _: Transport())
        jobs.call({"model": "fixture", "family": "chatCompletions", "input_limit": 64000},
                  SimpleNamespace(provider="ollama"), "style_reviewer", run.source, "", [],
                  {"voice_precheck_method": voice_signals.METHOD, "voice_reference": reference,
                   "voice_reference_origin": origin})
        assert len(sent[0]["принятые_образцы_голоса"]["samples"]) == 2
        assert "voice_reference_origin" not in sent[0]["источники"]
        db.get(literature.Scene, scene).accepted_revision_id = candidate_id
        db.flush()
        assert not voice_signals.frozen_reference_current(db, run)


def test_legacy_asymmetric_saved_pass_cannot_authorize_candidate(client):  # noqa: F811
    import copy
    from fastapi import HTTPException
    from bookfactory import campaigns, jobs

    project, scene, source = accepted(client)
    with client.factory.begin() as db:
        reference = voice_signals.accepted_reference(db, project, scene, None, source)
        sample = reference["samples"][0]["quote"]
        candidate = TEXT.replace(sample, "Тим поднял конверт.")
        revision_id = literature.save_ai_draft(db, project, scene, source["scene_revision_id"], candidate, "fixture")
        editor = {"role": "editor", "status": "succeeded", "candidate": candidate,
                  "regression": {"previous_revision_id": source["scene_revision_id"],
                                 "baseline_revision_id": source["scene_revision_id"]}}
        steps = [editor, {"role": "regression_previous", "status": "succeeded", "result_revision_id": revision_id,
                          "regression": {"status": "PASS"}}]
        old = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene, kind="write", body_hash="x",
                       source={**source, "scene_revision_id": revision_id, "text": candidate,
                               "style_cards": {"samples": [{"text": sample}]}},
                       routing={}, status="succeeded", steps=copy.deepcopy(steps))
        db.add(old)
        db.flush()
        assert lqe_edits.unsafe_legacy_revision(db, project, scene, revision_id)
        with pytest.raises(HTTPException) as exc:
            campaigns.accept_local_step(db, SimpleNamespace(), old)
        assert "раскрыло сторону" in str(exc.value.detail)
        assert old.steps == steps and db.get(literature.Revision, revision_id).text == candidate
        old.routing = {"voice_precheck_method": voice_signals.METHOD}
        db.flush()
        assert not lqe_edits.unsafe_legacy_revision(db, project, scene, revision_id)


def test_legacy_compare_blocks_asymmetry_and_flags_previously_applied_edit(client, monkeypatch):  # noqa: F811
    import copy
    from fastapi import HTTPException
    from bookfactory import jobs, lqe_history, settings

    project, scene, base_source = accepted(client)
    with client.factory() as db:
        source = jobs.scene_context(db, project, scene)
        source["style_cards"] = {"samples": [{"text": "Тим осторожно поднял старый конверт с деревянной скамейки."}]}
        request = lqe_edits.ComparisonRequest(expected_revision_id=base_source["scene_revision_id"],
            original="осторожно", replacement="бережно", goal="Уточнить слово")
        run = jobs.Run(id=literature.uid(), project_id=project, scene_id=scene, kind="compare", body_hash="x",
                       source=source, routing={"configuration": settings.snapshot(db), "comparison": request.model_dump()},
                       status="succeeded", steps=[])
        db.add(run)
        db.flush()
        proposal = lqe_edits.prepare_comparison(db, run, request)
        run.steps = [proposal, {"role": "regression_previous", "status": "succeeded", "regression": {"status": "PASS"}}]
        db.flush()
        monkeypatch.setattr(jobs, "scene_context", lambda *_: copy.deepcopy(run.source))
        body = lqe_history.Input(revision_id=base_source["scene_revision_id"], target="comparison",
                                 action="apply", reason="Проверено")
        with pytest.raises(HTTPException) as exc:
            lqe_history.decide(project, scene, run.id, body, db)
        assert "раскрывали сторону" in str(exc.value.detail)
        assert db.get(literature.Scene, scene).revision_id == base_source["scene_revision_id"]
        # A legacy shared sample is safe and still applies.
        run.source = {**run.source, "style_cards": {"samples": [{"text": "Ветер тихонько шевелил траву у маленькой калитки."}]}}
        db.flush()
        result = lqe_history.decide(project, scene, run.id, body, db)
        assert result["result_id"] and not lqe_edits.unsafe_legacy_revision(db, project, scene, result["result_id"])
        # Reconstruct a historically applied asymmetric sample; it stays visible,
        # but cannot establish current admission.
        run.source = {**run.source, "style_cards": {"samples": [{"text": "Тим осторожно поднял старый конверт с деревянной скамейки."}]}}
        db.flush()
        assert lqe_edits.unsafe_legacy_revision(db, project, scene, result["result_id"])
        assert db.get(literature.Revision, result["result_id"]).source == "reviewed_edit"


def test_new_scene_uses_only_disclosed_approved_samples_from_visible_accepted_revision(prepared, monkeypatch):  # noqa: F811
    import copy
    import json
    from bookfactory import jobs, semantic, style, writer_context
    from bookfactory.adapters import Result

    db, project, old, target, pov_id, _, _ = prepared
    book_id = db.get(literature.Scene, target["id"]).book_id
    earlier = literature.create_scene(project, book_id, literature.SceneCreate(title="До моста", text=TEXT, order=0), db)
    db.add(semantic.SceneScope(project_id=project, scene_id=earlier["id"], at=0, reading_order=0,
                               layer="reality", pov_id=pov_id))
    branch = main_branch(db, project)
    db.flush()
    scene = db.get(literature.Scene, earlier["id"])
    head = db.get(BranchHead, (branch.id, scene.id))
    scene.accepted_revision_id = head.accepted_revision_id = earlier["revision_id"]
    report = literature.Validation(id=literature.uid(), project_id=project, scene_id=scene.id,
        revision_id=earlier["revision_id"], status="PASS", coverage={"kind": "final_validation"}, issues=[])
    db.add(report)
    db.flush()
    commit = CanonCommit(id=literature.uid(), project_id=project, branch_id=branch.id, parent_id=branch.canon_head_id,
        scene_id=scene.id, revision_id=earlier["revision_id"], validation_id=report.id,
        snapshot={scene.id: {"accepted_revision_id": earlier["revision_id"]},
                  old["id"]: {"accepted_revision_id": old["revision_id"]}}, fact_ids=[])
    db.add(commit)
    db.flush()
    branch.canon_head_id = commit.id
    card = style.StyleCard(id=literature.uid(), project_id=project, scope="series", target_id=project,
        title="Образец", fields={}, locks=[], samples=[{"purpose": "description", "text": TEXT,
        "source": "Авторская сцена", "rights_confirmed": True}], approved_at=1)
    db.add(card)
    db.flush()
    source = jobs.scene_context(db, project, target["id"])
    scope = writer_context.build(db, project, target["id"], None, source)
    result = voice_signals.approved_previous_examples(db, project, target["id"], source, scope["prior_scene_summaries"])
    assert len(result["samples"]) == 3
    assert scope["approved_voice_examples"] == result
    assert all(item["revision_id"] == earlier["revision_id"] and item["card_revision_id"] == card.id for item in result["samples"])
    assert all(item["quote"] in source["style_cards"]["samples"][0]["text"] for item in result["samples"])
    original_samples = list(card.samples)
    card.samples = [{**original_samples[0], "text": result["samples"][0]["quote"]}]
    db.flush()
    limited_source = jobs.scene_context(db, project, target["id"])
    assert voice_signals.build_review_voice_context(db, project, target["id"], None, limited_source) is None
    card.samples = original_samples
    db.flush()
    run = SimpleNamespace(project_id=project, scene_id=target["id"], source=source,
                          routing={"voice_precheck_method": voice_signals.METHOD, "writer_context": scope,
                                   "writer_context_sha256": literature.manifest_hash(scope)})
    assert voice_signals.previous_examples_current(db, run)
    sent = []
    class Transport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            sent.append(json.loads(payload))
            return Result('{"findings": [], "summary": "Проверено"}', "fixture", "test")
        def close(self): pass
    monkeypatch.setattr(jobs, "adapter", lambda _: Transport())
    jobs.call({"model": "fixture", "family": "chatCompletions", "input_limit": 64000},
              SimpleNamespace(provider="ollama"), "style_reviewer", source, "", [],
              {"voice_precheck_method": voice_signals.METHOD, "approved_previous_voice": result})
    examples = sent[0]["принятые_образцы_голоса"]
    assert len(examples["samples"]) == 3 and all(set(item) == {"quote"} for item in examples["samples"])
    # A separately launched review/quality job on an unaccepted draft freezes
    # the same already-disclosed prior samples without passing them to A/B.
    from sqlalchemy.orm import sessionmaker
    from bookfactory import providers
    target_scene = db.get(literature.Scene, target["id"])
    draft_id = literature.save_ai_draft(db, project, target_scene.id, target_scene.revision_id,
                                       "Тим остановился и задумался у дороги.", None)
    connection = providers.Connection(id=literature.uid(), provider="openai", name="Тест", generation=1)
    db.add(connection)
    db.flush()
    for model in ("writer", "extractor", "continuity", "style"):
        db.add(providers.Catalog(connection_id=connection.id, model=model, name=model, raw={}, methods=[], probes={
            "responses/structured": {"result": "supported", "generation": 1},
            "responses/text": {"result": "supported", "generation": 1},
            "responses/stream": {"result": "supported", "generation": 1}, "resolved/responses": model}))
    db.add(providers.Profile(scope=project, preset="custom", bindings={
        role: {"connection_id": connection.id, "model": model}
        for role, model in (("writer", "writer"), ("extractor", "extractor"),
                            ("continuity_reviewer", "continuity"), ("style_reviewer", "style"))}))
    db.commit()
    review_job = jobs.start(db, jobs.TaskInput(project_id=project, scene_id=target["id"], kind="review"))
    quality_job = jobs.start(db, jobs.TaskInput(project_id=project, scene_id=target["id"], kind="quality"))
    for job in (review_job, quality_job):
        frozen = job.routing["review_voice_context"]
        assert job.source["scene_revision_id"] == draft_id
        assert len(frozen["approved_voice_examples"]["samples"]) == 3
        assert job.routing["review_voice_context_sha256"] == literature.manifest_hash(frozen)
        assert voice_signals.previous_examples_current(db, job)
        assert "writer_context" not in job.routing and "voice_reference" not in job.routing
        broken = copy.deepcopy(job.routing)
        broken["review_voice_context"]["approved_voice_examples"]["samples"][0]["quote"] += " подмена"
        probe = SimpleNamespace(project_id=job.project_id, scene_id=job.scene_id, source=job.source, routing=broken)
        assert not voice_signals.previous_examples_current(db, probe)
    card.samples = [{**original_samples[0], "text": result["samples"][0]["quote"]}]
    db.flush()
    single_sample_job = jobs.start(db, jobs.TaskInput(project_id=project, scene_id=target["id"], kind="quality"))
    assert "review_voice_context" not in single_sample_job.routing
    card.samples = original_samples
    db.flush()
    from bookfactory.lqe_metrics import KEYS
    class ReviewTransport:
        def count_tokens(self, *_): return 100
        def generate(self, model, family, system, payload, limit, schema, stream=False):
            sent.append(json.loads(payload))
            if "spelling" in schema["properties"]:
                result = {"spelling": "CLEAR", "punctuation": "CLEAR", "contradictions": "CLEAR", "findings": [],
                          "coverage": [{"criterion": key, "status": "CHECKED", "quote": quality_job.source["text"],
                                        "reason": "Проверено"} for key in KEYS]}
            else:
                result = {"findings": [], "summary": "Проверено"}
            return Result(json.dumps(result), "fixture", "test")
        def close(self): pass
    monkeypatch.setattr(jobs, "adapter", lambda _: ReviewTransport())
    for job, role in ((review_job, "style_reviewer"), (quality_job, "quality")):
        jobs.call({"model": "fixture", "family": "chatCompletions", "input_limit": 64000},
                  SimpleNamespace(provider="ollama"), role, job.source, "", [],
                  {"voice_precheck_method": voice_signals.METHOD,
                   "approved_previous_voice": job.routing["review_voice_context"]["approved_voice_examples"]})
        assert len(sent[-1]["принятые_образцы_голоса"]["samples"]) == 3
    monkeypatch.setattr(jobs, "SessionLocal", sessionmaker(db.bind, expire_on_commit=False))
    tampered = {**source, "style_cards": {**source["style_cards"], "samples": []}}
    assert voice_signals.approved_previous_examples(db, project, target["id"], tampered, scope["prior_scene_summaries"]) is None
    assert voice_signals.approved_previous_examples(db, project, target["id"], source, []) is None
    old_scope = db.get(semantic.SceneScope, earlier["id"])
    old_scope.pov_id = None
    db.flush()
    assert voice_signals.approved_previous_examples(db, project, target["id"], source, scope["prior_scene_summaries"]) is None
    assert not voice_signals.previous_examples_current(db, run)
    db.commit()
    monkeypatch.setattr(jobs, "adapter", lambda _: pytest.fail("Stale review must not call a model"))
    for job in (review_job, quality_job):
        jobs.execute.run(job.id)
        db.expire_all()
        assert db.get(jobs.Run, job.id).status == "paused_stale"
