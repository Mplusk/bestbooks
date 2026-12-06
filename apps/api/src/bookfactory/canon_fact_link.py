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


def verify_archive_record(row, data, revisions, reports, commits, facts, links=None, trail=()):
    """Check internal consistency only; imported provenance remains historical."""
    from types import SimpleNamespace
    from . import literature, semantic_guard_bundle
    from .canon_fact_correspondence import match, match_carried

    evidence = row.evidence
    if row.id in trail or len(trail) >= 100:
        raise ValueError('Циклическая или слишком длинная цепочка фактов')
    trail = (*trail, row.id)
    v2 = isinstance(evidence, dict) and evidence.get('version') == 'canon-fact-correspondence-v2'
    keys = {'version', 'project_id', 'scene_id', 'source_commit_id', 'pairs', 'before_review', 'after_review'}
    if v2:
        keys.add('predecessor_link_id')
    if (not isinstance(evidence, dict)
        or set(evidence) != keys
        or evidence['version'] not in {'canon-fact-correspondence-v1','canon-fact-correspondence-v2'}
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
        or not isinstance(commit.fact_ids, list) or len(set(commit.fact_ids)) != len(commit.fact_ids)):
        raise ValueError('Не совпадают факты принятой ревизии')
    if any(identifier not in facts for identifier in old_ids + new_ids + commit.fact_ids):
        raise ValueError('Не найден факт в связи ревизий')
    def as_fact(identifier):
        return SimpleNamespace(**facts[identifier].model_dump(), project_id=data.source_project_id)
    new_facts = [as_fact(item) for item in new_ids]
    if v2:
        predecessor = (links or {}).get(evidence.get('predecessor_link_id'))
        if (not predecessor or predecessor.scene_id != row.scene_id
            or predecessor.after_revision_id != before.id or predecessor.after_report_id != old_report.id):
            raise ValueError('Не найдена предшествующая связь фактов')
        verify_archive_record(predecessor, data, revisions, reports, commits, facts, links, trail)
        earlier = predecessor.evidence['pairs']
        if (not isinstance(earlier, list) or any(not isinstance(item, dict) for item in earlier)
            or {item.get('fact_id') for item in earlier} != set(commit.fact_ids)
            or {item.get('proposal_id') for item in earlier} != set(old_ids)
            or len(earlier) != len(commit.fact_ids) or len(earlier) != len(old_ids)):
            raise ValueError('Не совпадают факты предшествующей ревизии')
        pairs = match_carried(data.source_project_id, before, after,
            [as_fact(item) for item in commit.fact_ids], [as_fact(item) for item in old_ids], new_facts, earlier)
    else:
        if set(commit.fact_ids) != set(old_ids) or len(commit.fact_ids) != len(old_ids):
            raise ValueError('Не совпадают факты принятой ревизии')
        pairs = match(data.source_project_id, before, after, [as_fact(item) for item in old_ids], new_facts)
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


