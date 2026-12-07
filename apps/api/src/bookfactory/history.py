"""Read-only provenance restored from project archives; never executable jobs."""

from fastapi import APIRouter, Depends
from fastapi.encoders import jsonable_encoder
from sqlalchemy import JSON, ForeignKey, String, event, inspect, select
from sqlalchemy.orm import Mapped, Session, mapped_column
from .db import Base, get_db
from .literature import project, uid

router = APIRouter(tags=["archive-history"])

_AUDIT_KEYS = frozenset({
    "summary", "findings", "severity", "category", "quote", "message", "suggestion",
    "revision_id", "scene_id", "criterion", "explanation", "recommendation", "reason", "status",
    "coverage", "quality", "output", "segments", "synthesis", "assessment", "request_hash",
    "first_invalid", "invalid_step", "retry_instruction", "manifest_sha256", "problems",
    "spelling", "punctuation", "contradictions", "checks", "blockers", "evidence", "scope",
    "total", "level", "text_sha256", "start", "end", "scene_start", "scene_end",
    "transitions", "left_revision_id", "right_revision_id", "left_quote", "right_quote",
    "_actual_model", "_response_id", "actual_model", "response_id", "provider", "model",
    "transport", "actual_provider", "requested_model", "binding_sha256", "source_manifest_sha256",
    "continuity", "repetition", "pace", "reveals", "final_states", "plan_compliance",
})

_AUDIT_CALL_FIELDS = ('transport','actual_provider','requested_model','actual_model','response_id',
                      'binding_sha256','source_manifest_sha256')
AUDIT_CALL_HISTORY_FIELDS = frozenset(f'{phase}_{field}' for phase in ('primary','verification')
                                      for field in _AUDIT_CALL_FIELDS)


def validate_audit_call_metadata(data):
    """Historical call labels are bounded and never treated as proof."""
    from .archive_evidence import check_sensitive
    keys=set(data) & AUDIT_CALL_HISTORY_FIELDS
    if not keys:
        if 'call_provenance_status' in data: raise ValueError('Некорректная история аудитора')
        return
    if data.get('call_provenance_status')!='historical_unverified':
        raise ValueError('Историческое происхождение не подтверждено')
    for key in keys:
        value=data[key]
        if not isinstance(value,str) or not value or len(value)>512:
            raise ValueError('Некорректная история аудитора')
        if key.endswith('_transport') and value not in {'provider','test','unknown'}:
            raise ValueError('Некорректный транспорт аудитора')
        if key.endswith('_actual_provider') and value not in {'openai','gemini','gigachat','deepseek','ollama'}:
            raise ValueError('Некорректный провайдер аудитора')
        if key.endswith(('_binding_sha256','_source_manifest_sha256')):
            import re
            if not re.fullmatch('[0-9a-f]{64}',value): raise ValueError('Некорректный хеш аудитора')
        check_sensitive(value)

def safe_audit_evidence(value, depth=0):
    if depth > 16:
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, list):
        return [safe_audit_evidence(x, depth + 1) for x in value]
    if isinstance(value, dict):
        return {k: safe_audit_evidence(v, depth + 1) for k, v in value.items() if k in _AUDIT_KEYS}
    return None


