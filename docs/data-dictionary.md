# Словарь данных

Физические имена, типы PostgreSQL, обязательность и ссылки ниже получены из тех же SQLAlchemy-моделей, с которыми Alembic сравнивает рабочую схему. Ограничения, индексы и история изменений описаны в [миграциях](../apps/api/alembic/versions).

## Связи таблиц

<details><summary>Диаграмма внешних ключей</summary>

```mermaid
erDiagram
    accepted_candidate_resolutions
    anchor_disclosure_archive
    anchor_disclosure_continuations
    anchor_disclosure_local_certificates
    anchor_disclosure_tasks
    archive_history
    archived_candidate_resolutions
    archived_decision_canon
    archived_decision_events
    archived_extraction_decisions
    archived_omission_proposals
    auto_fact_state_origins
    batch_disclosure_intents
    batch_disclosure_releases
    batch_disclosure_results
    batch_disclosure_tasks
    batch_disclosure_wires
    batch_writer_fence_releases
    batch_writer_fences
    book_autopilot_runs
    canon_change_requests
    canon_fact_revision_links
    canon_revalidations
    capability_revisions
    chapter_audit_evidence
    chapter_finding_reviews
    decision_canon_events
    decision_canon_provenance
    editorial_events
    editorial_runs
    external_origin_reviews
    extraction_decisions
    file_objects
    historical_book_sources
    issue_records
    issue_runs
    issue_source_links
    literary_carry_records
    literary_decisions
    literary_diagnostics
    literature_book_audits
    literature_book_releases
    literature_books
    literature_branch_heads
    literature_branches
    literature_campaigns
    literature_canon_commits
    literature_chapter_audits
    literature_chapter_scenes
    literature_chapters
    literature_facts
    literature_planning_documents
    literature_projects
    literature_restore_attestations
    literature_revisions
    literature_scenes
    literature_validations
    login_credentials
    login_limits
    lqe_resume_links
    model_catalog
    omission_canon_provenance
    omission_proposals
    omission_review_provenance
    protected_passages
    provider_connections
    publication_evidence
    quality_evaluations
    restored_evidence
    retrieval_builds
    retrieval_chunks
    retrieval_vectors
    routing_revisions
    scene_disclosure_tasks
    scene_inplace_resume_decisions
    scene_local_checkpoints
    scene_pipeline_intents
    scene_resume_intents
    scene_stage_evidence
    semantic_auto_carry_attempts
    semantic_pair_releases
    semantic_pair_tasks
    specialist_source_fence_releases
    specialist_source_fences
    stage_attempt_dispatches
    stage_attempt_plans
    stage_checkpoints
    stage_reuse_chain_intents
    stage_reuse_decisions
    stage_reuse_intents
    storyline_deadlines
    style_card_revisions
    style_confirmation_evidence
    style_confirmation_releases
    style_confirmation_tasks
    text_ru_checks
    text_suggestion_tasks
    workspace_config_revisions
    world_assertion_time_anchors
    world_entities
    world_events
    world_scene_scopes
    literature_facts ||--o{ accepted_candidate_resolutions : "fact_id"
    literature_projects ||--o{ accepted_candidate_resolutions : "project_id"
    literature_revisions ||--o{ accepted_candidate_resolutions : "revision_id"
    editorial_runs ||--o{ accepted_candidate_resolutions : "run_id"
    literature_scenes ||--o{ accepted_candidate_resolutions : "scene_id"
    accepted_candidate_resolutions |o--o{ accepted_candidate_resolutions : "supersedes_id"
    anchor_disclosure_tasks ||--o{ anchor_disclosure_continuations : "child_task_id"
    literature_projects ||--o{ anchor_disclosure_continuations : "project_id"
    anchor_disclosure_tasks ||--o{ anchor_disclosure_continuations : "source_task_id"
    world_assertion_time_anchors ||--o{ anchor_disclosure_local_certificates : "anchor_id"
    literature_projects ||--o{ anchor_disclosure_local_certificates : "project_id"
    literature_revisions ||--o{ anchor_disclosure_local_certificates : "revision_id"
    literature_scenes ||--o{ anchor_disclosure_local_certificates : "scene_id"
    literature_canon_commits ||--o{ anchor_disclosure_local_certificates : "source_canon_head_id"
    anchor_disclosure_tasks ||--o{ anchor_disclosure_local_certificates : "task_id"
    world_assertion_time_anchors ||--o{ anchor_disclosure_tasks : "anchor_id"
    literature_projects ||--o{ anchor_disclosure_tasks : "project_id"
    literature_revisions ||--o{ anchor_disclosure_tasks : "revision_id"
    literature_scenes ||--o{ anchor_disclosure_tasks : "scene_id"
    literature_projects ||--o{ archive_history : "project_id"
    literature_facts ||--o{ archived_candidate_resolutions : "fact_id"
    literature_projects ||--o{ archived_candidate_resolutions : "project_id"
    literature_revisions ||--o{ archived_candidate_resolutions : "revision_id"
    literature_scenes ||--o{ archived_candidate_resolutions : "scene_id"
    literature_facts ||--o{ archived_decision_canon : "accepted_fact_id"
    literature_canon_commits ||--o{ archived_decision_canon : "commit_id"
    archived_extraction_decisions ||--o{ archived_decision_canon : "decision_id"
    literature_facts ||--o{ archived_decision_canon : "original_fact_id"
    literature_projects ||--o{ archived_decision_canon : "project_id"
    literature_revisions ||--o{ archived_decision_canon : "revision_id"
    literature_scenes ||--o{ archived_decision_canon : "scene_id"
    literature_validations ||--o{ archived_decision_canon : "validation_id"
    world_entities ||--o{ archived_decision_events : "actor_entity_id"
    literature_canon_commits ||--o{ archived_decision_events : "commit_id"
    archived_extraction_decisions ||--o{ archived_decision_events : "decision_id"
    literature_facts ||--o{ archived_decision_events : "original_fact_id"
    literature_projects ||--o{ archived_decision_events : "project_id"
    literature_revisions ||--o{ archived_decision_events : "revision_id"
    literature_scenes ||--o{ archived_decision_events : "scene_id"
    literature_validations ||--o{ archived_decision_events : "validation_id"
    literature_facts ||--o{ archived_extraction_decisions : "fact_id"
    literature_projects ||--o{ archived_extraction_decisions : "project_id"
    literature_revisions ||--o{ archived_extraction_decisions : "revision_id"
    literature_scenes ||--o{ archived_extraction_decisions : "scene_id"
    world_entities ||--o{ archived_omission_proposals : "entity_id"
    world_entities |o--o{ archived_omission_proposals : "object_entity_id"
    literature_projects ||--o{ archived_omission_proposals : "project_id"
    world_entities |o--o{ archived_omission_proposals : "recipient_entity_id"
    literature_revisions ||--o{ archived_omission_proposals : "revision_id"
    literature_scenes ||--o{ archived_omission_proposals : "scene_id"
    literature_validations ||--o{ archived_omission_proposals : "validation_id"
    literature_chapter_audits ||--o{ auto_fact_state_origins : "audit_id"
    literature_canon_commits ||--o{ auto_fact_state_origins : "commit_id"
    literature_facts ||--o{ auto_fact_state_origins : "fact_id"
    literature_projects ||--o{ auto_fact_state_origins : "project_id"
    literature_validations ||--o{ auto_fact_state_origins : "validation_id"
    literature_projects ||--o{ batch_disclosure_intents : "project_id"
    editorial_runs ||--o{ batch_disclosure_intents : "run_id"
    editorial_runs ||--o{ batch_disclosure_intents : "source_run_id"
    literature_projects ||--o{ batch_disclosure_releases : "project_id"
    batch_disclosure_tasks ||--o{ batch_disclosure_releases : "task_id"
    batch_disclosure_intents ||--o{ batch_disclosure_results : "intent_id"
    literature_projects ||--o{ batch_disclosure_results : "project_id"
    batch_disclosure_intents ||--o{ batch_disclosure_tasks : "intent_id"
    literature_projects ||--o{ batch_disclosure_tasks : "project_id"
    literature_projects ||--o{ batch_disclosure_wires : "project_id"
    batch_disclosure_tasks ||--o{ batch_disclosure_wires : "task_id"
    batch_writer_fences ||--o{ batch_writer_fence_releases : "fence_id"
    literature_projects ||--o{ batch_writer_fences : "project_id"
    editorial_runs ||--o{ batch_writer_fences : "run_id"
    literature_books ||--o{ book_autopilot_runs : "book_id"
    literature_projects ||--o{ book_autopilot_runs : "project_id"
    literature_facts |o--o{ canon_change_requests : "old_id"
    literature_projects ||--o{ canon_change_requests : "project_id"
    literature_facts |o--o{ canon_change_requests : "proposed_id"
    literature_facts |o--o{ canon_change_requests : "result_id"
    literature_validations ||--o{ canon_fact_revision_links : "after_report_id"
    literature_revisions ||--o{ canon_fact_revision_links : "after_revision_id"
    literature_validations ||--o{ canon_fact_revision_links : "before_report_id"
    literature_revisions ||--o{ canon_fact_revision_links : "before_revision_id"
    literature_projects ||--o{ canon_fact_revision_links : "project_id"
    literature_scenes ||--o{ canon_fact_revision_links : "scene_id"
    canon_change_requests |o--o{ canon_revalidations : "change_id"
    literature_projects ||--o{ canon_revalidations : "project_id"
    literature_revisions ||--o{ canon_revalidations : "revision_id"
    editorial_runs |o--o{ canon_revalidations : "run_id"
    literature_scenes ||--o{ canon_revalidations : "scene_id"
    provider_connections ||--o{ capability_revisions : "connection_id"
    literature_chapter_audits ||--o{ chapter_audit_evidence : "audit_id"
    literature_projects ||--o{ chapter_audit_evidence : "project_id"
    literature_chapter_audits ||--o{ chapter_finding_reviews : "audit_id"
    literature_projects ||--o{ chapter_finding_reviews : "project_id"
    world_entities ||--o{ decision_canon_events : "actor_entity_id"
    literature_canon_commits ||--o{ decision_canon_events : "commit_id"
    extraction_decisions ||--o{ decision_canon_events : "decision_id"
    literature_facts ||--o{ decision_canon_events : "original_fact_id"
    literature_projects ||--o{ decision_canon_events : "project_id"
    literature_revisions ||--o{ decision_canon_events : "revision_id"
    literature_scenes ||--o{ decision_canon_events : "scene_id"
    literature_validations ||--o{ decision_canon_events : "validation_id"
    literature_facts ||--o{ decision_canon_provenance : "accepted_fact_id"
    literature_canon_commits ||--o{ decision_canon_provenance : "commit_id"
    extraction_decisions ||--o{ decision_canon_provenance : "decision_id"
    literature_facts ||--o{ decision_canon_provenance : "original_fact_id"
    literature_projects ||--o{ decision_canon_provenance : "project_id"
    literature_revisions ||--o{ decision_canon_provenance : "revision_id"
    literature_scenes ||--o{ decision_canon_provenance : "scene_id"
    literature_validations ||--o{ decision_canon_provenance : "validation_id"
    editorial_runs ||--o{ editorial_events : "run_id"
    literature_projects ||--o{ editorial_runs : "project_id"
    literature_scenes |o--o{ editorial_runs : "scene_id"
    literature_books ||--o{ external_origin_reviews : "book_id"
    literature_facts ||--o{ extraction_decisions : "fact_id"
    literature_projects ||--o{ extraction_decisions : "project_id"
    literature_revisions ||--o{ extraction_decisions : "revision_id"
    editorial_runs ||--o{ extraction_decisions : "run_id"
    literature_scenes ||--o{ extraction_decisions : "scene_id"
    extraction_decisions |o--o{ extraction_decisions : "supersedes_id"
    literature_projects ||--o{ file_objects : "project_id"
    literature_books ||--o{ historical_book_sources : "book_id"
    literature_projects ||--o{ historical_book_sources : "project_id"
    file_objects ||--o{ historical_book_sources : "source_file_id"
    literature_projects ||--o{ issue_records : "project_id"
    literature_scenes ||--o{ issue_records : "scene_id"
    issue_records ||--o{ issue_runs : "issue_id"
    editorial_runs ||--o{ issue_runs : "run_id"
    issue_records ||--o{ issue_source_links : "issue_id"
    literature_revisions ||--o{ issue_source_links : "revision_id"
    literature_chapter_audits ||--o{ literary_carry_records : "audit_id"
    literature_canon_commits ||--o{ literary_carry_records : "new_canon_head_id"
    literature_projects ||--o{ literary_carry_records : "project_id"
    literature_revisions |o--o{ literary_decisions : "result_id"
    literature_revisions ||--o{ literary_decisions : "revision_id"
    editorial_runs ||--o{ literary_decisions : "run_id"
    literature_books ||--o{ literary_diagnostics : "book_id"
    literature_books ||--o{ literature_book_audits : "book_id"
    literature_projects ||--o{ literature_book_audits : "project_id"
    literature_books ||--o{ literature_book_releases : "book_id"
    literature_canon_commits ||--o{ literature_book_releases : "canon_commit_id"
    literature_projects ||--o{ literature_book_releases : "project_id"
    literature_projects ||--o{ literature_books : "project_id"
    literature_branches ||--o{ literature_branch_heads : "branch_id"
    literature_scenes ||--o{ literature_branch_heads : "scene_id"
    literature_projects ||--o{ literature_branches : "project_id"
    literature_branches |o--o{ literature_campaigns : "branch_id"
    literature_chapters ||--o{ literature_campaigns : "chapter_id"
    literature_projects ||--o{ literature_campaigns : "project_id"
    literature_branches ||--o{ literature_canon_commits : "branch_id"
    literature_projects ||--o{ literature_canon_commits : "project_id"
    literature_revisions ||--o{ literature_canon_commits : "revision_id"
    literature_scenes ||--o{ literature_canon_commits : "scene_id"
    literature_validations ||--o{ literature_canon_commits : "validation_id"
    literature_branches ||--o{ literature_chapter_audits : "branch_id"
    literature_chapters ||--o{ literature_chapter_audits : "chapter_id"
    literature_projects ||--o{ literature_chapter_audits : "project_id"
    literature_chapters ||--o{ literature_chapter_scenes : "chapter_id"
    literature_scenes ||--o{ literature_chapter_scenes : "scene_id"
    literature_books ||--o{ literature_chapters : "book_id"
    literature_projects ||--o{ literature_chapters : "project_id"
    literature_projects ||--o{ literature_facts : "project_id"
    literature_projects ||--o{ literature_planning_documents : "project_id"
    literature_projects ||--o{ literature_restore_attestations : "project_id"
    literature_scenes ||--o{ literature_revisions : "scene_id"
    file_objects |o--o{ literature_revisions : "source_file_id"
    literature_books ||--o{ literature_scenes : "book_id"
    literature_projects ||--o{ literature_scenes : "project_id"
    literature_projects ||--o{ literature_validations : "project_id"
    literature_revisions ||--o{ literature_validations : "revision_id"
    literature_scenes ||--o{ literature_validations : "scene_id"
    editorial_runs ||--o{ lqe_resume_links : "origin_run_id"
    literature_projects ||--o{ lqe_resume_links : "project_id"
    editorial_runs ||--o{ lqe_resume_links : "run_id"
    literature_scenes ||--o{ lqe_resume_links : "scene_id"
    provider_connections ||--o{ model_catalog : "connection_id"
    literature_canon_commits ||--o{ omission_canon_provenance : "commit_id"
    literature_facts ||--o{ omission_canon_provenance : "fact_id"
    literature_projects ||--o{ omission_canon_provenance : "project_id"
    omission_review_provenance ||--o{ omission_canon_provenance : "proof_id"
    literature_revisions ||--o{ omission_canon_provenance : "revision_id"
    literature_scenes ||--o{ omission_canon_provenance : "scene_id"
    literature_projects ||--o{ omission_proposals : "project_id"
    literature_revisions ||--o{ omission_proposals : "revision_id"
    literature_scenes ||--o{ omission_proposals : "scene_id"
    literature_validations ||--o{ omission_proposals : "validation_id"
    literature_projects ||--o{ omission_review_provenance : "project_id"
    omission_proposals ||--o{ omission_review_provenance : "proposal_id"
    literature_validations ||--o{ omission_review_provenance : "review_report_id"
    literature_revisions ||--o{ omission_review_provenance : "revision_id"
    literature_scenes ||--o{ omission_review_provenance : "scene_id"
    literature_projects ||--o{ protected_passages : "project_id"
    literature_revisions ||--o{ protected_passages : "revision_id"
    literature_scenes ||--o{ protected_passages : "scene_id"
    literature_book_releases ||--o{ publication_evidence : "release_id"
    literature_projects ||--o{ restored_evidence : "project_id"
    literature_branches ||--o{ retrieval_builds : "branch_id"
    literature_projects ||--o{ retrieval_builds : "project_id"
    retrieval_builds ||--o{ retrieval_chunks : "build_id"
    literature_revisions ||--o{ retrieval_chunks : "revision_id"
    literature_scenes ||--o{ retrieval_chunks : "scene_id"
    retrieval_chunks ||--o{ retrieval_vectors : "chunk_id"
    literature_projects ||--o{ scene_disclosure_tasks : "project_id"
    literature_scenes ||--o{ scene_disclosure_tasks : "target_scene_id"
    literature_projects ||--o{ scene_inplace_resume_decisions : "project_id"
    editorial_runs ||--o{ scene_inplace_resume_decisions : "run_id"
    literature_projects ||--o{ scene_local_checkpoints : "project_id"
    editorial_runs ||--o{ scene_local_checkpoints : "run_id"
    literature_projects ||--o{ scene_pipeline_intents : "project_id"
    editorial_runs ||--o{ scene_pipeline_intents : "run_id"
    editorial_runs ||--o{ scene_resume_intents : "origin_run_id"
    literature_projects ||--o{ scene_resume_intents : "project_id"
    editorial_runs ||--o{ scene_resume_intents : "run_id"
    literature_chapter_audits ||--o{ semantic_auto_carry_attempts : "audit_id"
    literature_canon_commits ||--o{ semantic_auto_carry_attempts : "canon_head_id"
    literary_carry_records |o--o{ semantic_auto_carry_attempts : "carry_id"
    literature_projects ||--o{ semantic_auto_carry_attempts : "project_id"
    semantic_pair_tasks ||--o{ semantic_auto_carry_attempts : "task_id"
    literature_projects ||--o{ semantic_pair_releases : "project_id"
    semantic_pair_tasks ||--o{ semantic_pair_releases : "task_id"
    literature_projects ||--o{ semantic_pair_tasks : "project_id"
    literature_scenes ||--o{ semantic_pair_tasks : "scene_id"
    specialist_source_fences ||--o{ specialist_source_fence_releases : "fence_id"
    literature_projects ||--o{ specialist_source_fences : "project_id"
    editorial_runs ||--o{ specialist_source_fences : "run_id"
    stage_attempt_plans ||--o{ stage_attempt_dispatches : "plan_id"
    literature_projects ||--o{ stage_attempt_dispatches : "project_id"
    editorial_runs ||--o{ stage_attempt_dispatches : "run_id"
    literature_projects ||--o{ stage_attempt_plans : "project_id"
    editorial_runs ||--o{ stage_attempt_plans : "run_id"
    literature_projects ||--o{ stage_checkpoints : "project_id"
    editorial_runs ||--o{ stage_checkpoints : "run_id"
    stage_reuse_intents ||--o{ stage_reuse_chain_intents : "parent_intent_id"
    stage_attempt_plans ||--o{ stage_reuse_chain_intents : "plan_id"
    literature_projects ||--o{ stage_reuse_chain_intents : "project_id"
    editorial_runs ||--o{ stage_reuse_chain_intents : "run_id"
    literature_projects ||--o{ stage_reuse_decisions : "project_id"
    editorial_runs ||--o{ stage_reuse_decisions : "run_id"
    editorial_runs ||--o{ stage_reuse_intents : "origin_run_id"
    stage_attempt_plans ||--o{ stage_reuse_intents : "plan_id"
    literature_projects ||--o{ stage_reuse_intents : "project_id"
    editorial_runs ||--o{ stage_reuse_intents : "run_id"
    literature_books ||--o{ storyline_deadlines : "due_book_id"
    world_entities ||--o{ storyline_deadlines : "entity_id"
    literature_projects ||--o{ storyline_deadlines : "project_id"
    style_card_revisions |o--o{ style_card_revisions : "parent_id"
    literature_projects ||--o{ style_card_revisions : "project_id"
    style_confirmation_tasks ||--o{ style_confirmation_evidence : "task_id"
    style_confirmation_tasks ||--o{ style_confirmation_releases : "task_id"
    literature_projects ||--o{ style_confirmation_tasks : "project_id"
    editorial_runs ||--o{ style_confirmation_tasks : "run_id"
    literature_scenes ||--o{ style_confirmation_tasks : "scene_id"
    literature_books ||--o{ text_ru_checks : "book_id"
    literature_facts ||--o{ world_assertion_time_anchors : "fact_id"
    literature_projects ||--o{ world_assertion_time_anchors : "project_id"
    literature_revisions ||--o{ world_assertion_time_anchors : "revision_id"
    literature_scenes ||--o{ world_assertion_time_anchors : "scene_id"
    literature_projects ||--o{ world_entities : "project_id"
    world_events |o--o{ world_events : "basis_id"
    world_entities ||--o{ world_events : "entity_id"
    world_entities |o--o{ world_events : "holder_id"
    literature_projects ||--o{ world_events : "project_id"
    literature_planning_documents |o--o{ world_scene_scopes : "plan_id"
    world_entities |o--o{ world_scene_scopes : "pov_id"
    literature_projects ||--o{ world_scene_scopes : "project_id"
    literature_scenes ||--o{ world_scene_scopes : "scene_id"
```

