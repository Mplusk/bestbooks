"""Opt-in worker for fenced batch-disclosure reviews.

The task is registered, but never scheduled while the release gate is off.
Actual source, model identity and PostgreSQL guards are checked independently.
"""

import json

from . import batch_disclosure, literature, scene_disclosure
from .jobs import celery


@celery.task(name='bookfactory.batch_disclosure', acks_late=True)
def run(task_id):
    if not batch_disclosure.WORKER_AVAILABLE:
        return
    from . import jobs, providers
    from .adapters import OllamaAdapter, OpenAIAdapter, DeepSeekAdapter, GigaChatAdapter
    from .capabilities import generation_limits
    from .db import SessionLocal
    from .permits import permit
    import httpx

    # The transaction commits the immutable dispatch before any external I/O.
    with SessionLocal.begin() as db:
        work = batch_disclosure.claim(db,task_id,providers.now())
    if not work:
        return
    adapter = None
    raw = None
    result = None
    try:
        # Re-read the current run, routes and connection after dispatch was
        # committed. Completion rechecks them once again before recording a
        # usable result. A committed running marker and PG triggers fence
        # source and configuration changes during the network call.
        with SessionLocal.begin() as db:
            task = db.get(batch_disclosure.BatchDisclosureTask,task_id)
            intent = db.get(batch_disclosure.BatchDisclosureIntent,task.intent_id)
            current = db.get(jobs.Run,intent.run_id)
            if task.status != 'running' or task.fence != work['fence']:
                return
            # A committed dispatch may complete while its campaign is paused.
            batch_disclosure.assert_current(db,current,intent,True)
            binding = work['binding']
            connection, model, family = providers.get_binding(db,binding)
            if (connection.provider not in batch_disclosure.PROVIDERS
                or connection.provider != binding['provider']
                or connection.managed
                or connection.generation != binding['credential_generation']
                or model.model != binding['model'] or family != binding['family']):
                raise ValueError('Маршрут модели изменился')
            adapter = providers.adapter(connection)
            adapter.network_attempts = 1
        client = getattr(adapter,'client',None)
        http_client = getattr(client,'_client',client)
        transport = ('provider' if type(adapter) in {OllamaAdapter,OpenAIAdapter,DeepSeekAdapter,GigaChatAdapter}
                     and isinstance(getattr(http_client,'_transport',None),httpx.HTTPTransport) else 'test')
        cap, limit = generation_limits(binding,64000,8000,
                                       unknown_output=max(16000,binding.get('output_limit') or 0),structured=True)
        # Count conservatively without a separate remote token-count request.
        total = (scene_disclosure.INSTRUCTION + work['payload']
                 + json.dumps(scene_disclosure.SCHEMA_V1,ensure_ascii=False)).encode('utf-8')
        if len(total) > cap * .9:
            raise ValueError('context_overflow')
        with jobs.heartbeat(task_id,work['fence'],batch_disclosure.BatchDisclosureTask), permit():
            answer = adapter.generate(binding['model'],family,scene_disclosure.INSTRUCTION,
                                      work['payload'],limit,scene_disclosure.SCHEMA_V1)
        raw = answer.text
        try:
            output = scene_disclosure.Review.model_validate_json(raw).model_dump()
        except ValueError:
            output = {}
        result = {'provider':binding['provider'],'model':binding['model'],'actual_model':answer.model,
                  'response_id':answer.response_id,'transport':transport,
                  'snapshot_hash':literature.manifest_hash(work['snapshot']),'output':output}
    except Exception:
        # A request may have left the process: unknown outcome is non-retryable.
        pass
    finally:
        if adapter:
            try:
                adapter.close()
            except Exception:
                pass
    with SessionLocal.begin() as db:
        batch_disclosure.finish(db,task_id,work['fence'],result=result,raw_response=raw,error=result is None)
