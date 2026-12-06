"""Append-only correspondence of original canon to a reviewed revision.

Records are historical evidence. They do not themselves authorize accepting
the new revision or reusing a validation, especially after archive restore.
"""

from sqlalchemy import JSON, ForeignKey, String, UniqueConstraint, event
from sqlalchemy.orm import Mapped, mapped_column

from .db import Base


class CanonFactLink(Base):
    __tablename__ = 'canon_fact_revision_links'
    __table_args__ = (UniqueConstraint('project_id', 'before_report_id', 'after_report_id',
                                       name='uq_canon_fact_revision_reports'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey('literature_projects.id'), index=True)
    scene_id: Mapped[str] = mapped_column(ForeignKey('literature_scenes.id'), index=True)
    before_revision_id: Mapped[str] = mapped_column(ForeignKey('literature_revisions.id'))
    after_revision_id: Mapped[str] = mapped_column(ForeignKey('literature_revisions.id'))
    before_report_id: Mapped[str] = mapped_column(ForeignKey('literature_validations.id'))
    after_report_id: Mapped[str] = mapped_column(ForeignKey('literature_validations.id'))
    evidence: Mapped[dict] = mapped_column(JSON)
    evidence_sha256: Mapped[str] = mapped_column(String(64))


@event.listens_for(CanonFactLink, 'before_update')
@event.listens_for(CanonFactLink, 'before_delete')
def _immutable(*_args):
    raise ValueError('Canon fact revision evidence is immutable')


def verify_archive_record(row, data, revisions, reports, commits, facts):
    """Check internal consistency only; imported provenance remains historical."""
    from types import SimpleNamespace
    from . import literature, semantic_guard_bundle
    from .canon_fact_correspondence import match

    evidence = row.evidence
    if (not isinstance(evidence, dict)
        or set(evidence) != {'version', 'project_id', 'scene_id', 'source_commit_id', 'pairs',
                             'before_review', 'after_review'}
        or evidence['version'] != 'canon-fact-correspondence-v1'
        or evidence['project_id'] != data.source_project_id or evidence['scene_id'] != row.scene_id
        or row.evidence_sha256 != literature.manifest_hash(evidence)):
        raise ValueError('Повреждена связь фактов и ревизий')
    before, after = revisions.get(row.before_revision_id), revisions.get(row.after_revision_id)
    old_report, new_report = reports.get(row.before_report_id), reports.get(row.after_report_id)
    commit = commits.get(evidence['source_commit_id'])
    if (not before or not after or not old_report or not new_report or not commit
        or before.scene_id != row.scene_id or after.scene_id != row.scene_id
        or commit.scene_id != row.scene_id or commit.revision_id != before.id
        or commit.validation_id != old_report.id or old_report.revision_id != before.id
        or new_report.revision_id != after.id):
        raise ValueError('Не найдены исходные доказательства связи фактов')
    old_bundle, new_bundle = evidence['before_review'], evidence['after_review']
    semantic_guard_bundle.verify(old_bundle, data.source_project_id, before, old_report)
    semantic_guard_bundle.verify(new_bundle, data.source_project_id, after, new_report)
    comparison = semantic_guard_bundle.compare(old_bundle, new_bundle, data.source_project_id, before, after)
    if (comparison['extracted_fact_values_match'] is not True or comparison['context_bytes_match'] is not True
        or comparison['within_five_percent'] is not True):
        raise ValueError('Не совпадают проверенные извлечения или контекст')
    old_ids, new_ids = old_report.coverage.get('canon_fact_ids'), new_report.coverage.get('canon_fact_ids')
    if (not isinstance(old_ids, list) or not isinstance(new_ids, list)
        or len(set(old_ids)) != len(old_ids) or len(set(new_ids)) != len(new_ids)
        or set(commit.fact_ids) != set(old_ids) or len(commit.fact_ids) != len(old_ids)):
        raise ValueError('Не совпадают факты принятой ревизии')
    if any(identifier not in facts for identifier in old_ids + new_ids):
        raise ValueError('Не найден факт в связи ревизий')
    def as_fact(identifier):
        return SimpleNamespace(**facts[identifier].model_dump(), project_id=data.source_project_id)
    old_facts, new_facts = [as_fact(item) for item in old_ids], [as_fact(item) for item in new_ids]
    pairs = match(data.source_project_id, before, after, old_facts, new_facts)
    if pairs != evidence['pairs']:
        raise ValueError('Цитаты не соответствуют фактам связи')
    for bundle in (old_bundle, new_bundle):
        for item in bundle['proposals']:
            fact = facts.get(item['id'])
            if (not fact or item['project_id'] != data.source_project_id
                or any(getattr(fact, key, None) != value for key, value in item.items()
                       if key != 'project_id')):
                raise ValueError('История проверки не совпадает с фактами')
    return {'status': 'historical_unverified', 'can_reuse_checks': False}