</details>

## accepted_candidate_resolutions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `version` | INTEGER | нет | — |
| `supersedes_id` | VARCHAR(36) | да | accepted_candidate_resolutions.id |
| `operator` | VARCHAR(24) | нет | — |
| `disposition` | VARCHAR(32) | нет | — |
| `reason` | TEXT | нет | — |
| `snapshot` | JSON | нет | — |
| `snapshot_hash` | VARCHAR(64) | нет | — |
| `record_hash` | VARCHAR(64) | нет | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## anchor_disclosure_archive

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `seq` | INTEGER | нет | PK |
| `source_table` | VARCHAR(64) | нет | — |
| `payload` | JSON | нет | — |
| `archived_at` | INTEGER | нет | — |
| `imported` | BOOLEAN | нет | — |

## anchor_disclosure_continuations

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `source_task_id` | VARCHAR(36) | нет | anchor_disclosure_tasks.id |
| `child_task_id` | VARCHAR(36) | нет | anchor_disclosure_tasks.id |
| `request_key` | VARCHAR(128) | нет | — |
| `output_limit` | INTEGER | нет | — |
| `operator` | VARCHAR(24) | нет | — |
| `source_snapshot_hash` | VARCHAR(64) | нет | — |
| `first_result_hash` | VARCHAR(64) | нет | — |
| `source_terminal_hash` | VARCHAR(64) | нет | — |
| `created_at` | INTEGER | нет | — |