def checked_facts(db, row):
    """Recheck a stored link against current immutable revisions and facts.

    This checks correspondence, not whether a restored model call happened.
    Callers that accept a revision must additionally recheck the original live
    reviews and current source. No unsupported dependency is silently omitted.
    """
    from types import SimpleNamespace
    from . import literature
    from .branches import CanonCommit

    def reject():
        raise ValueError('Не подтверждена связь принятого факта с ревизией')
    chain, revisions, reports, commits, identifiers = {}, {}, {}, {}, set()
    cursor = row
    while cursor:
        if (cursor.id in chain or len(chain) >= 100 or cursor.project_id != row.project_id
            or cursor.scene_id != row.scene_id or not isinstance(cursor.evidence, dict)):
            reject()
        chain[cursor.id] = cursor
        before = db.get(literature.Revision, cursor.before_revision_id)
        after = db.get(literature.Revision, cursor.after_revision_id)
        old_report = db.get(literature.Validation, cursor.before_report_id)
        new_report = db.get(literature.Validation, cursor.after_report_id)
        commit = db.get(CanonCommit, cursor.evidence.get('source_commit_id'))
        if (not before or not after or not old_report or not new_report or not commit
            or commit.project_id != row.project_id or commit.scene_id != row.scene_id
            or old_report.project_id != row.project_id or new_report.project_id != row.project_id):
            reject()
        revisions.update({before.id:before, after.id:after})
        reports.update({old_report.id:old_report, new_report.id:new_report})
        commits[commit.id] = commit
        snapshots = [cursor.evidence.get('before_review'), cursor.evidence.get('after_review')]
        if any(not isinstance(bundle, dict) or not isinstance(bundle.get('proposals'), list)
               for bundle in snapshots):
            reject()
        for bundle in snapshots:
            for item in bundle['proposals']:
                if not isinstance(item, dict) or not isinstance(item.get('id'), str):
                    reject()
                identifiers.add(item['id'])
        pairs = cursor.evidence.get('pairs')
        if not isinstance(pairs, list):
            reject()
        for pair in pairs:
            if not isinstance(pair, dict) or not isinstance(pair.get('fact_id'), str):
                reject()
            identifiers.add(pair['fact_id'])
        predecessor = cursor.evidence.get('predecessor_link_id')
        cursor = db.get(CanonFactLink, predecessor) if predecessor else None
        if predecessor and not cursor:
            reject()

    class FactView:
        def __init__(self, value): self._row = value
        def __getattr__(self, name): return getattr(self._row, name)
        def model_dump(self):
            return {key: getattr(self._row, key) for key in (
                'id','subject','predicate','value','source_type','status','source_revision_id',
                'quote','quote_sha256','start_offset','end_offset','modality','holder','basis_event_id')}

    fact_map = {}
    for identifier in identifiers:
        fact = db.get(literature.Fact, identifier)
        if not fact or fact.project_id != row.project_id:
            reject()
        fact_map[identifier] = FactView(fact)
    verify_archive_record(row, SimpleNamespace(source_project_id=row.project_id),
        revisions, reports, commits, fact_map, chain)
    return [fact_map[pair['fact_id']]._row for pair in row.evidence['pairs']]


def require_no_active_carry(db, project_id, revision_id):
    """Block operations which do not yet preserve the carried canonical facts."""
    from fastapi import HTTPException
    from sqlalchemy import select
    if revision_id and db.scalar(select(CanonFactLink.id).where(
        CanonFactLink.project_id == project_id, CanonFactLink.after_revision_id == revision_id).limit(1)):
        raise HTTPException(409, 'Для этой ревизии требуется отдельное сохранение связей фактов')


def require_fact_not_carried(db, project_id, fact_id):
    from fastapi import HTTPException
    from sqlalchemy import select
    from .literature import Scene
    if not fact_id:
        return
    rows = db.scalars(select(CanonFactLink).where(CanonFactLink.project_id == project_id)).all()
    for row in rows:
        scene = db.get(Scene, row.scene_id)
        if not scene or scene.accepted_revision_id != row.after_revision_id:
            continue
        cursor, visited = row, set()
        while cursor:
            if cursor.id in visited or len(visited) >= 100 or cursor.project_id != project_id:
                raise HTTPException(409, 'Не подтверждены перенесённые факты')
            visited.add(cursor.id)
            pairs = cursor.evidence.get('pairs') if isinstance(cursor.evidence, dict) else None
            if (not isinstance(pairs, list) or not pairs
                or any(not isinstance(pair, dict) or not isinstance(pair.get('fact_id'), str)
                       or not isinstance(pair.get('proposal_id'), str) for pair in pairs)):
                raise HTTPException(409, 'Не подтверждены перенесённые факты')
            if any(fact_id in (pair['fact_id'], pair['proposal_id']) for pair in pairs):
                raise HTTPException(409, 'Изменение перенесённого факта пока недоступно')
            predecessor = cursor.evidence.get('predecessor_link_id')
            cursor = db.get(CanonFactLink, predecessor) if predecessor else None
            if predecessor and not cursor:
                raise HTTPException(409, 'Не подтверждены перенесённые факты')


