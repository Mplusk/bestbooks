"""Native provider transports. Only caller-selected official endpoints are permitted."""

from dataclasses import dataclass, field
from contextlib import ExitStack
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import math
import time
import json
import os
import re
import ssl
from uuid import uuid4

import httpx
from google import genai
from google.genai import types
from openai import OpenAI


class ProviderError(Exception):
    """Sanitized failure code suitable for persistence and UI."""


_TRANSPORT_ERROR_TYPES = (
    (httpx.ReadTimeout, "read_timeout"),
    (httpx.ConnectTimeout, "connect_timeout"),
    (httpx.ConnectError, "connect_error"),
    (httpx.WriteTimeout, "write_timeout"),
    (httpx.PoolTimeout, "pool_timeout"),
    (httpx.ProtocolError, "protocol_error"),
)
TRANSPORT_ERROR_KINDS = frozenset({"transport_error", *(code for _, code in _TRANSPORT_ERROR_TYPES)})


def _semantic_wire(self, adapter_kind, instruction, payload, schema, options):
    """Optional semantic-only hook, before delivery and without headers."""
    callback = getattr(self, 'on_semantic_wire', None)
    if callback is not None:
        callback(adapter_kind, instruction, payload, schema, options)


def google_api_blocked():
    # Missing or unknown values fail closed. Only an explicit false enables it.
    return os.getenv("BOOKFACTORY_BLOCK_GOOGLE_API", "true").strip().lower() != "false"


def require_google_api():
    if google_api_blocked():
        raise ProviderError("Google API отключён настройкой сервера")


class DeferredRetry(ProviderError):
    """A 429 arrived before any generation output; delivery may be deferred."""

    def __init__(self, delay):
        super().__init__("rate_limit")
        self.delay = delay


def normalize_error(exc):
    if isinstance(exc, ProviderError):
        return str(exc)
    if getattr(exc, "status_code", None) == 409 and getattr(exc, "detail", None) == "Google API отключён настройкой сервера":
        return "Google API отключён настройкой сервера"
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


def _before_network(adapter):
    """Optional per-request guard; normal/manual adapters have no callback."""
    callback=getattr(adapter,'on_before_network',None)
    if callback is not None:
        callback()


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
        # Check each attempt, not merely the enclosing generate call.
        _before_network(adapter)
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
    provider_request_id: str | None = None
    identifier_source: str | None = None


def metadata(value):
    return value.model_dump(mode="json", exclude_none=True) if value else {}