## anchor_disclosure_local_certificates

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `task_id` | VARCHAR(36) | нет | anchor_disclosure_tasks.id |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `anchor_id` | VARCHAR(36) | нет | world_assertion_time_anchors.id |
| `source_canon_head_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `payload` | JSON | нет | — |
| `certificate_sha256` | VARCHAR(64) | нет | — |
| `created_at` | INTEGER | нет | — |

## anchor_disclosure_tasks

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `anchor_id` | VARCHAR(36) | нет | world_assertion_time_anchors.id |
| `request_key` | VARCHAR(128) | нет | — |
| `body_hash` | VARCHAR(64) | нет | — |
| `status` | VARCHAR(32) | нет | — |
| `phase` | VARCHAR(16) | нет | — |
| `snapshot` | JSON | нет | — |
| `snapshot_hash` | VARCHAR(64) | нет | — |
| `first_result` | JSON | да | — |
| `second_result` | JSON | да | — |
| `error` | VARCHAR(500) | да | — |
| `lease` | INTEGER | нет | — |
| `fence` | INTEGER | нет | — |
| `due` | INTEGER | нет | — |
| `created_at` | INTEGER | нет | — |

## archive_history

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `kind` | VARCHAR(32) | нет | — |
| `data` | JSON | нет | — |

## archived_candidate_resolutions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `original` | JSON | нет | — |

## archived_decision_canon

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `commit_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `original_fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `decision_id` | VARCHAR(36) | нет | archived_extraction_decisions.id |
| `validation_id` | VARCHAR(36) | нет | literature_validations.id |
| `accepted_fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `evidence` | JSON | нет | — |
| `evidence_hash` | VARCHAR(64) | нет | — |
| `identity_bindings` | JSON | нет | — |

