"""Native provider transports. Only caller-selected official endpoints are permitted."""

from dataclasses import dataclass, field
from contextlib import ExitStack
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import time

import httpx
from google import genai
from google.genai import types
from openai import OpenAI


class ProviderError(Exception):
    """Sanitized failure code suitable for persistence and UI."""


class DeferredRetry(ProviderError):
    """A 429 arrived before any generation output; delivery may be deferred."""

    def __init__(self, delay):
        super().__init__("rate_limit")
        self.delay = delay


def normalize_error(exc):
    if isinstance(exc, ProviderError):
        return str(exc)
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status == 429:
        if (
            getattr(exc, "code", "") == "insufficient_quota"
            or getattr(exc, "body", {})
            and "insufficient_quota" in str(getattr(exc, "body", {}))
        ):
            return "quota_exhausted"
        return "rate_limit"
    return {
        400: "schema_unsupported",
        401: "auth",
        403: "permission",
        404: "model_unavailable",
    }.get(status, "unknown_remote_outcome")


def retry_delay(exc, attempt):
    headers = getattr(getattr(exc, "response", None), "headers", {}) or {}
    value = headers.get("retry-after")
    if value:
        try:
            parsed = float(value)
            return max(0, parsed) if math.isfinite(parsed) else parsed
        except ValueError:
            try:
                date = parsedate_to_datetime(value)
                return max(0, (date - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                pass
    return 2 ** (attempt + 1)


def request_hop(adapter, operation, label):
    attempts = min(3, max(1, getattr(adapter, "network_attempts", 3)))
    # A persisted delay can only occur before the first hop completes. Carry
    # that hop's consumed attempts across deliveries; later continuations have
    # their own transport budget and are never reconstructed across deliveries.
    used = (
        getattr(adapter, "retry_attempts_used", 0)
        if not getattr(adapter, "completed_hops", 0)
        else 0
    )
    if used >= attempts:
        raise ProviderError("attempt_budget_exhausted")
    for attempt in range(attempts - used):
        if hasattr(adapter, "attempt_log"):
            adapter.attempt_log.append({"operation": label, "attempt": used + attempt + 1})
        try:
            result = operation()
            adapter.completed_hops = getattr(adapter, "completed_hops", 0) + 1
            return result
        except Exception as exc:
            if normalize_error(exc) != "rate_limit" or used + attempt + 1 >= attempts:
                if getattr(adapter, "completed_hops", 0):
                    raise ProviderError("unknown_remote_outcome") from exc
                raise
            delay = retry_delay(exc, attempt)
            if getattr(adapter, "completed_hops", 0) and (not math.isfinite(delay) or delay > 60):
                # The continuation cannot be resumed after this process exits.
                raise ProviderError("unknown_remote_outcome") from exc
            if not math.isfinite(delay) or delay > 31_536_000:
                # Do not overflow the stored deadline or shorten an implausible
                # provider cooldown; leave the run paused for an explicit retry.
                raise ProviderError("retry_after_unrepresentable") from exc
            if delay > 60:
                raise DeferredRetry(delay) from exc
            time.sleep(delay)


def stream_hop(adapter, create, label):
    sentinel = object()

    def open_stream():
        iterator = iter(create())
        try:
            return iterator, next(iterator, sentinel)
        except Exception:
            close = getattr(iterator, "close", None)
            if close:
                close()
            raise

    iterator, first = request_hop(adapter, open_stream, label)
    if first is sentinel:
        return
    try:
        yield first
        yield from iterator
    except Exception as exc:
        raise ProviderError("unknown_remote_outcome") from exc
    finally:
        close = getattr(iterator, "close", None)
        if close:
            close()


@dataclass
class Result:
    text: str
    model: str | None
    response_id: str | None
    usage: dict = field(default_factory=dict)
    hops: list = field(default_factory=list)


def metadata(value):
    return value.model_dump(mode="json", exclude_none=True) if value else {}


class OpenAIAdapter:
    def __init__(self, key):
        self.client = OpenAI(
            api_key=key,
            base_url="https://api.openai.com/v1",
            max_retries=0,
            http_client=httpx.Client(
                trust_env=False, timeout=httpx.Timeout(180, connect=10, write=30, pool=10)
            ),
        )

    def close(self):
        self.client.close()

    def list_models(self):
        for model in self.client.models.list():
            yield model.id, model.id, metadata(model), [], None, None

    def count_tokens(self, model, text):
        return self.client.responses.input_tokens.count(model=model, input=text).input_tokens

    def generate(self, model, family, instruction, payload, limit, schema=None, stream=False):
        args = dict(
            model=model,
            instructions=instruction,
            input=payload,
            max_output_tokens=limit,
            store=False,
        )
        if schema:
            args["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": "editorial_result",
                    "strict": True,
                    "schema": schema,
                }
            }
        if stream:
            with ExitStack() as stack:
                events = request_hop(
                    self,
                    lambda: stack.enter_context(self.client.responses.stream(**args)),
                    "responses_stream",
                )
                try:
                    for event in events:
                        if event.type == "response.output_text.delta" and getattr(
                            self, "on_delta", None
                        ):
                            self.on_delta(event.delta)
                    response = events.get_final_response()
                except Exception as exc:
                    # The remote stream was opened; even an apparently empty
                    # interruption cannot safely replay the initial request.
                    raise ProviderError("unknown_remote_outcome") from exc
        else:
            response = request_hop(self, lambda: self.client.responses.create(**args), "responses")
        if response.status != "completed":
            raise ProviderError("incomplete")
        for item in response.output:
            for part in getattr(item, "content", []) or []:
                if part.type == "refusal":
                    raise ProviderError("safety_block")
        if not response.output_text.strip():
            raise ProviderError("empty_result")
        return Result(response.output_text, response.model, response.id, metadata(response.usage))

    def embed(self, model, text):
        result = self.client.embeddings.create(model=model, input=[text])
        if len(result.data) != 1 or not result.data[0].embedding:
            raise ProviderError("embedding_cardinality")
        return result.data[0].embedding


def interaction_incomplete(reason, limit, usage):
    # These diagnostics reach durable job errors. Never copy provider messages,
    # continuation tokens or arbitrary status values into them.
    details = [f"incomplete/{reason}", f"limit={limit}"]
    for label, field in (("output", "total_output_tokens"), ("thought", "total_thought_tokens")):
        count = getattr(usage, field, None)
        if type(count) is int and 0 <= count <= 999_999_999:
            details.append(f"{label}={count}")
    return ProviderError(" ".join(details))


class GeminiAdapter:
    def __init__(self, key):
        self.client = genai.Client(
            api_key=key,
            vertexai=False,
            http_options=types.HttpOptions(
                base_url="https://generativelanguage.googleapis.com",
                # A full blind comparison includes two assessments and twelve
                # paired quotations. Allow a slow response before marking its
                # outcome unknown. Never repeat a possibly billed call here.
                timeout=300000,
                client_args={"trust_env": False},
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )

    def close(self):
        self.client.close()

    def list_models(self):
        pager = self.client.models.list(config={"page_size": 100})
        seen = set()
        while True:
            for model in pager.page:
                yield (
                    model.name,
                    model.display_name or model.name,
                    metadata(model),
                    model.supported_actions or [],
                    model.input_token_limit,
                    model.output_token_limit,
                )
            token = pager.config.get("page_token")
            if not token:
                return
            if token in seen or len(seen) >= 500:
                raise ProviderError("catalog_pagination_error")
            seen.add(token)
            pager.next_page()

    def count_tokens(self, model, text):
        return self.client.models.count_tokens(model=model, contents=text).total_tokens

    def embed(self, model, text):
        response = self.client.models.embed_content(model=model, contents=text)
        if len(response.embeddings or []) != 1 or not response.embeddings[0].values:
            raise ProviderError("embedding_cardinality")
        return response.embeddings[0].values

    def generate(self, model, family, instruction, payload, limit, schema=None, stream=False):
        if family == "interactions":
            return self.interact(
                model.removeprefix("models/"), instruction, payload, limit, schema, stream
            )
        config = {
            "system_instruction": instruction,
            "max_output_tokens": limit,
            "automatic_function_calling": {"disable": True},
        }
        if schema:
            config.update(response_mime_type="application/json", response_json_schema=schema)
        args = dict(model=model, contents=payload, config=config)
        events = (
            stream_hop(
                self,
                lambda: self.client.models.generate_content_stream(**args),
                "generateContent_stream",
            )
            if stream
            else [
                request_hop(
                    self, lambda: self.client.models.generate_content(**args), "generateContent"
                )
            ]
        )
        text = []
        finish = None
        last = None
        for response in events:
            last = response
            for candidate in (response.candidates or [])[:1]:
                finish = candidate.finish_reason or finish
                for part in getattr(candidate.content, "parts", []) or []:
                    if part.text and not part.thought:
                        text.append(part.text)
                        if stream and getattr(self, "on_delta", None):
                            self.on_delta(part.text)
        if finish != types.FinishReason.STOP:
            raise ProviderError(
                "safety_block"
                if str(finish).split(".")[-1] in {"SAFETY", "BLOCKLIST", "PROHIBITED_CONTENT"}
                else "incomplete"
            )
        if not "".join(text).strip():
            raise ProviderError("empty_result")
        return Result(
            "".join(text), last.model_version, last.response_id, metadata(last.usage_metadata)
        )

    def interact(self, model, instruction, payload, limit, schema, stream):
        args = dict(
            model=model,
            input=payload,
            system_instruction=instruction,
            store=False,
            automatic_continuation=False,
            generation_config={"max_output_tokens": limit},
        )
        # Carbon can exhaust the shared reasoning/output budget on scene
        # inventories and occurrence-by-occurrence reviews. Keep the provider
        # default for blind literary comparisons and other operations.
        fields = (schema or {}).get("properties", {})
        if model == "gemini-4-carbon" and (
            "facts" in fields or "occurrence_assessments" in fields
        ):
            args["generation_config"]["thinking_level"] = "medium"
        if schema:
            args["response_format"] = {
                "type": "text",
                "mime_type": "application/json",
                "schema": schema,
            }
        data = []
        hops = []
        started = time.monotonic()
        usage = None
        for hop in range(3):
            if time.monotonic() - started > 720:
                raise interaction_incomplete("continuation_deadline", limit, usage)
            if stream:
                current = []
                response = None
                for event in stream_hop(
                    self,
                    lambda: self.client.interactions.create(stream=True, **args),
                    f"interaction_stream_{hop}",
                ):
                    delta = getattr(event, "delta", None)
                    if getattr(delta, "type", None) == "text":
                        current.append(delta.text)
                        if getattr(self, "on_delta", None):
                            self.on_delta(delta.text)
                    if getattr(event, "event_type", None) == "interaction.completed":
                        response = event.interaction
                if response is None:
                    raise ProviderError("unknown_remote_outcome")
            else:
                response = request_hop(
                    self, lambda: self.client.interactions.create(**args), f"interaction_{hop}"
                )
                current = []
            status = str(response.status).lower()
            usage = getattr(response, "usage", None)
            if status not in {"completed", "requires_continuation"}:
                known = {"incomplete", "budget_exceeded", "failed", "cancelled",
                         "requires_action", "in_progress", "queued"}
                reason = "provider_" + (status if status in known else "unknown")
                raise interaction_incomplete(reason, limit, usage)
            if status == "requires_continuation" and not getattr(response, "continuation_token", None):
                raise interaction_incomplete("missing_continuation_token", limit, usage)
            part = (
                getattr(response, "output_text", None)
                or "".join(current)
                or "".join(
                    p.text
                    for s in (response.steps or [])
                    if getattr(s, "type", None) == "model_output"
                    for p in (s.content or [])
                    if getattr(p, "type", None) == "text"
                )
            )
            data.append(part)
            hops.append(
                {"id": response.id, "status": response.status, "usage": metadata(response.usage)}
            )
            if status == "completed":
                if not "".join(data).strip():
                    raise ProviderError("empty_result")
                return Result(
                    "".join(data), response.model, response.id, metadata(response.usage), hops
                )
            args["continuation_token"] = response.continuation_token
        raise interaction_incomplete("continuation_hops", limit, usage)
