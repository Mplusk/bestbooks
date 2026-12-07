"""Owner-only, read-only view of pipeline prerequisites in this API process.

This never inspects credentials, project content, or other running processes.
"""
from . import (adapters, batch_disclosure, batch_source_guard, branch_final_stage, campaigns, literary_carry_record,
               scene_branch_contract, scene_branch_specialist_provenance, scene_resume,
               scene_specialist_provenance, scene_writer_provenance, scene_stage_evidence, scene_editor_resume, lqe_resume_link,
               stage_checkpoints, review_reuse_chain, semantic_auto_carry,
               semantic_auto_compare, semantic_pair_tasks, semantic_source_guard,
               specialist_source_guard, style_confirmation_journal, style_confirmation_runner)


def _check(db, function):
    """Never expose exception details or treat an unverified guard as present."""
    try:
        return 'present' if function(db) else 'missing'
    except Exception:
        db.rollback()
        return 'unknown'


def inspect(db):
    # Module booleans are the values actually loaded by this API process.
    flags={
        'google_blocked': adapters.google_api_blocked(),
        'branch_pipeline': scene_branch_contract.ENABLED,
        'branch_local_final': branch_final_stage.ENABLED,
        'writer_pipeline': scene_writer_provenance.ENABLED,
        'stage_evidence': scene_stage_evidence.ENABLED,
        'source_guard': specialist_source_guard.ENABLED,
        'scene_resume': scene_resume.ENABLED,
        'style_confirmation': style_confirmation_journal.ENABLED and style_confirmation_runner.ENABLED,
        'scene_specialists': scene_specialist_provenance.ENABLED,
        'branch_specialists': scene_branch_specialist_provenance.ENABLED,
        'batch_context': batch_disclosure.WORKER_AVAILABLE and batch_disclosure.CONTEXT_TRANSFER_AVAILABLE,
        'batch_feature': campaigns.BATCH_DRAFT_AVAILABLE,
        'editor_pipeline': scene_editor_resume.ENABLED,
        'original_regression': getattr(scene_editor_resume,'ORIGINAL_AVAILABLE',False),
        'editor_next_cycle': scene_editor_resume.NEXT_AVAILABLE,
        'editor_next_scope_valid': scene_editor_resume.next_scope_configured(),
        'literary_resume': lqe_resume_link.ENABLED,
        'review_reuse': stage_checkpoints.REVIEW_CHECKPOINTS_AVAILABLE,
        'review_reuse_chain': review_reuse_chain.ENABLED,
        'semantic_fact_review': semantic_pair_tasks.SEMANTIC_FACT_REVIEW_ENABLED,
        'semantic_auto_compare': semantic_auto_compare.ENABLED,
        'literary_carry_record': literary_carry_record.ENABLED,
        'literary_carry_reuse': literary_carry_record.REUSE_ENABLED,
    }
    try:
        postgres=db.get_bind().dialect.name == 'postgresql'
    except Exception:
        postgres=None
    if postgres is True:
        guards={
            'semantic_source': _check(db, semantic_source_guard.installed),
            'batch_source': _check(db, batch_source_guard.installed),
            'specialist_source': _check(db, lambda session: specialist_source_guard.installed(session,require_enabled=False)),
            'style_confirmation': _check(db, lambda session: style_confirmation_journal.installed(session,require_enabled=False)),
            'semantic_auto_carry': _check(db, semantic_auto_carry.guard_installed),
        }
    else:
        guards={key: 'unsupported' if postgres is False else 'unknown' for key in (
            'semantic_source','batch_source','specialist_source','style_confirmation','semantic_auto_carry')}

    def prerequisites(flag_names, guard_names, *, qualification=False, scope='child_branch'):
        disabled=[name for name in flag_names if not flags[name]]
        missing=[name for name in guard_names if guards[name] in ('missing','unsupported')]
        unknown=[name for name in guard_names if guards[name]=='unknown']
        state='blocked' if disabled or missing else 'unknown' if unknown else 'configured'
        return {'scope':scope, 'state':state, 'disabled_flags':disabled, 'missing_guards':missing, 'unknown_guards':unknown,
                'profile':'not_checked', 'qualification':'not_checked' if qualification else 'not_required_for_start'}

    branch_flags=['google_blocked','branch_pipeline','writer_pipeline','stage_evidence','source_guard']
    branch_guards=['specialist_source']
    specialist_flags=[*branch_flags,'scene_specialists','branch_specialists']
    batch_flags=[*branch_flags,'style_confirmation','batch_context','batch_feature']
    batch_guards=[*branch_guards,'style_confirmation','batch_source']
    semantic_flags=['google_blocked','semantic_fact_review']
    automatic_flags=[*semantic_flags,'semantic_auto_compare']
    return {
        'scope':'api_process_only', 'worker':'not_checked', 'scheduler':'not_checked',
        'providers':'not_checked', 'project_and_book':'not_checked',
        'database': 'postgresql' if postgres is True else 'unsupported' if postgres is False else 'unknown',
        'flags':flags, 'guards':guards,
        'guarded_modes': {
            'guided':prerequisites(branch_flags,branch_guards),
            'main_guided':prerequisites(['google_blocked','stage_evidence','source_guard','scene_resume'],
                                        branch_guards,scope='main_branch'),
            'semi_auto':prerequisites(branch_flags,branch_guards,qualification=True),
            'batch_draft':prerequisites(batch_flags,batch_guards,qualification=True),
            'branch_specialists':prerequisites(specialist_flags,branch_guards),
            'batch_specialists':prerequisites([*batch_flags,'scene_specialists','branch_specialists'],batch_guards,qualification=True),
            'branch_resume':prerequisites([*branch_flags,'scene_resume'],branch_guards),
            'editor_second_cycle':prerequisites(['google_blocked','writer_pipeline','stage_evidence','source_guard',
                'editor_pipeline','original_regression','editor_next_cycle','editor_next_scope_valid'],
                branch_guards,scope='main_branch_existing_text_distinct_baseline_no_specialists'),
            'editor_second_cycle_resume':prerequisites(['google_blocked','writer_pipeline','stage_evidence','source_guard',
                'editor_pipeline','original_regression','editor_next_cycle','editor_next_scope_valid','scene_resume'],
                branch_guards,scope='main_branch_existing_text_distinct_baseline_no_specialists'),
            'independent_style_confirmation':prerequisites([*branch_flags,'style_confirmation'],
                                                            [*branch_guards,'style_confirmation']),
        },
        'semantic': {
            'scope':'stored_revision_pair',
            'local_revision_preview':'available_in_api',
            'fact_comparison':prerequisites(semantic_flags,['semantic_source'],scope='stored_revision_pair'),
            'automatic_comparison':prerequisites(automatic_flags,['semantic_source'],scope='stored_revision_pair'),
            'automatic_carry':prerequisites([*automatic_flags,'literary_carry_record','literary_carry_reuse'],
                                             ['semantic_source','semantic_auto_carry'],scope='stored_revision_pair'),
        },
        'limits': [
            'configured означает только выполненные системные условия API; профиль, доказательства и очередь проверяются отдельно.',
            'Второй редакторский цикл поддерживает существующий текст основной ветки с отдельным исходным baseline без проходов специалистов; фактическая готовность проекта и модели не проверена.',
            'Пустой scope второго цикла означает все совместимые проекты; непустой UUID ограничивает запуск одним проектом.',
            'При совпадении автора и стилиста нужно независимое подтверждение стиля.',
            'Для Batch-Draft назначение финального рецензента допустимо, если отдельно подтверждены стиль и независимость двух итоговых моделей.',
            'При возобновлении сервер сверяет источник, настройки моделей и сохранённые результаты этапов перед выбранной точкой.',
        ],
    }