## archived_decision_events

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `commit_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `original_fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `decision_id` | VARCHAR(36) | нет | archived_extraction_decisions.id |
| `validation_id` | VARCHAR(36) | нет | literature_validations.id |
| `actor_entity_id` | VARCHAR(36) | нет | world_entities.id |
| `original` | JSON | нет | — |
| `actor_snapshot` | JSON | нет | — |

## archived_extraction_decisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `provenance` | JSON | нет | — |

## archived_omission_proposals

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `validation_id` | VARCHAR(36) | нет | literature_validations.id |
| `entity_id` | VARCHAR(36) | нет | world_entities.id |
| `object_entity_id` | VARCHAR(36) | да | world_entities.id |
| `recipient_entity_id` | VARCHAR(36) | да | world_entities.id |
| `canonical_refs` | JSON | нет | — |
| `original` | JSON | нет | — |

## auto_fact_state_origins

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `commit_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `validation_id` | VARCHAR(36) | нет | literature_validations.id |
| `audit_id` | VARCHAR(36) | нет | literature_chapter_audits.id |
| `snapshot` | JSON | нет | — |
| `snapshot_sha256` | VARCHAR(64) | нет | — |

## batch_disclosure_intents

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `source_run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `snapshot` | JSON | нет | — |
| `snapshot_sha256` | VARCHAR(64) | нет | — |

## batch_disclosure_releases

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `task_id` | VARCHAR(36) | нет | batch_disclosure_tasks.id |
| `fence` | INTEGER | нет | — |
| `attestation` | VARCHAR(2000) | нет | — |
| `created_at` | INTEGER | нет | — |

## batch_disclosure_results

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `intent_id` | VARCHAR(36) | нет | batch_disclosure_intents.id |
| `ordinal` | INTEGER | нет | — |
| `result` | JSON | нет | — |
| `result_sha256` | VARCHAR(64) | нет | — |

## batch_disclosure_tasks

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `intent_id` | VARCHAR(36) | нет | batch_disclosure_intents.id |
| `status` | VARCHAR(32) | нет | — |
| `ordinal` | INTEGER | нет | — |
| `fence` | INTEGER | нет | — |
| `lease` | INTEGER | нет | — |
| `error` | VARCHAR(500) | да | — |

## batch_disclosure_wires

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `task_id` | VARCHAR(36) | нет | batch_disclosure_tasks.id |
| `ordinal` | INTEGER | нет | — |
| `fence` | INTEGER | нет | — |
| `kind` | VARCHAR(16) | нет | — |
| `data` | JSON | нет | — |
| `data_sha256` | VARCHAR(64) | нет | — |

## batch_writer_fence_releases

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `fence_id` | VARCHAR(36) | нет | batch_writer_fences.id |
| `attestation` | VARCHAR(2000) | нет | — |

## batch_writer_fences

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `fence` | INTEGER | нет | — |
| `status` | VARCHAR(32) | нет | — |

## book_autopilot_runs

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `book_id` | VARCHAR(36) | нет | literature_books.id |
| `request_key` | VARCHAR(128) | нет | — |
| `body_hash` | VARCHAR(64) | нет | — |
| `status` | VARCHAR(32) | нет | — |
| `workflow_mode` | VARCHAR(24) | нет | — |
| `chapter_ids` | JSON | нет | — |
| `cursor` | INTEGER | нет | — |
| `attempt` | INTEGER | нет | — |
| `current_branch_id` | VARCHAR(36) | да | — |
| `current_campaign_id` | VARCHAR(36) | да | — |
| `book_audit_id` | VARCHAR(36) | да | — |
| `export_formats` | JSON | нет | — |
| `export_file_ids` | JSON | нет | — |
| `instructions` | TEXT | нет | — |
| `config_snapshot` | JSON | нет | — |
| `reason` | TEXT | да | — |
| `created_at` | INTEGER | нет | — |
| `updated_at` | INTEGER | нет | — |

