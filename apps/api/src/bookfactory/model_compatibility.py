"""Only reject models when the provider's metadata explicitly excludes an operation.

OpenAI's Models list does not promise endpoint or modality capabilities. Absence
of such metadata is unknown, never a reason to infer support from a model name.
"""


def compatibility(provider, methods, raw):
    actions = {
        str(x).lower().removeprefix("models.") for x in (methods or []) if isinstance(x, str)
    }
    data = raw if isinstance(raw, dict) else {}
    result = {
        key: {"state": "unknown", "reason": "Нужна проверка операции на этом подключении"}
        for key in ("generation", "embeddings")
    }
    if provider == "deepseek":
        result["embeddings"] = {"state": "unsupported", "reason": "DeepSeek не поддерживает эмбеддинги в этом подключении"}
    if provider == "ollama":
        result["embeddings"] = {"state": "unsupported", "reason": "Эмбеддинги через подключение Ollama Cloud недоступны"}
    output = (
        data.get("supported_output_types")
        or data.get("supportedOutputTypes")
        or data.get("output_modalities")
    )
    if isinstance(output, list) and output and all(isinstance(x, str) for x in output):
        kinds = {x.upper() for x in output}
        # Only treat a fully understood, explicit list as exclusion evidence.
        if kinds <= {"TEXT", "IMAGE", "AUDIO", "VIDEO"} and "TEXT" not in kinds:
            result["generation"] = {
                "state": "unsupported",
                "reason": "Метаданные указывают вывод только медиа, без текста",
            }
    if provider == "gemini":
        # supported_actions is an enumerated provider field. Restrict negative
        # inference to known dedicated operations, never an absent/empty list.
        dedicated = {
            "embedcontent",
            "asyncbatchembedcontent",
            "predict",
            "predictlongrunning",
            "generatevideos",
        }
        if actions & dedicated and "generatecontent" not in actions:
            result["generation"] = {
                "state": "unsupported",
                "reason": "Каталог указывает специализированный метод без generateContent",
            }
        if "generatecontent" in actions and not actions & {
            "embedcontent",
            "asyncbatchembedcontent",
        }:
            result["embeddings"] = {
                "state": "unsupported",
                "reason": "Каталог не указывает метод embedContent",
            }
    return result


def category(operation):
    return "embeddings" if operation == "embeddings" else "generation"
