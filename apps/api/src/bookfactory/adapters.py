"""Native provider transports. Only caller-selected official endpoints are permitted."""
from dataclasses import dataclass, field
import time

import httpx
from google import genai
from google.genai import types
from openai import OpenAI

class ProviderError(Exception):
    """Sanitized failure code suitable for persistence and UI."""

def normalize_error(exc):
    if isinstance(exc, ProviderError):
        return str(exc)
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status == 429:
        if getattr(exc,"code","") == "insufficient_quota" or getattr(exc,"body",{} ) and "insufficient_quota" in str(getattr(exc,"body",{})):
            return "quota_exhausted"
        return "rate_limit"
    return {400:"schema_unsupported",401:"auth",403:"permission",404:"model_unavailable"}.get(status,"unknown_remote_outcome")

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
    def __init__(self,key):
        self.client = OpenAI(api_key=key, base_url="https://api.openai.com/v1",max_retries=0,
                            http_client=httpx.Client(trust_env=False, timeout=httpx.Timeout(180,connect=10,write=30,pool=10)))
    def close(self):
        self.client.close()

    def list_models(self):
        for model in self.client.models.list():
            yield model.id, model.id, metadata(model), [], None, None

    def count_tokens(self,model,text):
        return self.client.responses.input_tokens.count(model=model,input=text).input_tokens

    def generate(self,model,family,instruction,payload,limit,schema=None,stream=False):
        args = dict(model=model,instructions=instruction,input=payload,max_output_tokens=limit,store=False)
        if schema:
            args["text"]={"format":{"type":"json_schema","name":"editorial_result","strict":True,"schema":schema}}
        if stream:
            with self.client.responses.stream(**args) as events:
                for event in events:
                    if event.type=="response.output_text.delta" and getattr(self,"on_delta",None):
                        self.on_delta(event.delta)
                response=events.get_final_response()
        else:
            response=self.client.responses.create(**args)
        if response.status != "completed":
            raise ProviderError("incomplete")
        for item in response.output:
            for part in getattr(item,"content",[]) or []:
                if part.type == "refusal":
                    raise ProviderError("safety_block")
        if not response.output_text.strip():
            raise ProviderError("empty_result")
        return Result(response.output_text,response.model,response.id,metadata(response.usage))

    def embed(self,model,text):
        result=self.client.embeddings.create(model=model,input=[text])
        if len(result.data)!=1 or not result.data[0].embedding:
            raise ProviderError("embedding_cardinality")
        return result.data[0].embedding

class GeminiAdapter:
    def __init__(self,key):
        self.client = genai.Client(api_key=key,vertexai=False,http_options=types.HttpOptions(
            base_url="https://generativelanguage.googleapis.com",timeout=180000,
            client_args={"trust_env":False},retry_options=types.HttpRetryOptions(attempts=1)))
    def close(self):
        self.client.close()

    def list_models(self):
        pager=self.client.models.list(config={"page_size":100})
        seen=set()
        while True:
            for model in pager.page:
                yield model.name, model.display_name or model.name, metadata(model), model.supported_actions or [], model.input_token_limit, model.output_token_limit
            token=pager.config.get("page_token")
            if not token:
                return
            if token in seen or len(seen)>=500:
                raise ProviderError("catalog_pagination_error")
            seen.add(token)
            pager.next_page()

    def count_tokens(self,model,text):
        return self.client.models.count_tokens(model=model,contents=text).total_tokens

    def embed(self,model,text):
        response=self.client.models.embed_content(model=model,contents=text)
        if len(response.embeddings or [])!=1 or not response.embeddings[0].values:
            raise ProviderError("embedding_cardinality")
        return response.embeddings[0].values

    def generate(self,model,family,instruction,payload,limit,schema=None,stream=False):
        if family=="interactions":
            return self.interact(model.removeprefix("models/"),instruction,payload,limit,schema,stream)
        config = {"system_instruction":instruction,"max_output_tokens":limit,
                  "automatic_function_calling":{"disable":True}}
        if schema:
            config.update(response_mime_type="application/json",response_json_schema=schema)
        args=dict(model=model,contents=payload,config=config)
        events=self.client.models.generate_content_stream(**args) if stream else [self.client.models.generate_content(**args)]
        text=[]
        finish=None
        last=None
        for response in events:
            last=response
            for candidate in (response.candidates or [])[:1]:
                finish=candidate.finish_reason or finish
                for part in getattr(candidate.content,"parts",[]) or []:
                    if part.text and not part.thought:
                        text.append(part.text)
                        if stream and getattr(self,"on_delta",None):
                            self.on_delta(part.text)
        if finish != types.FinishReason.STOP:
            raise ProviderError("safety_block" if str(finish).split(".")[-1] in {"SAFETY","BLOCKLIST","PROHIBITED_CONTENT"} else "incomplete")
        if not "".join(text).strip():
            raise ProviderError("empty_result")
        return Result("".join(text),last.model_version,last.response_id,metadata(last.usage_metadata))

    def interact(self,model,instruction,payload,limit,schema,stream):
        args=dict(model=model,input=payload,system_instruction=instruction,store=False,
                  automatic_continuation=False,generation_config={"max_output_tokens":limit})
        if schema:
            args["response_format"]={"type":"text","mime_type":"application/json","schema":schema}
        data=[]
        hops=[]
        started=time.monotonic()
        for hop in range(3):
            if time.monotonic()-started>720:
                raise ProviderError("incomplete")
            if stream:
                current=[]
                response=None
                for event in self.client.interactions.create(stream=True,**args):
                    delta=getattr(event,"delta",None)
                    if getattr(delta,"type",None)=="text":
                        current.append(delta.text)
                        if getattr(self,"on_delta",None):
                            self.on_delta(delta.text)
                    if getattr(event,"event_type",None)=="interaction.completed":
                        response=event.interaction
                if response is None:
                    raise ProviderError("unknown_remote_outcome")
            else:
                response=self.client.interactions.create(**args)
                current=[]
            part=getattr(response,"output_text",None) or "".join(current) or "".join(
                p.text for s in (response.steps or []) if getattr(s,"type",None)=="model_output"
                for p in (s.content or []) if getattr(p,"type",None)=="text")
            data.append(part)
            hops.append({"id":response.id,"status":response.status,"usage":metadata(response.usage)})
            if str(response.status).lower()=="completed":
                if not "".join(data).strip():
                    raise ProviderError("empty_result")
                return Result("".join(data),response.model,response.id,metadata(response.usage),hops)
            if str(response.status).lower()!="requires_continuation" or not response.continuation_token:
                raise ProviderError("incomplete")
            args["continuation_token"]=response.continuation_token
        raise ProviderError("incomplete")