## canon_change_requests

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `old_id` | VARCHAR(36) | да | literature_facts.id |
| `proposed_id` | VARCHAR(36) | да | literature_facts.id |
| `new_fact` | JSON | нет | — |
| `reason` | TEXT | нет | — |
| `base_hash` | VARCHAR(64) | нет | — |
| `impact` | JSON | нет | — |
| `status` | VARCHAR(24) | нет | — |
| `created_at` | INTEGER | нет | — |
| `decided_at` | INTEGER | да | — |
| `result_id` | VARCHAR(36) | да | literature_facts.id |

## canon_fact_revision_links

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `before_revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `after_revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `before_report_id` | VARCHAR(36) | нет | literature_validations.id |
| `after_report_id` | VARCHAR(36) | нет | literature_validations.id |
| `evidence` | JSON | нет | — |
| `evidence_sha256` | VARCHAR(64) | нет | — |

## canon_revalidations

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `change_id` | VARCHAR(36) | да | canon_change_requests.id |
| `trigger_id` | VARCHAR(100) | да | — |
| `trigger_kind` | VARCHAR(40) | да | — |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `status` | VARCHAR(32) | нет | — |
| `reason` | TEXT | да | — |
| `run_id` | VARCHAR(36) | да | editorial_runs.id |
| `attempts` | INTEGER | нет | — |
| `created_at` | INTEGER | нет | — |

## capability_revisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | INTEGER | нет | PK |
| `connection_id` | VARCHAR(36) | нет | provider_connections.id |
| `model` | VARCHAR(512) | нет | — |
| `family` | VARCHAR(30) | нет | — |
| `source` | VARCHAR(30) | нет | — |
| `flags` | JSON | нет | — |
| `note` | VARCHAR(1000) | нет | — |
| `at` | INTEGER | нет | — |

## chapter_audit_evidence

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `audit_id` | VARCHAR(36) | нет | literature_chapter_audits.id |
| `fence` | INTEGER | нет | — |
| `kind` | VARCHAR(16) | нет | — |
| `evidence` | JSON | нет | — |
| `evidence_sha256` | VARCHAR(64) | нет | — |

## chapter_finding_reviews

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `audit_id` | VARCHAR(36) | нет | literature_chapter_audits.id |
| `side` | VARCHAR(16) | нет | — |
| `status` | VARCHAR(32) | нет | — |
| `snapshot` | JSON | нет | — |
| `snapshot_sha256` | VARCHAR(64) | нет | — |
| `result` | JSON | да | — |
| `error` | VARCHAR(500) | да | — |
| `fence` | INTEGER | нет | — |
| `lease` | INTEGER | нет | — |
| `due` | INTEGER | нет | — |
| `created_at` | INTEGER | нет | — |

## decision_canon_events

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `commit_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `original_fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `decision_id` | VARCHAR(36) | нет | extraction_decisions.id |
| `validation_id` | VARCHAR(36) | нет | literature_validations.id |
| `actor_entity_id` | VARCHAR(36) | нет | world_entities.id |
| `action` | TEXT | нет | — |
| `at` | BIGINT | нет | — |
| `calendar_id` | VARCHAR(80) | нет | — |
| `layer` | VARCHAR(24) | нет | — |
| `atom_hash` | VARCHAR(64) | нет | — |
| `evidence` | JSON | нет | — |
| `evidence_hash` | VARCHAR(64) | нет | — |

## decision_canon_provenance

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `commit_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `original_fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `decision_id` | VARCHAR(36) | нет | extraction_decisions.id |
| `validation_id` | VARCHAR(36) | нет | literature_validations.id |
| `accepted_fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `evidence` | JSON | нет | — |
| `evidence_hash` | VARCHAR(64) | нет | — |

## editorial_events

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | INTEGER | нет | PK |
| `delta` | TEXT | да | — |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `status` | VARCHAR(32) | нет | — |
| `stage` | INTEGER | нет | — |
| `at` | INTEGER | нет | — |

## editorial_runs

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | да | literature_scenes.id |
| `kind` | VARCHAR(24) | нет | — |
| `request_key` | VARCHAR(128) | да | — |
| `body_hash` | VARCHAR(64) | нет | — |
| `status` | VARCHAR(32) | нет | — |
| `stage` | INTEGER | нет | — |
| `source` | JSON | нет | — |
| `routing` | JSON | нет | — |
| `instructions` | TEXT | нет | — |
| `steps` | JSON | нет | — |
| `error` | VARCHAR(160) | да | — |
| `created_at` | INTEGER | нет | — |
| `due` | INTEGER | нет | — |
| `lease` | INTEGER | нет | — |
| `fence` | INTEGER | нет | — |
| `inplace_resume_fence` | INTEGER | да | — |
| `preview` | TEXT | да | — |
| `retry_of` | VARCHAR(36) | да | — |

## external_origin_reviews

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `book_id` | VARCHAR(36) | нет | literature_books.id |
| `checked_at` | VARCHAR(48) | нет | — |
| `report` | JSON | нет | — |

## extraction_decisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `kind` | VARCHAR(32) | нет | — |
| `slot` | VARCHAR(16) | нет | — |
| `version` | INTEGER | нет | — |
| `active` | BOOLEAN | нет | — |
| `supersedes_id` | VARCHAR(36) | да | extraction_decisions.id |
| `original_manifest_hash` | VARCHAR(64) | нет | — |
| `original_output_hash` | VARCHAR(64) | нет | — |
| `evidence_fingerprint` | VARCHAR(64) | нет | — |
| `context_hash` | VARCHAR(64) | нет | — |
| `context_snapshot` | JSON | нет | — |
| `evidence_snapshot` | JSON | нет | — |
| `payload` | JSON | нет | — |
| `reason` | TEXT | нет | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## file_objects

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `sha256` | VARCHAR(64) | нет | — |
| `size` | INTEGER | нет | — |
| `name` | VARCHAR(300) | нет | — |
| `media_type` | VARCHAR(120) | нет | — |
| `kind` | VARCHAR(24) | нет | — |
| `quality` | VARCHAR(80) | да | — |
| `created_at` | INTEGER | нет | — |

## historical_book_sources

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `book_id` | VARCHAR(36) | нет | literature_books.id |
| `source_file_id` | VARCHAR(36) | нет | file_objects.id |
| `manifest` | JSON | нет | — |
| `manifest_sha256` | VARCHAR(64) | нет | — |
| `status` | VARCHAR(40) | нет | — |
| `created_at` | INTEGER | нет | — |

## issue_records

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(64) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `root` | JSON | нет | — |

## issue_runs

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(64) | нет | PK |
| `issue_id` | VARCHAR(64) | нет | issue_records.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |

## issue_source_links

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(64) | нет | PK |
| `issue_id` | VARCHAR(64) | нет | issue_records.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `position` | INTEGER | нет | — |
| `link` | JSON | нет | — |

## literary_carry_records

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `audit_id` | VARCHAR(36) | нет | literature_chapter_audits.id |
| `new_canon_head_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `proof` | JSON | нет | — |
| `proof_hash` | VARCHAR(64) | нет | — |

## literary_decisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `result_id` | VARCHAR(36) | да | literature_revisions.id |
| `payload` | JSON | нет | — |