class GigaChatAdapter:
    """GigaChat v1 with OAuth. TLS verification is always enabled."""

    def __init__(self, key, scope="GIGACHAT_API_PERS"):
        if scope not in {"GIGACHAT_API_PERS", "GIGACHAT_API_B2B", "GIGACHAT_API_CORP"}:
            raise ProviderError("invalid_scope")
        context = ssl.create_default_context()
        if ca := os.getenv("GIGACHAT_CA_FILE"):
            context.load_verify_locations(cafile=ca)
        self.client = httpx.Client(verify=context, trust_env=False,
                                   timeout=httpx.Timeout(300, connect=15, write=30, pool=10),
                                   follow_redirects=False)
        self.key, self.scope = key, scope
        self.token, self.expires = None, 0

    def close(self):
        self.client.close()

    @staticmethod
    def check(response):
        if response.status_code == 429:
            raise ProviderError("rate_limit")
        if response.status_code >= 400 or response.status_code < 200 or response.status_code >= 300:
            raise ProviderError({400: "schema_unsupported", 401: "auth", 403: "permission", 404: "model_unavailable"}.get(response.status_code, "unknown_remote_outcome"))
        return response

    def auth(self):
        if self.token and time.time() + 30 < self.expires:
            return self.token
        _before_network(self)
        r = self.check(self.client.post(
            "https://ngw.devices.sberbank.ru:9443/api/v2/oauth",
            headers={"Authorization": "Basic " + self.key, "RqUID": str(uuid4()), "Accept": "application/json"},
            data={"scope": self.scope},
        ))
        data = r.json()
        if not isinstance(data.get("access_token"), str) or not isinstance(data.get("expires_at"), (int, float)):
            raise ProviderError("auth")
        self.token, self.expires = data["access_token"], data["expires_at"] / 1000
        return self.token

    def headers(self):
        return {"Authorization": "Bearer " + self.auth(), "Accept": "application/json"}

    def list_models(self):
        headers=self.headers()
        _before_network(self)
        result = self.check(self.client.get("https://api.giga.chat/v1/models", headers=headers)).json()
        for item in result.get("data", []):
            name = item.get("id")
            if isinstance(name, str) and name:
                yield name, name, item, [], None, None

    def count_tokens(self, model, text):
        # Count the entire prompt and schema with the same model tokenizer.
        # Callers retain a safety margin for message framing. If the endpoint
        # fails or returns an unexpected result, they use a byte upper bound.
        headers=self.headers()
        _before_network(self)
        response = self.check(self.client.post(
            "https://api.giga.chat/v1/tokens/count",
            headers=headers,
            json={"model": model, "input": [text]},
        )).json()
        if not isinstance(response, list) or len(response) != 1 or not isinstance(response[0], dict):
            raise ProviderError("token_count_unavailable")
        value = response[0].get("tokens")
        if type(value) is not int or value < 0 or (text and not value):
            raise ProviderError("token_count_unavailable")
        return value

    def embed(self, model, text):
        headers=self.headers()
        _before_network(self)
        result = self.check(self.client.post("https://api.giga.chat/v1/embeddings",
                    headers=headers, json={"model": model, "input": [text]})).json()
        data = result.get("data", [])
        if len(data) != 1 or not data[0].get("embedding"):
            raise ProviderError("embedding_cardinality")
        return data[0]["embedding"]

    def generate(self, model, family, instruction, payload, limit, schema=None, stream=False):
        if family != "chatCompletions":
            raise ProviderError("schema_unsupported")
        body = {"model": model, "messages": [{"role": "system", "content": instruction},
                {"role": "user", "content": payload}], "max_tokens": limit, "stream": stream}
        if schema:
            body["response_format"] = {"type": "json_schema", "schema": schema, "strict": True}
        _semantic_wire(self, 'gigachat', instruction, payload, schema,
                       {key:value for key,value in body.items() if key != 'messages'})
        headers = self.headers()
        provider_request_id = None
        def response_request_id(response):
            value = response.headers.get("x-request-id")
            if isinstance(value, str) and re.fullmatch(
                r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", value
            ):
                return value.lower()
            return None
        if stream:
            chunks, usage, actual, ident, finish = [], {}, None, None, None
            _before_network(self)
            with self.client.stream("POST", "https://api.giga.chat/v1/chat/completions",
                                    headers=headers, json=body) as response:
                self.check(response)
                provider_request_id = response_request_id(response)
                try:
                    for line in response.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        event = json.loads(raw)
                        actual, ident = event.get("model", actual), event.get("id", ident)
                        usage = event.get("usage") or usage
                        for c in event.get("choices", []):
                            part = c.get("delta", {}).get("content") or ""
                            chunks.append(part)
                            if part and getattr(self, "on_delta", None):
                                self.on_delta(part)
                            finish = c.get("finish_reason") or finish
                except Exception as exc:
                    raise ProviderError("unknown_remote_outcome") from exc
            text = "".join(chunks)
        else:
            response = request_hop(self, lambda: self.check(self.client.post(
                "https://api.giga.chat/v1/chat/completions", headers=headers, json=body)), "chat_completions")
            provider_request_id = response_request_id(response)
            result = response.json()
            choices = result.get("choices") or []
            if len(choices) != 1:
                raise ProviderError("empty_result")
            text = choices[0].get("message", {}).get("content") or ""
            finish, actual, ident, usage = choices[0].get("finish_reason"), result.get("model"), result.get("id"), result.get("usage") or {}
        receipt = getattr(self, "on_semantic_raw_response", None)
        if receipt is not None and isinstance(text, str):
            receipt(Result(text, actual, ident, usage))
        if finish != "stop":
            exc = ProviderError("incomplete")
            allowed = {"length", "blacklist", "content_filter", "function_call", "error"}
            bounded_usage = DeepSeekAdapter.incomplete_details("length", None, None, usage).get("usage")
            exc.bookfactory_result = {
                "provider_finish_reason": finish if isinstance(finish, str) and finish in allowed else "unknown",
                **({"usage": bounded_usage} if bounded_usage else {}),
            }
            raise exc
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("empty_result")
        return Result(text, actual, ident, usage, provider_request_id=provider_request_id,
                      identifier_source="response_header" if provider_request_id else None)