class ArchiveHistory(Base):
    __tablename__ = "archive_history"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    project_id: Mapped[str] = mapped_column(ForeignKey("literature_projects.id"), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    data: Mapped[dict] = mapped_column(JSON)


@event.listens_for(ArchiveHistory, 'before_update')
@event.listens_for(ArchiveHistory, 'before_delete')
def _immutable_semantic_guard(_mapper, _connection, row):
    state=inspect(row)
    old_kind=state.attrs.kind.history.deleted
    if row.kind in {'semantic_guard','style_confirmation','semantic_auto_carry'} or set(old_kind) & {'semantic_guard','style_confirmation','semantic_auto_carry'}:
        raise ValueError('Guard evidence is immutable')


def safe_data(kind, data, include_payload):
    """Keep an explicit field allowlist, including every nested object."""
    if kind == 'lqe_resume_link':
        return {'archived_lqe_resume_link':data['archived_lqe_resume_link']} if (
            include_payload and isinstance(data,dict) and set(data)=={'archived_lqe_resume_link'}
        ) else {}
    if kind == 'style_confirmation':
        return {'archived_style_confirmation':data['archived_style_confirmation']} if (
            include_payload and isinstance(data,dict) and set(data)=={'archived_style_confirmation'}
        ) else {}
    if kind == 'scene_final_checkpoint':
        return {'archived_scene_final_checkpoint':data['archived_scene_final_checkpoint']} if (
            include_payload and isinstance(data,dict) and set(data)=={'archived_scene_final_checkpoint'}
        ) else {}
    if kind == 'scene_resume_intent':
        return {'archived_scene_resume_intent':data['archived_scene_resume_intent']} if (
            include_payload and isinstance(data,dict) and set(data)=={'archived_scene_resume_intent'}
        ) else {}
    if kind == 'batch_disclosure':
        return {'archived_batch_disclosure':data['archived_batch_disclosure']} if (
            include_payload and isinstance(data,dict) and set(data) == {'archived_batch_disclosure'}
        ) else {}
    if kind == 'batch_warning':
        return {'archived_batch_warning':data['archived_batch_warning']} if (
            include_payload and isinstance(data,dict) and set(data) == {'archived_batch_warning'}
        ) else {}
    if kind == "semantic_guard":
        return {"archived_semantic_guard": data["archived_semantic_guard"]} if (
            include_payload and isinstance(data, dict) and set(data) == {"archived_semantic_guard"}
        ) else {}
    if kind == 'scene_preflight':
        return {'archived_scene_preflight':data['archived_scene_preflight']} if (
            include_payload and isinstance(data,dict) and set(data) == {'archived_scene_preflight'}
        ) else {}
    if kind == 'scene_inplace_resume':
        return {'archived_scene_inplace_resume':data['archived_scene_inplace_resume']} if (
            include_payload and isinstance(data,dict) and set(data)=={'archived_scene_inplace_resume'}
        ) else {}
    if kind == 'scene_pipeline_intent':
        return {'archived_scene_pipeline_intent':data['archived_scene_pipeline_intent']} if (
            include_payload and isinstance(data,dict) and set(data) == {'archived_scene_pipeline_intent'}
        ) else {}
    if kind == 'scene_stage_evidence':
        return {'archived_scene_stage_evidence':data['archived_scene_stage_evidence']} if (
            include_payload and isinstance(data,dict) and set(data) == {'archived_scene_stage_evidence'}
        ) else {}
    if kind == 'auto_fact_state_origin':
        return {'archived_auto_fact_state_origin': data['archived_auto_fact_state_origin']} if (
            include_payload and isinstance(data, dict) and set(data) == {'archived_auto_fact_state_origin'}
        ) else {}
    if kind == 'chapter_audit_evidence':
        return {'archived_chapter_audit_evidence': data['archived_chapter_audit_evidence']} if (
            include_payload and isinstance(data, dict) and set(data) == {'archived_chapter_audit_evidence'}
        ) else {}
    if kind == 'semantic_auto_carry':
        return {'archived_semantic_auto_carry': data['archived_semantic_auto_carry']} if (
            include_payload and isinstance(data, dict) and set(data) == {'archived_semantic_auto_carry'}
        ) else {}
    if kind == 'literary_carry':
        return {'archived_literary_carry': data['archived_literary_carry']} if (
            include_payload and isinstance(data, dict) and set(data) == {'archived_literary_carry'}
        ) else {}
    if kind == "stage_attempt":
        return {"archived_stage_attempt": data["archived_stage_attempt"]} if (
            include_payload and isinstance(data, dict) and set(data) == {"archived_stage_attempt"}
        ) else {}
    if kind == "semantic_pair":
        return {"archived_semantic_pair": data["archived_semantic_pair"]} if (
            include_payload and isinstance(data, dict) and set(data) == {"archived_semantic_pair"}
        ) else {}
    if kind == "review_reuse":
        return {"archived_review_reuse": data["archived_review_reuse"]} if (
            include_payload and isinstance(data, dict) and set(data) == {"archived_review_reuse"}
        ) else {}
    if kind == "review_reuse_intent":
        return {"archived_review_reuse_intent": data["archived_review_reuse_intent"]} if (
            include_payload and isinstance(data, dict) and set(data) == {"archived_review_reuse_intent"}
        ) else {}
    if kind == 'review_reuse_chain_intent':
        return {'archived_review_reuse_chain_intent': data['archived_review_reuse_chain_intent']} if (
            include_payload and isinstance(data,dict) and set(data) == {'archived_review_reuse_chain_intent'}
        ) else {}
    if kind in {"scene_disclosure", "scene_triage"}:
        key = "archived_scene_disclosure_bundle" if kind == "scene_disclosure" else "archived_scene_triage_bundle"
        return {key: data[key]} if (
            include_payload and isinstance(data, dict) and set(data) == {key}
        ) else {}
    if kind == "chapter_finding_review":
        # Original IDs and signed-by-hash snapshots are inert historical data.
        # Their structure is replay-validated by archive_full before import.
        return {"archived_chapter_finding_bundle": data["archived_chapter_finding_bundle"]} if (
            include_payload and isinstance(data, dict) and set(data) == {"archived_chapter_finding_bundle"}
        ) else {}
    fields = {
        "run": {
            "origin_ref",
            "scene_id",
            "branch_id",
            "operation",
            "status",
            "created_at",
            "stage",
        },
        "campaign": {
            "origin_ref",
            "run_ref",
            "audit_ref",
            "chapter_id",
            "branch_id",
            "scene_ids",
            "operation",
            "status",
            "cursor",
            "created_at",
        },
        "chapter_audit": {
            "origin_ref",
            "chapter_id",
            "branch_id",
            "status",
            "created_at",
            "manifest_sha256",
            "provider",
            "model",
            "audit_phase", "primary_status", "primary_error", "verification_status",
            "verification_provider", "verification_model",
            "reasoning_effort", "verification_reasoning_effort",
            "quote_protocol", "verification_quote_protocol",
        } | AUDIT_CALL_HISTORY_FIELDS | {'call_provenance_status'},
    }
    if kind not in fields or not isinstance(data, dict):
        return {}
    scalar = lambda value: (
        value if value is None or isinstance(value, (str, int, float, bool)) else None
    )
    result = {k: scalar(data[k]) for k in fields[kind] if k in data and k != "scene_ids"}
    if kind == 'chapter_audit':
        # These are inert historical labels, not provider attestations.
        if any(key in result for key in AUDIT_CALL_HISTORY_FIELDS):
            result['call_provenance_status']='historical_unverified'
            validate_audit_call_metadata(result)
        else:
            result.pop('call_provenance_status',None)
    for key in ("reasoning_effort", "verification_reasoning_effort"):
        if key in result and result[key] != "high":
            del result[key]
    for key in ("quote_protocol", "verification_quote_protocol"):
        if key in result and result[key] != "chapter-passage-ids-v1":
            del result[key]
    if kind == "campaign":
        result["scene_ids"] = (
            [x for x in data.get("scene_ids", []) if isinstance(x, str)]
            if isinstance(data.get("scene_ids", []), list)
            else []
        )
    if kind == "run":
        for field, allowed in (
            ("providers", {"role", "provider", "model"}),
            ("steps", {"role", "status", "target_revision_id"}),
        ):
            entries = data.get(field, [])
            result[field] = (
                [
                    {k: scalar(v) for k, v in entry.items() if k in allowed}
                    for entry in entries
                    if isinstance(entry, dict)
                ]
                if isinstance(entries, list)
                else []
            )
    content = data.get("content")
    if include_payload and isinstance(content, dict):
        if kind == "run":
            entries = content.get("outputs", [])
            result["content"] = {
                "scene_text": scalar(content.get("scene_text")),
                "outputs": [
                    {k: scalar(v) for k, v in x.items() if k in {"role", "text"}}
                    for x in entries
                    if isinstance(x, dict)
                ]
                if isinstance(entries, list)
                else [],
            }
        elif kind == "campaign":
            result["content"] = {"instructions": scalar(content.get("instructions"))}
        else:
            entries = content.get("findings", [])
            result["content"] = {
                "summary": scalar(content.get("summary")),
                "findings": [
                    {
                        k: scalar(v)
                        for k, v in x.items()
                        if k
                        in {"severity", "category", "quote", "message", "suggestion", "revision_id"}
                    }
                    for x in entries
                    if isinstance(x, dict)
                ]
                if isinstance(entries, list)
                else [],
                "primary_report": safe_audit_evidence(content.get("primary_report")),
                "verification_report": safe_audit_evidence(content.get("verification_report")),
            }
    return result


def history_from_live(db, project_id, include_payload=False):
    # Resolve the registered model without coupling archive reads to the worker module.
    Run = Base.registry._class_registry["Run"]
    from .campaigns import Campaign
    from .chapter_audits import ChapterAudit

    rows = []
    for r in db.scalars(select(Run).where(Run.project_id == project_id)).all():
        bindings = r.routing.get("bindings", {}) if isinstance(r.routing, dict) else {}
        providers = [
            {"role": role, "provider": value.get("provider"), "model": value.get("model")}
            for role, value in bindings.items()
            if isinstance(value, dict)
        ]
        steps = [
            {
                "role": s.get("role"),
                "status": s.get("status"),
                "target_revision_id": s.get("target_revision_id"),
            }
            for s in r.steps
            if isinstance(s, dict)
        ]
        data = {
            "origin_ref": r.id,
            "scene_id": r.scene_id,
            "branch_id": r.source.get("branch_id"),
            "operation": r.kind,
            "status": r.status,
            "created_at": r.created_at,
            "stage": r.stage,
            "providers": providers,
            "steps": steps,
        }
        if include_payload:
            # Select content fields explicitly; never serialize connection/configuration,
            # authorization headers, model credentials, task keys or settings.
            data["content"] = {
                "scene_text": r.source.get("text"),
                "outputs": [
                    {"role": s.get("role"), "text": s.get("output")}
                    for s in r.steps
                    if isinstance(s, dict)
                    and s.get("role") in {"writer", "editor", "planner", "summarizer"}
                    and isinstance(s.get("output"), str)
                ],
            }
        rows.append({"id": uid(), "kind": "run", "data": data})
    for c in db.scalars(select(Campaign).where(Campaign.project_id == project_id)).all():
        data = {
            "origin_ref": c.id,
            "run_ref": c.job_id,
            "audit_ref": c.audit_id,
            "chapter_id": c.chapter_id,
            "branch_id": c.branch_id,
            "scene_ids": c.scene_ids,
            "operation": c.kind,
            "status": c.status,
            "cursor": c.cursor,
            "created_at": c.created_at,
        }
        if include_payload:
            data["content"] = {"instructions": c.instructions}
        rows.append({"id": uid(), "kind": "campaign", "data": data})
    for a in db.scalars(select(ChapterAudit).where(ChapterAudit.project_id == project_id)).all():
        data = {
            "origin_ref": a.id,
            "chapter_id": a.chapter_id,
            "branch_id": a.branch_id,
            "status": a.status,
            "created_at": a.created_at,
            "manifest_sha256": a.manifest_sha256,
            "provider": a.binding.get("provider"),
            "model": a.binding.get("model"),
            "reasoning_effort": a.binding.get("reasoning_effort"),
            "quote_protocol": a.binding.get("quote_protocol"),
            "audit_phase": a.audit_phase,
            "primary_status": a.primary_status,
            "primary_error": a.primary_error,
            "verification_status": a.verification_status,
            "verification_provider": (a.verification_binding or {}).get("provider"),
            "verification_model": (a.verification_binding or {}).get("model"),
            "verification_reasoning_effort": (a.verification_binding or {}).get("reasoning_effort"),
            "verification_quote_protocol": (a.verification_binding or {}).get("quote_protocol"),
        }
        for phase, raw in (('primary', a.primary_report or (a.report if a.audit_phase == 'primary' else None)),
                           ('verification', a.verification_report or (a.report if a.audit_phase == 'verification' else None))):
            if isinstance(raw,dict):
                for field in _AUDIT_CALL_FIELDS:
                    value=raw.get(field)
                    if value is not None:
                        data[f'{phase}_{field}']=value
        if any(key in data for key in AUDIT_CALL_HISTORY_FIELDS):
            data['call_provenance_status']='historical_unverified'
            validate_audit_call_metadata(data)
        if include_payload:
            # Report metadata is structured; pick the known content fields only.
            report = a.primary_report or a.report or {}
            data["content"] = {
                "summary": report.get("summary"),
                "findings": [
                    {
                        "severity": v.get("severity"),
                        "category": v.get("category"),
                        "quote": v.get("quote"),
                        "message": v.get("message"),
                        "suggestion": v.get("suggestion"),
                        "revision_id": v.get("revision_id"),
                    }
                    for v in report.get("findings", [])
                    if isinstance(v, dict)
                ],
                "primary_report": safe_audit_evidence(report),
                "verification_report": safe_audit_evidence(a.verification_report or (a.report if a.audit_phase == "verification" else None)),
            }
        rows.append({"id": uid(), "kind": "chapter_audit", "data": data})
    return jsonable_encoder(rows)


@router.get("/projects/{project_id}/history")
def list_history(project_id: str, db: Session = Depends(get_db)):
    project(db, project_id)
    result = [
        {"id": r.id, "kind": r.kind, "data": r.data, "read_only": True}
        for r in db.scalars(
            select(ArchiveHistory).where(ArchiveHistory.project_id == project_id)
        ).all()
    ]
    from .archived_decisions import ArchivedDecision

    result.extend(
        {"id": row.id, "kind": "extraction_decision", "read_only": True,
         "data": {"scene_id": row.scene_id, "revision_id": row.revision_id,
                  "fact_id": row.fact_id, "status": "restored_unverified",
                  "provenance": row.provenance}}
        for row in db.scalars(select(ArchivedDecision).where(
            ArchivedDecision.project_id == project_id
        )).all()
    )
    return result