## literary_diagnostics

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `book_id` | VARCHAR(36) | нет | literature_books.id |
| `checked_at` | VARCHAR(48) | нет | — |
| `report` | JSON | нет | — |

## literature_book_audits

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `book_id` | VARCHAR(36) | нет | literature_books.id |
| `status` | VARCHAR(40) | нет | — |
| `binding` | JSON | нет | — |
| `manifest` | JSON | нет | — |
| `manifest_sha256` | VARCHAR(64) | нет | — |
| `report` | JSON | да | — |
| `audit_phase` | VARCHAR(16) | нет | — |
| `verification_binding` | JSON | да | — |
| `primary_report` | JSON | да | — |
| `primary_status` | VARCHAR(32) | да | — |
| `primary_error` | VARCHAR(500) | да | — |
| `verification_report` | JSON | да | — |
| `verification_status` | VARCHAR(32) | да | — |
| `archived_original` | JSON | да | — |
| `error` | VARCHAR(500) | да | — |
| `fence` | INTEGER | нет | — |
| `lease` | INTEGER | нет | — |
| `due` | INTEGER | нет | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_book_releases

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `book_id` | VARCHAR(36) | нет | literature_books.id |
| `canon_commit_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `manifest` | JSON | нет | — |
| `manifest_sha256` | VARCHAR(64) | нет | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_books

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `title` | VARCHAR(300) | нет | — |
| `description` | TEXT | нет | — |
| `order` | INTEGER | нет | — |

## literature_branch_heads

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `branch_id` | VARCHAR(36) | нет | PK, literature_branches.id |
| `scene_id` | VARCHAR(36) | нет | PK, literature_scenes.id |
| `draft_revision_id` | VARCHAR(36) | да | — |
| `accepted_revision_id` | VARCHAR(36) | да | — |

## literature_branches

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `title` | VARCHAR(300) | нет | — |
| `is_main` | BOOLEAN | нет | — |
| `archived` | BOOLEAN | нет | — |
| `parent_id` | VARCHAR(36) | да | — |
| `parent_snapshot` | JSON | нет | — |
| `canon_head_id` | VARCHAR(36) | да | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_campaigns

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `chapter_id` | VARCHAR(36) | нет | literature_chapters.id |
| `branch_id` | VARCHAR(36) | да | literature_branches.id |
| `audit_id` | VARCHAR(36) | да | — |
| `request_key` | VARCHAR(128) | нет | — |
| `body_hash` | VARCHAR(64) | нет | — |
| `scene_ids` | JSON | нет | — |
| `kind` | VARCHAR(16) | нет | — |
| `instructions` | VARCHAR(8000) | нет | — |
| `config_snapshot` | JSON | нет | — |
| `cursor` | INTEGER | нет | — |
| `job_id` | VARCHAR(36) | да | — |
| `status` | VARCHAR(32) | нет | — |
| `reason` | VARCHAR(500) | да | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_canon_commits

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `branch_id` | VARCHAR(36) | нет | literature_branches.id |
| `parent_id` | VARCHAR(36) | да | — |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `validation_id` | VARCHAR(36) | нет | literature_validations.id |
| `snapshot` | JSON | нет | — |
| `fact_ids` | JSON | нет | — |
| `auto_state_fact_ids` | JSON | да | — |
| `literary_provenance_v` | INTEGER | да | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_chapter_audits

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `chapter_id` | VARCHAR(36) | нет | literature_chapters.id |
| `branch_id` | VARCHAR(36) | нет | literature_branches.id |
| `status` | VARCHAR(40) | нет | — |
| `binding` | JSON | нет | — |
| `manifest` | JSON | нет | — |
| `manifest_sha256` | VARCHAR(64) | нет | — |
| `report` | JSON | да | — |
| `audit_phase` | VARCHAR(16) | нет | — |
| `verification_binding` | JSON | да | — |
| `primary_report` | JSON | да | — |
| `primary_status` | VARCHAR(32) | да | — |
| `primary_error` | VARCHAR(500) | да | — |
| `verification_report` | JSON | да | — |
| `verification_status` | VARCHAR(32) | да | — |
| `archived_original` | JSON | да | — |
| `error` | VARCHAR(500) | да | — |
| `fence` | INTEGER | нет | — |
| `lease` | INTEGER | нет | — |
| `due` | INTEGER | нет | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_chapter_scenes

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `chapter_id` | VARCHAR(36) | нет | PK, literature_chapters.id |
| `scene_id` | VARCHAR(36) | нет | PK, literature_scenes.id |
| `order` | INTEGER | нет | — |

## literature_chapters

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `book_id` | VARCHAR(36) | нет | literature_books.id |
| `title` | VARCHAR(300) | нет | — |
| `order` | INTEGER | нет | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_facts

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `subject` | VARCHAR(300) | нет | — |
| `predicate` | VARCHAR(300) | нет | — |
| `value` | TEXT | нет | — |
| `source_type` | VARCHAR(30) | нет | — |
| `status` | VARCHAR(30) | нет | — |
| `source_revision_id` | VARCHAR(36) | да | — |
| `quote` | TEXT | да | — |
| `quote_sha256` | VARCHAR(64) | да | — |
| `start_offset` | INTEGER | да | — |
| `end_offset` | INTEGER | да | — |
| `modality` | VARCHAR(50) | нет | — |
| `holder` | VARCHAR(300) | да | — |
| `basis_event_id` | VARCHAR(36) | да | — |

## literature_planning_documents

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `kind` | VARCHAR(20) | нет | — |
| `title` | VARCHAR(300) | нет | — |
| `content` | TEXT | нет | — |
| `sha256` | VARCHAR(64) | нет | — |
| `origin` | VARCHAR(16) | нет | — |
| `review_evidence` | JSON | да | — |
| `parent_id` | VARCHAR(36) | да | — |
| `approved_at` | TIMESTAMP WITH TIME ZONE | да | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_projects

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `editorial_epoch` | INTEGER | нет | — |
| `id` | VARCHAR(36) | нет | PK |
| `title` | VARCHAR(300) | нет | — |
| `description` | TEXT | нет | — |
| `wizard_config` | JSON | нет | — |
| `status` | VARCHAR(20) | нет | — |
| `restored_unverified` | BOOLEAN | нет | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_restore_attestations

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `content_sha256` | VARCHAR(64) | нет | — |
| `actor` | VARCHAR(50) | нет | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_revisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `source_file_id` | VARCHAR(36) | да | file_objects.id |
| `document` | JSON | да | — |
| `id` | VARCHAR(36) | нет | PK |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `parent_id` | VARCHAR(36) | да | — |
| `text` | TEXT | нет | — |
| `sha256` | VARCHAR(64) | нет | — |
| `source` | VARCHAR(20) | нет | — |
| `provider` | VARCHAR(100) | да | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## literature_scenes

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `book_id` | VARCHAR(36) | нет | literature_books.id |
| `title` | VARCHAR(300) | нет | — |
| `order` | INTEGER | нет | — |
| `revision_id` | VARCHAR(36) | да | — |
| `accepted_revision_id` | VARCHAR(36) | да | — |

## literature_validations

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `status` | VARCHAR(20) | нет | — |
| `coverage` | JSON | нет | — |
| `issues` | JSON | нет | — |
| `created_at` | TIMESTAMP WITH TIME ZONE | нет | — |

## login_credentials

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `digest` | VARCHAR(64) | нет | PK |
| `purpose` | VARCHAR(10) | нет | — |
| `expires` | BIGINT | нет | — |
| `touched` | BIGINT | нет | — |

## login_limits

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `key` | VARCHAR(64) | нет | PK |
| `count` | INTEGER | нет | — |
| `expires` | BIGINT | нет | — |

## lqe_resume_links

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `origin_run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `target_stage` | INTEGER | нет | — |
| `snapshot` | JSON | нет | — |
| `snapshot_hash` | VARCHAR(64) | нет | — |