class ChatCompletionsAdapter:
    endpoint: str

    def __init__(self, key):
        self.client = httpx.Client(
            headers={"Authorization": "Bearer " + key, "Accept": "application/json"},
            trust_env=False, timeout=httpx.Timeout(300, connect=15, write=30, pool=10),
            follow_redirects=False,
        )

    def close(self):
        self.client.close()

    @staticmethod
    def check(response):
        if response.status_code == 402:
            raise ProviderError("quota_exhausted")
        return GigaChatAdapter.check(response)

    def models_response(self):
        result = self.check(self.client.get(self.endpoint + "/models")).json()
        data = result.get("data") if isinstance(result, dict) else None
        if not isinstance(data, list):
            raise ProviderError("invalid_catalog")
        for item in data:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str) or not item["id"] or len(item["id"]) > 512:
                raise ProviderError("invalid_catalog")
        return data

    def count_tokens(self, model, text):
        raise ProviderError("token_count_unavailable")

    def embed(self, model, text):
        raise ProviderError("schema_unsupported")

    def request_options(self, model, schema, stream):
        return {}

    def schema_instruction(self, schema):
        return "\nReturn a JSON object matching this JSON schema exactly:\n" + json.dumps(schema, ensure_ascii=False)

    def incomplete(self, finish, actual, ident, usage):
        return ProviderError("incomplete")

    def validate_identity(self, requested, actual):
        pass

    def inference_options(self, limit, schema):
        return {}

    def generate(self, model, family, instruction, payload, limit, schema=None, stream=False):
        if family != "chatCompletions":
            raise ProviderError("schema_unsupported")
        if schema:
            instruction += self.schema_instruction(schema)
        body = {"model": model, "messages": [{"role": "system", "content": instruction},
                {"role": "user", "content": payload}], "max_tokens": limit, "stream": stream,
                **self.request_options(model, schema, stream)}
        _semantic_wire(self, 'chat_completions', instruction, payload, schema,
                       {key:value for key,value in body.items() if key != 'messages'})
        url = self.endpoint + "/chat/completions"
        request = {"json": body, **self.inference_options(limit, schema)}
        if stream:
            chunks, usage, actual, ident, finish = [], {}, None, None, None
            with self.client.stream("POST", url, **request) as response:
                self.check(response)
                try:
                    for line in response.iter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            break
                        event = json.loads(raw)
                        actual, ident = event.get("model") or actual, event.get("id") or ident
                        usage = event.get("usage") or usage
                        for choice in event.get("choices", []):
                            delta = choice.get("delta") or {}
                            if delta.get("refusal"):
                                raise ProviderError("safety_block")
                            part = delta.get("content") or ""
                            if part:
                                self.validate_identity(model, actual)
                            chunks.append(part)
                            if part and getattr(self, "on_delta", None):
                                self.on_delta(part)
                            finish = choice.get("finish_reason") or finish
                except ProviderError:
                    raise
                except Exception as exc:
                    raise ProviderError("unknown_remote_outcome") from exc
            text = "".join(chunks)
        else:
            result = request_hop(self, lambda: self.check(self.client.post(
                url, **request)), "chat_completions").json()
            choices = result.get("choices") or []
            if len(choices) != 1:
                raise ProviderError("empty_result")
            message = choices[0].get("message") or {}
            if message.get("refusal"):
                raise ProviderError("safety_block")
            text = message.get("content") or ""
            finish, actual, ident, usage = choices[0].get("finish_reason"), result.get("model"), result.get("id"), result.get("usage") or {}
        receipt = getattr(self, "on_semantic_raw_response", None)
        if receipt is not None and isinstance(text, str):
            receipt(Result(text, actual, ident, usage))
        if finish != "stop":
            raise self.incomplete(finish, actual, ident, usage)
        if not isinstance(text, str) or not text.strip():
            raise ProviderError("empty_result")
        self.validate_identity(model, actual)
        if schema:
            try:
                parsed = json.loads(text)
                if not isinstance(parsed, dict):
                    raise ValueError("JSON object required")
            except (ValueError, TypeError) as exc:
                from .structured_repair import repair_json_text

                repaired = repair_json_text(text)
                try:
                    parsed = json.loads(repaired)
                    if not isinstance(parsed, dict):
                        raise ValueError("JSON object required")
                    text = repaired
                except (ValueError, TypeError):
                    raise ProviderError("invalid_structured_output") from exc
        return Result(text, actual, ident, usage)


