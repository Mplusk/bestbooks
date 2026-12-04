"""Deterministic adapter used only by the loopback browser tests."""

import json

from bookfactory import audit_worker, jobs, providers
from bookfactory.adapters import ProviderError, Result


class SyntheticAdapter:
    def __init__(self, connection):
        self.provider = connection.provider

    def list_models(self):
        models = (
            ["test-planner-primary", "test-planner-reserve", "test-planner-book", "test-extractor", "test-book-auditor"]
            if self.provider == "openai"
            else ["test-critic"]
        )
        return [(model, model, {}, [], 64000, 8000) for model in models]

    def count_tokens(self, model, text):
        return len(text.encode()) // 4

    def generate(self, model, family, system, prompt, limit, schema, stream=False):
        if prompt == "Подтвердите готовность.":
            contents = {"ok": True} if schema else "Готово"
        elif model == "test-planner-primary":
            raise ProviderError("model_unavailable")
        elif schema and "facts" in schema["properties"]:
            contents = {"facts": []}
        elif schema and "chapter_coverage" in schema["properties"]:
            contents = {
                "summary": "Первый аудитор завершил проверку." if model == "test-book-auditor" else "Второй аудитор завершил проверку.",
                "chapter_coverage": {"status": "PASS", "reason": "Сцена учтена."},
                "series_coverage": {"status": "PASS", "reason": "Первая книга."},
                "anchor_coverage": [],
                "findings": [],
            }
        elif schema and "plan_compliance" in schema["properties"]:
            contents = {
                "findings": [],
                "summary": "Сцена сверена.",
                "plan_compliance": {"status": "PASS", "reason": "Выполнено.", "quote": json.loads(prompt)["источники"]["text"]},
                "extraction_coverage": {"status": "PASS", "reason": "Новых фактов нет."},
                "creative_details": [],
            }
        elif schema and "source_fidelity" in schema["properties"]:
            contents = {
                "canon": {"status": "PASS", "reason": "Нет противоречий."},
                "source_fidelity": {"status": "PASS", "reason": "Исходные детали сохранены."},
                "completeness": {"status": "PASS", "reason": "План охватывает сцену."},
                "findings": [],
            }
        elif schema and "findings" in schema["properties"]:
            contents = {"findings": [], "summary": "Стиль проверен."}
        else:
            contents = "Сцена: наблюдатель открывает пустой конверт."
        if schema and "extraction_span_assessments" in schema["properties"]:
            contents["extraction_span_assessments"] = [
                {"span_id": part["id"], "status": "NO_SIGNIFICANT_FACTS",
                 "reason": "Синтетическая проверка", "extracted_quotes": [], "omissions": []}
                for part in json.loads(prompt)["проверяемые_фрагменты"]
            ]
        return Result(
            json.dumps(contents, ensure_ascii=False) if isinstance(contents, dict) else contents,
            model + "-fixture-version",
            "synthetic/" + model,
        )

    def close(self):
        pass


def install(app):
    providers.adapter = SyntheticAdapter
    jobs.adapter = SyntheticAdapter
    audit_worker.adapter = SyntheticAdapter

    @app.post('/test/enable-downstream-fixture')
    def enable_downstream_fixture():
        # This module is imported only by the loopback test server. Bypass
        # provenance checks solely to exercise subsequent audit/release UI.
        # Stored calls remain marked transport=test; no provider is contacted.
        from bookfactory import literature
        literature.independent_scene_review = lambda *_args, **_kwargs: True
        literature.require_current_scene_review_method = lambda *_args, **_kwargs: None
        return {'transport': 'synthetic'}

    @app.post('/test/sync-catalog/{connection_id}')
    def sync_catalog(connection_id: str):
        providers.sync_one(connection_id)
        return {'transport': 'synthetic'}

    @app.post('/test/run-job/{job_id}')
    def run_job(job_id: str):
        jobs.execute.run(job_id)
        return {'transport': 'synthetic'}

    @app.post('/test/run-book-audit/{audit_id}')
    def run_book_audit(audit_id: str):
        audit_worker.audit_book.run(audit_id)
        return {'transport': 'synthetic'}