## model_catalog

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `connection_id` | VARCHAR(36) | нет | PK, provider_connections.id |
| `model` | VARCHAR(512) | нет | PK |
| `name` | TEXT | нет | — |
| `raw` | JSON | нет | — |
| `methods` | JSON | нет | — |
| `input_limit` | INTEGER | да | — |
| `output_limit` | INTEGER | да | — |
| `first_seen` | INTEGER | нет | — |
| `last_seen` | INTEGER | нет | — |
| `missing_since` | INTEGER | нет | — |
| `state` | VARCHAR(32) | нет | — |
| `probes` | JSON | нет | — |

## omission_canon_provenance

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `commit_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `proof_id` | VARCHAR(36) | нет | omission_review_provenance.id |
| `fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `evidence` | JSON | нет | — |
| `evidence_hash` | VARCHAR(64) | нет | — |

## omission_proposals

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `validation_id` | VARCHAR(36) | нет | literature_validations.id |
| `snapshot_hash` | VARCHAR(64) | нет | — |
| `omission_hash` | VARCHAR(64) | нет | — |
| `version` | INTEGER | нет | — |
| `payload` | JSON | нет | — |
| `evidence` | JSON | нет | — |
| `evidence_hash` | VARCHAR(64) | нет | — |

## omission_review_provenance

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `proposal_id` | VARCHAR(36) | нет | omission_proposals.id |
| `review_report_id` | VARCHAR(36) | нет | literature_validations.id |
| `evidence` | JSON | нет | — |
| `evidence_hash` | VARCHAR(64) | нет | — |

## protected_passages

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `quote` | TEXT | нет | — |
| `sha256` | VARCHAR(64) | нет | — |
| `start_offset` | INTEGER | нет | — |
| `active` | BOOLEAN | нет | — |

## provider_connections

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `provider` | VARCHAR(12) | нет | — |
| `gigachat_scope` | VARCHAR(24) | да | — |
| `name` | VARCHAR(100) | нет | — |
| `secret` | TEXT | нет | — |
| `managed` | BOOLEAN | нет | — |
| `enabled` | BOOLEAN | нет | — |
| `generation` | INTEGER | нет | — |
| `status` | VARCHAR(24) | нет | — |
| `last_attempt` | INTEGER | нет | — |
| `last_success` | INTEGER | нет | — |
| `due` | INTEGER | нет | — |
| `error` | VARCHAR(64) | да | — |

## publication_evidence

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `release_id` | VARCHAR(36) | нет | PK, literature_book_releases.id |
| `evidence` | JSON | нет | — |
| `sha256` | VARCHAR(64) | нет | — |

## quality_evaluations

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `key` | VARCHAR(64) | нет | — |
| `source` | JSON | нет | — |
| `status` | VARCHAR(30) | нет | — |
| `results` | JSON | нет | — |
| `metrics` | JSON | нет | — |
| `due` | INTEGER | нет | — |
| `at` | INTEGER | нет | — |

## restored_evidence

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `project_id` | VARCHAR(36) | нет | PK, literature_projects.id |
| `digest` | VARCHAR(64) | нет | — |
| `payload` | TEXT | нет | — |

## retrieval_builds

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `branch_id` | VARCHAR(36) | нет | literature_branches.id |
| `binding` | JSON | нет | — |
| `snapshot` | JSON | нет | — |
| `status` | VARCHAR(30) | нет | — |
| `finished_chunks` | INTEGER | нет | — |
| `dimensions` | INTEGER | да | — |
| `created_at` | INTEGER | нет | — |
| `updated_at` | INTEGER | нет | — |
| `error` | VARCHAR(60) | да | — |

## retrieval_chunks

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `build_id` | VARCHAR(36) | нет | retrieval_builds.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `start_offset` | INTEGER | нет | — |
| `content` | TEXT | нет | — |

## retrieval_vectors

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `chunk_id` | VARCHAR(36) | нет | PK, retrieval_chunks.id |
| `embedding` | VECTOR | нет | — |

## routing_revisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | INTEGER | нет | PK |
| `scope` | VARCHAR(50) | нет | — |
| `preset` | VARCHAR(32) | нет | — |
| `bindings` | JSON | нет | — |
| `created_at` | INTEGER | нет | — |

## scene_disclosure_tasks

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `target_scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `status` | VARCHAR(32) | нет | — |
| `phase` | VARCHAR(16) | нет | — |
| `request_key` | VARCHAR(128) | нет | — |
| `body_hash` | VARCHAR(64) | нет | — |
| `snapshot` | JSON | нет | — |
| `snapshot_hash` | VARCHAR(64) | нет | — |
| `first_result` | JSON | да | — |
| `second_result` | JSON | да | — |
| `error` | VARCHAR(500) | да | — |
| `lease` | INTEGER | нет | — |
| `fence` | INTEGER | нет | — |
| `due` | INTEGER | нет | — |
| `created_at` | INTEGER | нет | — |

## scene_inplace_resume_decisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `key_hash` | VARCHAR(64) | нет | — |
| `stage` | INTEGER | нет | — |
| `fence` | INTEGER | нет | — |
| `snapshot` | JSON | нет | — |
| `snapshot_hash` | VARCHAR(64) | нет | — |

## scene_local_checkpoints

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `stage_index` | INTEGER | нет | — |
| `record` | JSON | нет | — |
| `record_hash` | VARCHAR(64) | нет | — |

## scene_pipeline_intents

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `intent` | JSON | нет | — |
| `intent_hash` | VARCHAR(64) | нет | — |

## scene_resume_intents

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `origin_run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `target_stage` | INTEGER | нет | — |
| `intent` | JSON | нет | — |
| `intent_hash` | VARCHAR(64) | нет | — |

## scene_stage_evidence

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | — |
| `run_id` | VARCHAR(36) | нет | — |
| `fence` | INTEGER | нет | — |
| `kind` | VARCHAR(16) | нет | — |
| `data` | JSON | нет | — |
| `data_hash` | VARCHAR(64) | нет | — |

## semantic_auto_carry_attempts

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `audit_id` | VARCHAR(36) | нет | literature_chapter_audits.id |
| `task_id` | VARCHAR(36) | нет | semantic_pair_tasks.id |
| `canon_head_id` | VARCHAR(36) | нет | literature_canon_commits.id |
| `carry_id` | VARCHAR(36) | да | literary_carry_records.id |
| `attempts` | INTEGER | нет | — |
| `status` | VARCHAR(20) | нет | — |
| `reason` | VARCHAR(64) | да | — |
| `lease` | INTEGER | нет | — |

## semantic_pair_releases

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `task_id` | VARCHAR(36) | нет | semantic_pair_tasks.id |
| `fence` | INTEGER | нет | — |
| `attestation` | VARCHAR(2000) | нет | — |
| `created_at` | INTEGER | нет | — |

