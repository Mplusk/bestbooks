# HTTP API

Контракт запроса, описание ответов и коды приведены в [OpenAPI](../schemas/http-api.json). Типы для клиента формирует openapi-typescript. Изменения проверяются в CI.

Для начала сессии используются POST /api/v1/auth/request и /api/v1/auth/verify. Остальные маршруты /api/v1 требуют действующую сессию владельца. Изменяющие запросы владельца передают Origin и X-CSRF-Token. Оба маршрута входа проверяют Origin. Сведения о здоровье доступны без входа.

| Метод | Путь | Операция |
| --- | --- | --- |
| POST | `/api/v1/archives/import` | Import Archive |
| POST | `/api/v1/auth/logout` | Logout |
| GET | `/api/v1/auth/me` | Me |
| POST | `/api/v1/auth/request` | Request Link |
| POST | `/api/v1/auth/verify` | Verify |
| GET | `/api/v1/book-autopilots/{autopilot_id}` | Get Book Autopilot |
| POST | `/api/v1/book-autopilots/{autopilot_id}/{action}` | Book Autopilot Action |
| GET | `/api/v1/campaigns` | List Campaigns |
| POST | `/api/v1/campaigns` | Create Campaign |
| GET | `/api/v1/campaigns/{campaign_id}` | Get Campaign |
| POST | `/api/v1/campaigns/{campaign_id}/{action}` | Campaign Action |
| POST | `/api/v1/demo/seed` | Create Demo |
| GET | `/api/v1/jobs` | Jobs |
| POST | `/api/v1/jobs` | Queue |
| GET | `/api/v1/jobs/{id}` | Job |
| GET | `/api/v1/jobs/{id}/batch-disclosure-recovery` | Batch Disclosure Recovery |
| POST | `/api/v1/jobs/{id}/batch-disclosure-recovery` | Batch Disclosure Attestation |
| GET | `/api/v1/jobs/{id}/batch-writer-recovery` | Batch Writer Recovery |
| POST | `/api/v1/jobs/{id}/batch-writer-recovery` | Batch Writer Attestation |
| GET | `/api/v1/jobs/{id}/events` | Events |
| GET | `/api/v1/jobs/{id}/issues` | Job Issues |
| GET | `/api/v1/jobs/{id}/specialist-source-recovery` | Specialist Source Recovery |
| POST | `/api/v1/jobs/{id}/specialist-source-recovery` | Specialist Source Attestation |
| POST | `/api/v1/jobs/{id}/{action}` | Action |
| POST | `/api/v1/jobs/{run_id}/resume-from/{stage_index}` | Resume |
| GET | `/api/v1/jobs/{run_id}/resume-here` | Resume Availability |
| POST | `/api/v1/jobs/{run_id}/resume-here/{stage_index}` | Resume Here |
| GET | `/api/v1/jobs/{run_id}/resume-options` | Resume Options |
| POST | `/api/v1/jobs/{run_id}/resume-review-from/{stage_index}` | Resume Review |
| GET | `/api/v1/jobs/{run_id}/review-input-matches/{stage_index}` | Review Input Matches |
| GET | `/api/v1/jobs/{run_id}/scene-checkpoint-inputs` | Scene Checkpoint Inputs |
| GET | `/api/v1/jobs/{run_id}/shadow-dag` | Get Shadow Dag |
| GET | `/api/v1/jobs/{run_id}/stage-checkpoints` | List Checkpoints |
| GET | `/api/v1/jobs/{run_id}/stage-graph` | Get Stage Graph |
| GET | `/api/v1/projects` | List Projects |
| POST | `/api/v1/projects` | Create Project |
| POST | `/api/v1/projects/import/preview` | Preview Import |
| GET | `/api/v1/projects/{project_id}` | Get Project |
| PATCH | `/api/v1/projects/{project_id}` | Update Project |
| POST | `/api/v1/projects/{project_id}/archive` | Archive Project |
| GET | `/api/v1/projects/{project_id}/archive-export` | Export Archive |
| GET | `/api/v1/projects/{project_id}/books` | List Books |
| POST | `/api/v1/projects/{project_id}/books` | Create Book |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/audits` | List Book Audits |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/audits` | Start Book Audit |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/autopilot` | List Book Autopilots |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/autopilot` | Start Book Autopilot |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/chapter-quality` | Queue Book |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/chapters` | List Chapters |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/chapters` | Create Chapter |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/export` | Export Book |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/historical-sources` | List Sources |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/historical-sources` | Create Source |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/historical-sources/{id}/recognize` | Recognize |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/import` | Import Text |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/lqe/external-origin` | State |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/lqe/external-origin` | Run |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/lqe/history` | History |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/lqe/originality` | Latest |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/lqe/originality` | Check |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/lqe/publication` | Publication |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/lqe/publication/prepare` | Prepare |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/lqe/report` | Export Report |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/lqe/text-ru` | State |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/lqe/text-ru` | Submit |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/lqe/text-ru/{rid}/decision` | Decide |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/lqe/text-ru/{rid}/poll` | Poll |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/progress` | Progress |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/releases` | List Releases |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/releases` | Create Release |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/releases/{release_id}/export` | Export Release |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/scaffold-plan` | Scaffold Book From Plan |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/scenes` | List Scenes |
| POST | `/api/v1/projects/{project_id}/books/{book_id}/scenes` | Create Scene |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/storyline-check` | Check |
| GET | `/api/v1/projects/{project_id}/books/{book_id}/triage` | Book Triage |
| GET | `/api/v1/projects/{project_id}/branches` | List Branches |
| POST | `/api/v1/projects/{project_id}/branches` | Create Branch |
| POST | `/api/v1/projects/{project_id}/branches/{branch_id}/archive` | Archive Branch |
| GET | `/api/v1/projects/{project_id}/branches/{branch_id}/changes` | Branch Changes |
| GET | `/api/v1/projects/{project_id}/branches/{branch_id}/scenes/{scene_id}` | Get Branch Scene |
| PUT | `/api/v1/projects/{project_id}/branches/{branch_id}/scenes/{scene_id}` | Edit Branch Scene |
| GET | `/api/v1/projects/{project_id}/changes` | List Changes |
| POST | `/api/v1/projects/{project_id}/changes` | Propose |
| POST | `/api/v1/projects/{project_id}/changes/{id}/decision` | Decide |
| GET | `/api/v1/projects/{project_id}/chapter-audits/{audit_id}/finding-reviews` | List Reviews |
| POST | `/api/v1/projects/{project_id}/chapter-audits/{audit_id}/finding-reviews/{side}` | Start Review |
| DELETE | `/api/v1/projects/{project_id}/chapters/{chapter_id}` | Delete Chapter |
| PATCH | `/api/v1/projects/{project_id}/chapters/{chapter_id}` | Update Chapter |
| POST | `/api/v1/projects/{project_id}/chapters/{chapter_id}/accept` | Accept Chapter |
| POST | `/api/v1/projects/{project_id}/chapters/{chapter_id}/audit` | Audit Chapter |
| GET | `/api/v1/projects/{project_id}/chapters/{chapter_id}/branch-audits` | List Audits |
| POST | `/api/v1/projects/{project_id}/chapters/{chapter_id}/branch-audits` | Start Audit |
| GET | `/api/v1/projects/{project_id}/chapters/{chapter_id}/quality` | Results |
| POST | `/api/v1/projects/{project_id}/chapters/{chapter_id}/quality` | Start |
| POST | `/api/v1/projects/{project_id}/chapters/{chapter_id}/quality/protect` | Protect |
| GET | `/api/v1/projects/{project_id}/chapters/{chapter_id}/revision-plans` | Plans |
| POST | `/api/v1/projects/{project_id}/chapters/{chapter_id}/revision-plans/{run_id}` | Decide |
| POST | `/api/v1/projects/{project_id}/chapters/{chapter_id}/scenes` | Attach Scene |
| DELETE | `/api/v1/projects/{project_id}/chapters/{chapter_id}/scenes/{scene_id}` | Detach Scene |
| GET | `/api/v1/projects/{project_id}/documents` | List Documents |
| POST | `/api/v1/projects/{project_id}/documents` | Create Document |
| POST | `/api/v1/projects/{project_id}/documents/{document_id}/approve` | Approve Document |
| GET | `/api/v1/projects/{project_id}/entities` | Entities |
| POST | `/api/v1/projects/{project_id}/entities` | Add Entity |
| PUT | `/api/v1/projects/{project_id}/entities/{entity_id}/aliases` | Set Entity Aliases |
| GET | `/api/v1/projects/{project_id}/facts` | List Facts |
| POST | `/api/v1/projects/{project_id}/facts` | Create Fact |
| GET | `/api/v1/projects/{project_id}/files` | Files |
| POST | `/api/v1/projects/{project_id}/files/exports` | Make Export |
| POST | `/api/v1/projects/{project_id}/files/preview` | Preview |
| GET | `/api/v1/projects/{project_id}/files/{id}` | Download |
| GET | `/api/v1/projects/{project_id}/history` | List History |
| GET | `/api/v1/projects/{project_id}/restoration` | Restoration Status |
| POST | `/api/v1/projects/{project_id}/restoration/attest` | Attest Restoration |
| GET | `/api/v1/projects/{project_id}/retrieval` | Retrieve |
| GET | `/api/v1/projects/{project_id}/retrieval/indexes` | Indexes |
| POST | `/api/v1/projects/{project_id}/retrieval/indexes` | Create Index |
| GET | `/api/v1/projects/{project_id}/revalidations` | List Tasks |
| POST | `/api/v1/projects/{project_id}/revalidations/{id}/run` | Run Task |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}` | Get Scene |
| PUT | `/api/v1/projects/{project_id}/scenes/{scene_id}` | Update Scene |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/accept` | Accept Scene |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/anchor-disclosures` | Preview |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/anchor-disclosures` | Start |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/anchor-disclosures/{task_id}` | Get Task |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/anchor-disclosures/{task_id}/continue` | Continue Second |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/anchor-disclosures/{task_id}/local-certificate` | Get Certificate |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/anchor-disclosures/{task_id}/local-certificate` | Create |
| PUT | `/api/v1/projects/{project_id}/scenes/{scene_id}/assertion-time-anchor` | Set Anchor |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/assertion-time-anchors` | List Anchors |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/candidate-resolution-history` | Imported History |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/canon-append` | Append To Canon |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/canon-fact-correspondence` | Fact Correspondence |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/canon-fact-correspondence` | Record Fact Correspondence |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/checks` | List Checks |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/checks` | Check Scene |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/correction-snapshot-reviews` | Queue Snapshot Review |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/correction-validation-reports` | Create Report |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/event-effect-reviews` | Queue Effect Review |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/extractions/{run_id}/{fact_id}/candidate-resolutions` | Preview |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/extractions/{run_id}/{fact_id}/candidate-resolutions` | Create |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/extractions/{run_id}/{fact_id}/decisions` | Get Decisions |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/extractions/{run_id}/{fact_id}/decisions` | Add Decision |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/intention-reviews` | Queue Intention Review |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/lqe/{run_id}/decisions` | Decide |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/omission-proposal-history` | Imported History |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/previous-disclosures` | List Tasks |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/previous-disclosures` | Start |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/previous-disclosures/{task_id}` | Get Task |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/protected` | List Spans |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/protected` | Protect |
| DELETE | `/api/v1/projects/{project_id}/scenes/{scene_id}/protected/{id}` | Unprotect |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/restore` | Restore Revision |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/reviewed-semantic-impact` | Reviewed Semantic Impact |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/reviews/{run_id}/world-observations` | Preview |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/reviews/{run_id}/world-observations` | Register |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/revision-impact` | Compare Revisions |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/revisions` | List Revisions |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/scope` | Scope |
| PUT | `/api/v1/projects/{project_id}/scenes/{scene_id}/scope` | Set Scope |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/semantic-diff-guard` | Preview |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/semantic-fact-availability` | Fact Availability |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/semantic-guard-evidence-compare` | Compare Recorded |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/semantic-pair` | Start |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/semantic-pair/{task_id}` | Get Task |
| GET | `/api/v1/projects/{project_id}/scenes/{scene_id}/validations/{validation_id}/omission-proposals` | List Proposals |
| POST | `/api/v1/projects/{project_id}/scenes/{scene_id}/validations/{validation_id}/omission-proposals` | Add Proposal |
| GET | `/api/v1/projects/{project_id}/search` | Search |
| GET | `/api/v1/projects/{project_id}/semantic-auto-carry-attempts` | List Attempts |
| GET | `/api/v1/projects/{project_id}/storyline-deadlines` | List Deadlines |
| POST | `/api/v1/projects/{project_id}/storyline-deadlines` | Add Deadline |
| DELETE | `/api/v1/projects/{project_id}/storyline-deadlines/{id}` | Remove Deadline |
| GET | `/api/v1/projects/{project_id}/style/cards` | Cards |
| POST | `/api/v1/projects/{project_id}/style/cards` | Create Card |
| POST | `/api/v1/projects/{project_id}/style/cards/{id}/approve` | Approve Card |
| GET | `/api/v1/projects/{project_id}/style/scenes/{scene_id}` | Describe |
| GET | `/api/v1/projects/{project_id}/timeline` | Timeline |
| POST | `/api/v1/projects/{project_id}/timeline` | Add Event |
| POST | `/api/v1/projects/{project_id}/unarchive` | Unarchive Project |
| GET | `/api/v1/projects/{project_id}/world-state` | World State |
| GET | `/api/v1/providers` | Providers |
| POST | `/api/v1/providers` | Connect |
| GET | `/api/v1/providers/{id}/capabilities` | Capabilities |
| POST | `/api/v1/providers/{id}/capabilities` | Set Capability |
| POST | `/api/v1/providers/{id}/disable` | Disable |
| GET | `/api/v1/providers/{id}/models` | Models |
| POST | `/api/v1/providers/{id}/probe` | Probe |
| POST | `/api/v1/providers/{id}/rotate` | Rotate |
| POST | `/api/v1/providers/{id}/sync` | Schedule |
| POST | `/api/v1/qualifications` | Enqueue |
| GET | `/api/v1/qualifications/current` | Status |
| GET | `/api/v1/qualifications/{id}` | Report |
| POST | `/api/v1/qualifications/{id}/cancel` | Cancel |
| GET | `/api/v1/routing` | Routing |
| PUT | `/api/v1/routing` | Set Routing |
| GET | `/api/v1/routing/ollama-literary` | Preview |
| POST | `/api/v1/routing/ollama-literary` | Activate |
| GET | `/api/v1/routing/readiness` | Readiness |
| GET | `/api/v1/settings/policies` | Policies |
| PUT | `/api/v1/settings/policies` | Set Policies |
| GET | `/api/v1/settings/prompts` | Prompts |
| PUT | `/api/v1/settings/prompts` | Set Prompt |
| GET | `/api/v1/settings/technical-limits` | Limits |
| PUT | `/api/v1/settings/technical-limits` | Set Limits |
| GET | `/api/v1/system/status` | System Status |
| POST | `/api/v1/text-suggestions` | Suggest |
| GET | `/api/v1/text-suggestions/by-key/{request_key}` | Get Suggestions By Key |
| GET | `/api/v1/text-suggestions/{task_id}` | Get Suggestions |
| GET | `/health/live` | Live |
| GET | `/health/ready` | Ready |