class DeepSeekAdapter(ChatCompletionsAdapter):
    """DeepSeek Chat Completions. JSON mode does not enforce a schema remotely."""

    endpoint = "https://api.deepseek.com"

    def list_models(self):
        for item in self.models_response():
            il, ol = item.get("context_window"), item.get("max_output_tokens")
            il = il if type(il) is int and il > 0 else None
            ol = ol if type(ol) is int and ol > 0 else None
            yield item["id"], item.get("name") or item["id"], item, [], il, ol

    def request_options(self, model, schema, stream):
        if not schema:
            return {}
        options = {"response_format": {"type": "json_object"}}
        if model == "deepseek-flash":
            # Keep the reply budget available for the structured report.
            options["thinking"] = {"type": "disabled"}
        return options

    def incomplete(self, finish, actual, ident, usage):
        exc = ProviderError("incomplete")
        exc.bookfactory_result = self.incomplete_details(finish, actual, ident, usage)
        return exc

    @staticmethod
    def incomplete_details(finish, actual, ident, usage):
        """Keep bounded response metadata only; never persist response text."""
        allowed = {"length", "content_filter", "tool_calls", "insufficient_system_resource", "aborted"}
        details = {"provider_finish_reason": finish if isinstance(finish, str) and finish in allowed else "unknown"}
        # Restrict identifiers to documented model families and UUIDs. A
        # provider-controlled string must not become an arbitrary log channel.
        if isinstance(actual, str) and re.fullmatch(
            r"(?i:deepseek-(?:flash|v4-pro|v4-flash|v4-flash-vision-exp|v4\.1-flash)(?:-[0-9]{4})?)", actual
        ):
            details["actual_model"] = actual
        if isinstance(ident, str) and re.fullmatch(
            r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", ident
        ):
            details["response_id"] = ident
        counters = {}
        if isinstance(usage, dict):
            for key in ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens"):
                value = usage.get(key)
                if type(value) is int and 0 <= value <= 2**63 - 1:
                    counters[key] = value
            extra = usage.get("completion_tokens_details")
            if isinstance(extra, dict):
                numeric = {k: v for k in ("reasoning_tokens", "safety_tokens")
                           if type(v := extra.get(k)) is int and 0 <= v <= 2**63 - 1}
                if numeric:
                    counters["completion_tokens_details"] = numeric
        if counters:
            details["usage"] = counters
        return details


OLLAMA_BOOK_MODELS = frozenset({"glm-5.3", "glm-5.3-flash", "kimi-k3.1-pro", "deepseek-v4-pro"})