def acceptance_facts(db, project_id, scene_id, before, after, report, branch, expected_ids):
    """Authorize only a live, current, fully checked, previously recorded pair."""
    from sqlalchemy import select
    from . import literature, semantic_diff_guard, semantic_guard_bundle
    from .branches import CanonCommit

    # State origins are introduced by a separate migration. Their complete
    # cross-revision lineage needs its own integration proof before transfer.
    try:
        from .auto_fact_state_origin import AutoFactStateOrigin
    except ModuleNotFoundError as exc:
        if exc.name != 'bookfactory.auto_fact_state_origin':
            raise
    else:
        if db.scalar(select(AutoFactStateOrigin.id).where(
            AutoFactStateOrigin.project_id == project_id,
            AutoFactStateOrigin.fact_id.in_(expected_ids)).limit(1)):
            raise ValueError('Перенос автоматически принятого состояния пока не подтверждён')

    rows = db.scalars(select(CanonFactLink).where(CanonFactLink.project_id == project_id,
        CanonFactLink.scene_id == scene_id, CanonFactLink.before_revision_id == before.id,
        CanonFactLink.after_revision_id == after.id, CanonFactLink.after_report_id == report.id)).all()
    if len(rows) != 1:
        raise ValueError('Не найдена единственная связь фактов')
    row = rows[0]
    facts = checked_facts(db, row)
    if {fact.id for fact in facts} != set(expected_ids) or len(facts) != len(expected_ids):
        raise ValueError('Состав принятого канона изменился')
    comparison = semantic_diff_guard.assess(db, project_id, scene_id, before, after,
                                             row.before_report_id, row.after_report_id)
    if comparison.get('observation') != 'matching_reviewed_extractions':
        raise ValueError('Исходные проверки или контекст изменились')
    old_run, _ = semantic_diff_guard._review(db, project_id, scene_id, before, row.before_report_id)
    new_run, _ = semantic_diff_guard._review(db, project_id, scene_id, after, row.after_report_id)
    if (semantic_guard_bundle.capture(db, old_run, db.get(literature.Validation, row.before_report_id))
        != row.evidence['before_review'] or semantic_guard_bundle.capture(db, new_run, report)
        != row.evidence['after_review']):
        raise ValueError('Снимки проверок изменились')
    cursor, visited, source = branch.canon_head_id, set(), None
    while cursor:
        if cursor in visited:
            raise ValueError('Повреждена история канона')
        visited.add(cursor)
        node = db.get(CanonCommit, cursor)
        if not node or node.project_id != project_id or node.branch_id != branch.id:
            raise ValueError('Повреждена история канона')
        if node.scene_id == scene_id:
            source = node
            break
        cursor = node.parent_id
    if (not source or source.id != row.evidence['source_commit_id']
        or source.revision_id != before.id or set(source.fact_ids or []) != set(expected_ids)):
        raise ValueError('Исходный commit канона изменился')
    return row, facts