## semantic_pair_tasks

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `request_key` | VARCHAR(128) | нет | — |
| `body_hash` | VARCHAR(64) | нет | — |
| `snapshot_hash` | VARCHAR(64) | нет | — |
| `status` | VARCHAR(32) | нет | — |
| `snapshot` | JSON | нет | — |
| `routes` | JSON | нет | — |
| `configuration` | JSON | нет | — |
| `attempts` | JSON | нет | — |
| `result` | JSON | да | — |
| `error` | VARCHAR(160) | да | — |
| `created_at` | INTEGER | нет | — |
| `due` | INTEGER | нет | — |
| `lease` | INTEGER | нет | — |
| `fence` | INTEGER | нет | — |

## specialist_source_fence_releases

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `fence_id` | VARCHAR(36) | нет | specialist_source_fences.id |
| `attestation` | VARCHAR(2000) | нет | — |

## specialist_source_fences

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `fence` | INTEGER | нет | — |
| `wire_id` | VARCHAR(36) | нет | — |
| `wire_hash` | VARCHAR(64) | нет | — |
| `status` | VARCHAR(32) | нет | — |

## stage_attempt_dispatches

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `fence` | INTEGER | нет | — |
| `plan_id` | VARCHAR(36) | нет | stage_attempt_plans.id |
| `dispatch` | JSON | нет | — |
| `dispatch_hash` | VARCHAR(64) | нет | — |

## stage_attempt_plans

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `fence` | INTEGER | нет | — |
| `stage_index` | INTEGER | нет | — |
| `plan` | JSON | нет | — |
| `plan_hash` | VARCHAR(64) | нет | — |

## stage_checkpoints

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `stage_index` | INTEGER | нет | — |
| `commitment` | JSON | нет | — |
| `commitment_hash` | VARCHAR(64) | нет | — |

## stage_reuse_chain_intents

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `parent_intent_id` | VARCHAR(36) | нет | stage_reuse_intents.id |
| `plan_id` | VARCHAR(36) | нет | stage_attempt_plans.id |
| `stage_index` | INTEGER | нет | — |
| `intent` | JSON | нет | — |
| `intent_hash` | VARCHAR(64) | нет | — |

## stage_reuse_decisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `stage_index` | INTEGER | нет | — |
| `decision` | JSON | нет | — |
| `decision_hash` | VARCHAR(64) | нет | — |

## stage_reuse_intents

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `origin_run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `plan_id` | VARCHAR(36) | нет | stage_attempt_plans.id |
| `stage_index` | INTEGER | нет | — |
| `intent` | JSON | нет | — |
| `intent_hash` | VARCHAR(64) | нет | — |

## storyline_deadlines

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `entity_id` | VARCHAR(36) | нет | world_entities.id |
| `due_book_id` | VARCHAR(36) | нет | literature_books.id |
| `description` | TEXT | нет | — |

## style_card_revisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scope` | VARCHAR(16) | нет | — |
| `target_id` | VARCHAR(36) | нет | — |
| `parent_id` | VARCHAR(36) | да | style_card_revisions.id |
| `title` | VARCHAR(250) | нет | — |
| `fields` | JSON | нет | — |
| `locks` | JSON | нет | — |
| `samples` | JSON | нет | — |
| `created_at` | INTEGER | нет | — |
| `approved_at` | INTEGER | да | — |

## style_confirmation_evidence

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `task_id` | VARCHAR(36) | нет | style_confirmation_tasks.id |
| `kind` | VARCHAR(16) | нет | — |
| `data` | JSON | нет | — |
| `data_hash` | VARCHAR(64) | нет | — |

## style_confirmation_releases

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `task_id` | VARCHAR(36) | нет | style_confirmation_tasks.id |
| `attestation` | VARCHAR(2000) | нет | — |

## style_confirmation_tasks

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `run_id` | VARCHAR(36) | нет | editorial_runs.id |
| `style_step_hash` | VARCHAR(64) | нет | — |
| `input` | JSON | нет | — |
| `input_hash` | VARCHAR(64) | нет | — |
| `status` | VARCHAR(32) | нет | — |
| `fence` | INTEGER | нет | — |
| `error` | VARCHAR(160) | да | — |
| `lease` | INTEGER | нет | — |

## text_ru_checks

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `book_id` | VARCHAR(36) | нет | literature_books.id |
| `created_at` | VARCHAR(48) | нет | — |
| `remote_id` | VARCHAR(100) | да | — |
| `report` | JSON | нет | — |

## text_suggestion_tasks

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `request_key` | VARCHAR(128) | нет | — |
| `body_hash` | VARCHAR(64) | нет | — |
| `status` | VARCHAR(32) | нет | — |
| `phase` | VARCHAR(16) | нет | — |
| `snapshot` | JSON | нет | — |
| `generated` | JSON | да | — |
| `reviewed` | JSON | да | — |
| `error` | VARCHAR(500) | да | — |
| `due` | INTEGER | нет | — |
| `lease` | INTEGER | нет | — |
| `fence` | INTEGER | нет | — |
| `created_at` | INTEGER | нет | — |

## workspace_config_revisions

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | INTEGER | нет | PK |
| `name` | VARCHAR(32) | нет | — |
| `payload` | JSON | нет | — |
| `created_at` | INTEGER | нет | — |

## world_assertion_time_anchors

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `scene_id` | VARCHAR(36) | нет | literature_scenes.id |
| `revision_id` | VARCHAR(36) | нет | literature_revisions.id |
| `fact_id` | VARCHAR(36) | нет | literature_facts.id |
| `fingerprint` | VARCHAR(64) | нет | — |
| `at` | BIGINT | нет | — |
| `calendar_id` | VARCHAR(80) | нет | — |
| `layer` | VARCHAR(24) | нет | — |
| `justification` | TEXT | нет | — |
| `version` | INTEGER | нет | — |

## world_entities

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `name` | VARCHAR(300) | нет | — |
| `kind` | VARCHAR(32) | нет | — |
| `description` | TEXT | нет | — |
| `aliases` | JSON | нет | — |

## world_events

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `timing` | JSON | да | — |
| `id` | VARCHAR(36) | нет | PK |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `entity_id` | VARCHAR(36) | нет | world_entities.id |
| `predicate` | VARCHAR(40) | нет | — |
| `value` | TEXT | нет | — |
| `at` | BIGINT | да | — |
| `reading_order` | INTEGER | да | — |
| `layer` | VARCHAR(24) | нет | — |
| `holder_id` | VARCHAR(36) | да | world_entities.id |
| `source` | TEXT | нет | — |
| `basis_id` | VARCHAR(36) | да | world_events.id |

## world_scene_scopes

| Столбец | Тип | NULL | Ключ или ссылка |
| --- | --- | --- | --- |
| `calendar_id` | VARCHAR(80) | да | — |
| `scene_id` | VARCHAR(36) | нет | PK, literature_scenes.id |
| `project_id` | VARCHAR(36) | нет | literature_projects.id |
| `at` | BIGINT | да | — |
| `reading_order` | INTEGER | да | — |
| `layer` | VARCHAR(24) | нет | — |
| `plan_id` | VARCHAR(36) | да | literature_planning_documents.id |
| `pov_id` | VARCHAR(36) | да | world_entities.id |
