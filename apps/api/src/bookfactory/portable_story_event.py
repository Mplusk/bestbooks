"""Read-only, original-ID evidence for independently reviewed story events."""

from types import SimpleNamespace
from collections import Counter
import json
from sqlalchemy import select

from . import archive_evidence, literature, semantic
from .jobs import Run
from .story_event_review import assess_story_event

FACT_FIELDS = ("id", "project_id", "subject", "predicate", "value", "source_type", "source_revision_id",
               "quote", "quote_sha256", "start_offset", "end_offset", "modality", "holder", "basis_event_id")
ACTOR_FIELDS = ("id", "project_id", "kind", "name", "aliases")


def fields(obj, names):
    return {name: getattr(obj, name) for name in names}


def verify(bundle, text, markers, *, require_author=False):
    """Replay original evidence without turning the archived call into a live run."""
    if isinstance(bundle,dict) and bundle.get('format') == 'story-event-reused-extractor-v2':
        return _verify_reused_extractor(bundle,text,markers,require_author=require_author)
    if not isinstance(bundle, dict) or set(bundle) != {"run_id", "report_id", "source", "routing", "steps", "events", "authors", "world_snapshot"}:
        raise ValueError("Повреждён пакет доказательств сюжетных событий")
    archive_evidence.check_sensitive(bundle)
    source, routing, steps = bundle["source"], bundle["routing"], bundle["steps"]
    if not isinstance(source, dict) or source.get("text") != text or not isinstance(steps, list):
        raise ValueError("Исходный текст сюжетного события изменился")
    if not isinstance(routing, dict) or not isinstance(bundle["events"], list):
        raise ValueError("Неполные доказательства сюжетного события")
    world = bundle["world_snapshot"]
    if (not isinstance(world, dict) or literature.manifest_hash(world) != source.get("world", {}).get("source_hash")
        or not isinstance(world.get("entities"), list) or not isinstance(world.get("events"), list)
        or any(entity.get("kind") == "rule" for entity in world["entities"])
        or any(anchor.get("scene_id") == source.get("scene_id")
               for anchor in world.get("assertion_time_anchors", []))):
        raise ValueError("Не подтверждён снимок мира сюжетного события")
    run = SimpleNamespace(project_id=source.get("project_id"), scene_id=source.get("scene_id"),
                          source=source, routing=routing)
    final = [step for step in steps if isinstance(step, dict) and step.get("role") == "final_validate"]
    extractor = [step for step in steps if isinstance(step, dict) and step.get("role") == "extractor"]
    if (len(final) != 1 or final[0].get("output", {}).get("id") != bundle["report_id"]
        or len(extractor) != 1 or not literature.scene_step_identity(run, "extractor", extractor[0])
        or extractor[0].get("source_manifest_hash") != literature.manifest_hash(source)
        or extractor[0].get("target_revision_id") != source.get("scene_revision_id")):
        raise ValueError("Не подтверждены извлечение и итоговый отчёт")
    selected = {}
    for role in ("continuity_reviewer", "style_reviewer"):
        matches = [step for step in steps if isinstance(step, dict) and step.get("role") == role]
        if len(matches) != 1:
            raise ValueError("Нужны два полных ответа проверяющих")
        selected[role] = matches[0]
    # A frozen triage must replay from the same findings, blockers and exact
    # text; neither an export nor a local acceptance may hide a hard issue by
    # editing only the summary or the completed report.
    output = final[0].get("output", {})
    coverage = output.get("coverage", {})
    triage_method = routing.get("triage_method")
    if triage_method is not None or "triage" in coverage:
        from .review_triage import METHOD as TRIAGE_METHOD, build as build_triage, status as triage_status
        if triage_method != TRIAGE_METHOD or not isinstance(output.get("issues"), list):
            raise ValueError("Не подтверждена версия разбора замечаний")
        issues, incomplete, blocked = output["issues"], coverage.get("not_run"), coverage.get("blocked_facts")
        if not isinstance(incomplete, list) or not isinstance(blocked, list):
            raise ValueError("Неполный разбор замечаний")
        expected = build_triage(issues, incomplete, blocked, text)
        if (coverage.get("triage") != expected or output.get("status") != triage_status(output.get("status") == "STALE", expected)
            or final[0].get("status") != output.get("status")):
            raise ValueError("Изменён разбор замечаний")
        reviewer_findings = []
        for role in ("continuity_reviewer", "style_reviewer"):
            findings = selected[role].get("output", {}).get("findings")
            if not isinstance(findings, list):
                raise ValueError("Нет исходных замечаний проверяющего")
            for finding in findings:
                if not isinstance(finding, dict):
                    raise ValueError("Повреждено замечание проверяющего")
                quote = finding.get("quote", "")
                at = text.find(quote) if isinstance(quote, str) and quote else -1
                valid = at >= 0 and text.find(quote, at + 1) < 0
                reviewer_findings.append({**finding, "reviewer_role": role,
                                          "evidence_status": "verified_quote" if valid else "INVALID_EVIDENCE"})
        def encoded(item):
            return json.dumps(item, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
        counts = Counter(encoded(item) for item in issues)
        if any(counts[key] < amount for key, amount in Counter(encoded(item) for item in reviewer_findings).items()):
            raise ValueError("Из отчёта удалены исходные замечания")
    producer = literature.scene_step_identity(run, "extractor", extractor[0])
    critics = [literature.scene_step_identity(run, role, selected[role])
               for role in ("continuity_reviewer", "style_reviewer")]
    if not any(critic and literature.distinct_scene_reviewers(producer, critic) for critic in critics):
        raise ValueError("Не подтверждена независимость проверки извлечения")
    if not isinstance(bundle["authors"], list) or (require_author and not bundle["authors"]):
        raise ValueError("Нет доказательств модели автора")
    for author in bundle["authors"]:
        if not isinstance(author, dict) or set(author) != {"project_id", "scene_id", "routing", "steps"}:
            raise ValueError("Повреждён маршрут модели автора")
        if author["project_id"] != source.get("project_id") or author["scene_id"] != source.get("scene_id"):
            raise ValueError("Модель автора относится к другой сцене")
        authored = SimpleNamespace(**author)
        steps = author["steps"]
        if not isinstance(steps, list):
            raise ValueError("Повреждена история модели автора")
        identities = []
        last_editor = None
        for step in steps:
            if not isinstance(step, dict):
                raise ValueError("Повреждён ответ модели автора")
            if step.get("role") == "editor" and step.get("status") == "succeeded":
                last_editor = step
            if step.get("result_revision_id") != source["scene_revision_id"]:
                continue
            if step.get("role") == "writer" and step.get("output") == text:
                identities.append(literature.scene_step_identity(authored, "writer", step))
            elif (step.get("role") in {"regression_previous", "regression_original"} and last_editor
                  and last_editor.get("candidate") == text):
                identities.append(literature.scene_step_identity(authored, "editor", last_editor))
            else:
                raise ValueError("Ревизия не соответствует ответу модели автора")
        if not identities or any(not identity or not any(
            critic and literature.distinct_scene_reviewers(identity, critic) for critic in critics
        ) for identity in identities):
            raise ValueError("Не подтверждена независимость от модели автора")
    events = []
    frame = source.get("world", {}).get("frame")
    if not isinstance(frame, dict):
        raise ValueError("Нет времени сюжетного события")
    extracted = extractor[0].get("output", {}).get("facts", [])
    extraction = extractor[0].get("extraction", {})
    ids = extraction.get("ids")
    if (not isinstance(extracted, list) or not isinstance(ids, list) or extraction.get("rejected")
        or len(ids) != len(extracted) or len(set(ids)) != len(ids)):
        raise ValueError("Извлечение не содержит однозначных ссылок на утверждения")
    for item in bundle["events"]:
        if not isinstance(item, dict) or set(item) != {"fact", "actor", "evidence"}:
            raise ValueError("Неверное доказательство сюжетного события")
        fact, actor = item["fact"], item["actor"]
        if (set(fact) != set(FACT_FIELDS) or set(actor) != set(ACTOR_FIELDS)
            or fact["source_type"] != "model_extraction"):
            raise ValueError("Неполный источник сюжетного события")
        actors = [entry for entry in world["entities"] if semantic.entity_name_key(fact["subject"]) in {
            semantic.entity_name_key(name) for name in [entry.get("name"), *(entry.get("aliases") or [])] if name
        }]
        if (len(actors) != 1 or any(actors[0].get(key) != actor[key] for key in ACTOR_FIELDS)):
            raise ValueError("Участник события неоднозначен в исходном мире")
        state = semantic.project_state(
            [semantic.WorldEvent(**event) for event in world["events"]
             if event.get("entity_id") == actor["id"] and event.get("predicate") == "status"],
            frame.get("at"), frame.get("layer", "reality"), frame.get("reading_order"),
            frame.get("calendar_id") or "story",
        )
        names = {semantic.entity_name_key(name) for name in [actor["name"], *(actor["aliases"] or [])]}
        statuses = [entry["value"] for entry in state["items"]]
        statuses.extend(entry["value"] for entry in source.get("canon", [])
                        if semantic.entity_name_key(entry["subject"]) in names
                        and entry["predicate"].strip().casefold() == "status")
        if state["uncertain"] or any(value.strip().casefold() not in
                                     {"жив", "жива", "живой", "живая", "alive"} for value in statuses):
            raise ValueError("Не подтверждено состояние участника в исходном мире")
        if (fact["id"] not in extractor[0].get("extraction", {}).get("ids", [])
            or type(fact["start_offset"]) is not int or type(fact["end_offset"]) is not int
            or not 0 <= fact["start_offset"] < fact["end_offset"] <= len(text)
            or text[fact["start_offset"]:fact["end_offset"]] != fact["quote"]):
            raise ValueError("Сюжетное событие не связано с извлечением и цитатой")
        row = extracted[ids.index(fact["id"])]
        if not isinstance(row, dict) or any(row.get(key) != fact[key] for key in
            ("subject", "predicate", "value", "quote", "modality", "holder", "basis_event_id")):
            raise ValueError("Извлечённое утверждение не совпадает с фактом")
        missing, issues, evidence = assess_story_event(
            SimpleNamespace(**fact), SimpleNamespace(**actor), frame, source, selected, run,
        )
        if missing or issues or evidence != item["evidence"]:
            raise ValueError("Доказательство сюжетного события не прошло повторную проверку")
        events.append(evidence)
    if events != markers:
        raise ValueError("Доказательства не совпадают с отчётом")
    final_coverage = final[0].get("output", {}).get("coverage", {})
    if (final_coverage.get("story_events") != events
        or final_coverage.get("source_manifest_hash") != literature.manifest_hash(source)
        or final_coverage.get("story_event_run_id") != bundle["run_id"]):
        raise ValueError("Итоговый отчёт не подтверждает доказательства")
    return events


def _verify_reused_extractor(bundle,text,markers,*,require_author=False):
    from .portable_extractor_reuse import verify as verify_extractor
    fields = {'format','run_id','report_id','source','routing','steps','events','authors','world_snapshot','extractor_reuse'}
    if set(bundle) != fields or not isinstance(bundle.get('source'),dict) or not isinstance(bundle.get('steps'),list):
        raise ValueError('Повреждён пакет повторного извлечения события')
    source=bundle['source']; proof=bundle.get('extractor_reuse')
    if (not isinstance(proof,dict) or not isinstance(text,str) or source.get('text') != text
        or proof.get('run_id') != bundle['run_id'] or proof.get('source') != source
        or proof.get('routing') != bundle.get('routing')):
        raise ValueError('Повторное извлечение не связано с проверкой события')
    revision=SimpleNamespace(id=source.get('scene_revision_id'),scene_id=source.get('scene_id'),
                             text=text,sha256=literature.digest(text))
    verify_extractor(proof,source.get('project_id'),revision)
    matches=[i for i,step in enumerate(bundle['steps']) if isinstance(step,dict) and step.get('role') == 'extractor']
    if len(matches) != 1 or bundle['steps'][matches[0]] != proof.get('reused_record'):
        raise ValueError('Не найдено точное повторное извлечение')
    # Replay the original actual response under its verified identical source
    # and routing; the archived record remains marked reused and non-active.
    replay={k:value for k,value in bundle.items() if k not in {'format','extractor_reuse'}}
    replay['steps']=list(bundle['steps'])
    replay['steps'][matches[0]]=proof['record']
    return verify(replay,text,markers,require_author=require_author)


def capture(db, report, text):
    markers = report.coverage["story_events"]
    original = report.coverage.get("archived_story_event_bundle")
    if original:
        verify(original, text, [item["evidence"] for item in original["events"]])
        return original
    run = db.get(Run, report.coverage.get("story_event_run_id"))
    if not run or run.project_id != report.project_id or run.scene_id != report.scene_id:
        raise ValueError("Нет исходного запуска проверки событий")
    if report.coverage.get("source_manifest_hash") != literature.manifest_hash(run.source):
        raise ValueError("Снимок события не совпадает с итоговым отчётом")
    selected = []
    extractor_reuse = None
    for role in ("extractor", "continuity_reviewer", "style_reviewer", "final_validate"):
        found = [step for step in run.steps if step.get("role") == role
                 and (role == "final_validate" or step.get("status") == "succeeded"
                      or (role == 'extractor' and step.get('status') == 'reused'))]
        if not found:
            raise ValueError("Нет ответа проверяющего")
        selected.append(found[-1])
    if selected[0].get('status') == 'reused':
        from .portable_extractor_reuse import capture as capture_extractor
        extractor_reuse = capture_extractor(db,run,selected[0])
    events = []
    for marker in markers:
        fact = db.get(literature.Fact, marker["fact_id"])
        actor = db.get(semantic.Entity, marker["actor_id"])
        if not fact or not actor:
            raise ValueError("Нет исходного факта или персонажа")
        world = run.routing.get("story_event_world_snapshot")
        entities = world.get("entities", []) if isinstance(world, dict) else []
        frozen = [row for row in entities if isinstance(row, dict) and row.get("id") == actor.id]
        if (len(frozen) != 1 or any(frozen[0].get(key) != getattr(actor, key)
                                    for key in ("id", "project_id", "kind", "name"))
            or not set(frozen[0].get("aliases") or []).issubset(actor.aliases or [])):
            raise ValueError("Исходный участник события изменён")
        events.append({"fact": fields(fact, FACT_FIELDS),
                       "actor": {key: frozen[0][key] for key in ACTOR_FIELDS}, "evidence": marker})
    revision = db.get(literature.Revision, report.revision_id)
    authors = []
    if revision and revision.source == "ai":
        for author_run in db.scalars(select(Run).where(Run.project_id == report.project_id,
                Run.scene_id == report.scene_id, Run.kind == "write")):
            identities = list(literature.revision_author_calls(author_run, revision.id))
            if identities:
                relevant = [step for step in author_run.steps if step.get("role") in
                            {"writer", "editor", "regression_previous", "regression_original"}]
                authors.append({"project_id": author_run.project_id, "scene_id": author_run.scene_id,
                                "routing": author_run.routing, "steps": relevant})
    bundle = {"run_id": run.id, "report_id": report.id, "source": run.source,
              "routing": run.routing, "steps": selected, "events": events, "authors": authors,
              "world_snapshot": run.routing.get("story_event_world_snapshot")}
    if extractor_reuse is not None:
        bundle['format'] = 'story-event-reused-extractor-v2'
        bundle['extractor_reuse'] = extractor_reuse
    verify(bundle, text, markers, require_author=bool(revision and revision.source == "ai"))
    return bundle