def visible_carry_facts(db, project_id, branch, revisions):
    """Resolve carried canon from the current main-chain commits, fail closed."""
    from fastapi import HTTPException
    from sqlalchemy import select
    from . import literature
    from .branches import CanonCommit

    if not revisions:
        return []
    links = db.scalars(select(CanonFactLink).where(CanonFactLink.project_id == project_id,
        CanonFactLink.after_revision_id.in_(revisions))).all()
    if not branch.is_main:
        if links:
            from .branches import BranchHead, main_branch
            parent = main_branch(db, project_id)
            if (branch.parent_id != parent.id or not branch.canon_head_id
                or branch.canon_head_id != parent.canon_head_id or not isinstance(branch.parent_snapshot, dict)):
                raise HTTPException(409, 'Снимок рабочей ветки отличается от проверенного канона')
            for link in links:
                work_head = db.get(BranchHead, (branch.id, link.scene_id))
                main_head = db.get(BranchHead, (parent.id, link.scene_id))
                baseline = branch.parent_snapshot.get(link.scene_id)
                if (not work_head or not main_head or not isinstance(baseline, dict)
                    or baseline.get('accepted_revision_id') != link.after_revision_id
                    or work_head.accepted_revision_id != link.after_revision_id
                    or main_head.accepted_revision_id != link.after_revision_id):
                    raise HTTPException(409, 'Снимок рабочей ветки отличается от проверенного канона')
            return visible_carry_facts(db, project_id, parent, revisions)
        return []
    wanted = {}
    for identifier in set(revisions):
        revision = db.get(literature.Revision, identifier)
        scene = db.get(literature.Scene, revision.scene_id) if revision else None
        if (not revision or not scene or scene.project_id != project_id
            or revision.scene_id in wanted and wanted[revision.scene_id] != identifier):
            raise HTTPException(409, 'Не подтверждены принятые ревизии')
        wanted[revision.scene_id] = identifier
    latest, cursor, visited = {}, branch.canon_head_id, set()
    while cursor:
        if cursor in visited:
            raise HTTPException(409, 'Повреждена история канона')
        visited.add(cursor)
        node = db.get(CanonCommit, cursor)
        if not node or node.project_id != project_id or node.branch_id != branch.id:
            raise HTTPException(409, 'Повреждена история канона')
        if node.scene_id in wanted and node.scene_id not in latest:
            latest[node.scene_id] = node
        cursor = node.parent_id
    result = []
    for scene_id, revision_id in wanted.items():
        node = latest.get(scene_id)
        related = [link for link in links if link.after_revision_id == revision_id]
        if not node:
            if related:
                raise HTTPException(409, 'Нет подтверждённого commit для перенесённых фактов')
            continue
        if node.revision_id != revision_id or not isinstance(node.fact_ids, list):
            raise HTTPException(409, 'Версия сцены не совпадает с историей канона')
        facts = [db.get(literature.Fact, identifier) for identifier in node.fact_ids]
        if any(not fact or fact.project_id != project_id for fact in facts):
            raise HTTPException(409, 'Не найдены факты принятой сцены')
        has_foreign_revision = any(fact.source_revision_id is not None
                                   and fact.source_revision_id != revision_id for fact in facts)
        if not has_foreign_revision:
            continue
        candidates = [link for link in related if link.after_report_id == node.validation_id]
        if len(candidates) != 1:
            raise HTTPException(409, 'Нет единственной связи перенесённых фактов')
        try:
            carried = checked_facts(db, candidates[0])
            if (len(carried) != len(node.fact_ids) or
                {fact.id for fact in carried} != set(node.fact_ids)):
                raise ValueError('Состав канона изменился')
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise HTTPException(409, 'Не подтверждены перенесённые факты') from exc
        result.extend(carried)
    return result


def verify_archived_canon_chain(commits, links, branch, scene_id, origin, fact_id):
    """Follow an already-verified fact through each accepted revision.

    The caller must independently verify every link, its reports and portable
    provider evidence. This helper checks chain topology and snapshots only.
    """
    cursor, visited, expected_revision = branch.canon_head_id, set(), None
    while cursor:
        if cursor in visited:
            raise ValueError('Циклическая цепочка канона состояния')
        visited.add(cursor)
        node = commits.get(cursor)
        if not node or node.branch_id != origin.branch_id or not isinstance(node.snapshot, dict):
            raise ValueError('Цепочка канона состояния повреждена')
        snapshot = node.snapshot.get(scene_id)
        if not isinstance(snapshot, dict):
            raise ValueError('Нет снимка сцены в цепочке состояния')
        revision_id = snapshot.get('accepted_revision_id')
        if expected_revision is None:
            expected_revision = revision_id
        if revision_id != expected_revision:
            raise ValueError('Необъяснимое изменение ревизии состояния')
        if node.scene_id == scene_id:
            if node.revision_id != expected_revision or fact_id not in node.fact_ids:
                raise ValueError('Состояние потеряно в цепочке канона')
        if node.id == origin.id:
            if expected_revision != origin.revision_id or node.scene_id != scene_id:
                raise ValueError('Исходная ревизия состояния изменилась')
            return True
        if node.scene_id == scene_id and node.revision_id != origin.revision_id:
            candidates = [link for link in links if link.scene_id == scene_id
                and link.after_revision_id == node.revision_id and link.after_report_id == node.validation_id]
            if (len(candidates) != 1 or not isinstance(candidates[0].evidence, dict)
                or not isinstance(candidates[0].evidence.get('pairs'), list)
                or sum(isinstance(pair,dict) and pair.get('fact_id') == fact_id
                       for pair in candidates[0].evidence['pairs']) != 1):
                raise ValueError('Нет подтверждённого звена состояния')
            expected_revision = candidates[0].before_revision_id
        cursor = node.parent_id
    raise ValueError('Не найден исходный commit состояния')