class OllamaAdapter(ChatCompletionsAdapter):
    """Ollama Cloud accepts a JSON instruction, with validation performed locally."""

    endpoint = "https://ollama.com/v1"

    # Opt-in only. A caller using this must also record the setting with the
    # request's frozen routing evidence. Unset retains the provider default.
    structured_glm_reasoning_effort = None

    def inference_options(self, limit, schema):
        if schema and limit >= 64000:
            return {"timeout": httpx.Timeout(600, connect=15, write=30, pool=10)}
        return super().inference_options(limit, schema)

    def generate(self, model, family, instruction, payload, limit, schema=None, stream=False):
        try:
            return super().generate(model, family, instruction, payload, limit, schema, stream)
        except (httpx.TransportError, ProviderError) as exc:
            cause = exc.__cause__ if isinstance(exc, ProviderError) and str(exc) == "unknown_remote_outcome" else exc
            if not isinstance(cause, httpx.TransportError):
                raise
            reason = next((code for kind, code in _TRANSPORT_ERROR_TYPES if isinstance(cause, kind)), "transport_error")
            failure = ProviderError("unknown_remote_outcome")
            failure.bookfactory_result = {"transport_error": reason}
            raise failure from exc

    def incomplete(self, finish, actual, ident, usage):
        exc = ProviderError("incomplete")
        exc.bookfactory_result = self.incomplete_details(finish, usage)
        return exc

    @staticmethod
    def incomplete_details(finish, usage):
        """Keep only bounded non-secret provider status and token counts."""
        allowed = {"length", "content_filter", "tool_calls", "stop"}
        details = {"provider_finish_reason": finish if isinstance(finish, str) and finish in allowed else "unknown"}
        if isinstance(usage, dict):
            counters = {
                key: value for key in ("prompt_tokens", "completion_tokens", "total_tokens", "prompt_cache_hit_tokens", "prompt_cache_miss_tokens")
                if type(value := usage.get(key)) is int and 0 <= value <= 2**63 - 1
            }
            input_details = usage.get("prompt_tokens_details")
            if isinstance(input_details, dict):
                cached = input_details.get("cached_tokens")
                if type(cached) is int and 0 <= cached <= 2**63 - 1:
                    counters["prompt_tokens_details"] = {"cached_tokens": cached}
            extra = usage.get("completion_tokens_details")
            if isinstance(extra, dict):
                value = extra.get("reasoning_tokens")
                if type(value) is int and 0 <= value <= 2**63 - 1:
                    counters["completion_tokens_details"] = {"reasoning_tokens": value}
            if counters:
                details["usage"] = counters
        return details

    def list_models(self):
        models = {item["id"]: item for item in self.models_response()}
        # The catalog can list only a dated DeepSeek revision. Look up the
        # requested official alias explicitly, without mapping it to that row.
        alias = "deepseek-v4-pro"
        if alias not in models and any(model.startswith(alias + ":") for model in models):
            response = self.client.get(self.endpoint + "/models/" + alias)
            if response.status_code != 404:
                item = self.check(response).json()
                if not isinstance(item, dict) or item.get("id") != alias:
                    raise ProviderError("invalid_catalog")
                models[alias] = item
        for model, item in models.items():
            methods, context = self.model_details(model) if model in OLLAMA_BOOK_MODELS else ([], None)
            yield model, model, item, methods, context, None

    def model_details(self, model):
        response = self.client.post("https://ollama.com/api/show", json={"model": model})
        if response.status_code == 404:
            return [], None
        item = self.check(response).json()
        if not isinstance(item, dict):
            raise ProviderError("invalid_catalog")
        methods = item.get("capabilities")
        methods = [value for value in methods if isinstance(value, str)] if isinstance(methods, list) else []
        info = item.get("model_info")
        architecture = info.get("general.architecture") if isinstance(info, dict) else None
        context = info.get(architecture + ".context_length") if isinstance(architecture, str) else None
        return methods, context if type(context) is int and 0 < context <= 5_000_000 else None

    def request_options(self, model, schema, stream):
        # Cloud inference has no native schema mode. Lower variability for JSON
        # and leave full local Pydantic validation to each caller.
        options = {"temperature": 0} if schema else {}
        effort = self.structured_glm_reasoning_effort
        if effort is not None:
            if effort not in {"low", "high", "max"}:
                raise ValueError("unsupported GLM reasoning effort")
            if schema and model.casefold().partition(":")[0] in {"glm-5.3", "glm-5.3-flash", "glm-5.4"}:
                options["reasoning_effort"] = effort
        if stream:
            options["stream_options"] = {"include_usage": True}
        return options

    def schema_instruction(self, schema):
        return (
            "\nReturn only a standalone JSON object, without Markdown fences or surrounding prose."
            + super().schema_instruction(schema)
        )

    def validate_identity(self, requested, actual):
        if not isinstance(actual, str) or not re.fullmatch(r"[A-Za-z0-9._:/-]{1,256}", actual):
            raise ProviderError("invalid_model_identity")
        expected = requested.casefold()
        returned = actual.casefold()
        if returned != expected and (":" in expected or returned.partition(":")[0] != expected):
            raise ProviderError("invalid_model_identity")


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
        _semantic_wire(self, 'openai_responses', instruction, payload, schema,
                       {key:value for key,value in args.items() if key not in {'instructions','input'}})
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
        receipt = getattr(self, "on_semantic_raw_response", None)
        response_text = getattr(response, "output_text", None)
        if receipt is not None and isinstance(response_text, str):
            receipt(Result(response_text, getattr(response, "model", None), getattr(response, "id", None), {}))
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
        require_google_api()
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
        require_google_api()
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
        require_google_api()
        return self.client.models.count_tokens(model=model, contents=text).total_tokens

    def embed(self, model, text):
        require_google_api()
        response = self.client.models.embed_content(model=model, contents=text)
        if len(response.embeddings or []) != 1 or not response.embeddings[0].values:
            raise ProviderError("embedding_cardinality")
        return response.embeddings[0].values

    def generate(self, model, family, instruction, payload, limit, schema=None, stream=False):
        require_google_api()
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
        require_google_api()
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
