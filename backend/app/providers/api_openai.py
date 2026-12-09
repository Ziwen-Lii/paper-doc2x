from .api_common import JsonApiProvider, ProviderHttpError, chat_instruction, image_payload, schema_instruction
from .base import ProviderError


class OpenAICompatibleProvider(JsonApiProvider):
    kind = "openai_compat"
    name = "OpenAI-compatible API"
    default_base_url = "https://api.openai.com/v1"
    default_api_prefix = "/v1"

    max_tokens_field = "max_completion_tokens"

    def __init__(self, config: dict):
        super().__init__(config)
        self._resolved_tokens_field: str | None = config.get("max_tokens_field", self.max_tokens_field)
        self._supports_json_mode: bool = True

    def _auth_headers(self, config):
        api_key = config.get("api_key")
        return {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def _payload(self, messages):
        self._model_required()
        payload = {"model": self.model, "messages": messages}
        # Compatible hosts may use the older name or omit this option entirely.
        if self._resolved_tokens_field in {"max_tokens", "max_completion_tokens"}:
            payload[self._resolved_tokens_field] = self.max_tokens
        return payload

    @staticmethod
    def _text(body):
        try:
            choice = body["choices"][0]
            content = choice["message"]["content"]
            finish_reason = choice.get("finish_reason")
        except (IndexError, KeyError, TypeError):
            content = None
            finish_reason = None
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            reason = f" (finish_reason={finish_reason})" if finish_reason else ""
            raise ProviderError(f"OpenAI-compatible API returned no text{reason}")
        return content

    async def _post_with_fallback(self, payload: dict):
        try:
            return await self._request("POST", "/chat/completions", payload)
        except ProviderHttpError as exc:
            optional = "response_format" in payload or any(
                key in payload for key in ("max_completion_tokens", "max_tokens")
            )
            if exc.status not in (400, 422) or not optional:
                raise
            detail = (exc.detail or "").lower()
            if "response_format" in payload and ("response_format" in detail or "json" in detail or "max_completion_tokens" not in detail):
                payload.pop("response_format", None)
                self._supports_json_mode = False
            if "max_completion_tokens" in payload and (
                "max_completion_tokens" in detail or "response_format" not in detail
            ):
                payload.pop("max_completion_tokens", None)
                if "max_completion_tokens" in detail:
                    payload["max_tokens"] = self.max_tokens
                    self._resolved_tokens_field = "max_tokens"
                else:
                    self._resolved_tokens_field = None
            elif "max_tokens" in payload and "max_tokens" in detail:
                payload.pop("max_tokens", None)
                self._resolved_tokens_field = None
            try:
                return await self._request("POST", "/chat/completions", payload)
            except ProviderHttpError as second:
                if second.status not in (400, 422):
                    raise
                if any(k in payload for k in ("response_format", "max_completion_tokens", "max_tokens")):
                    for key in ("response_format", "max_completion_tokens", "max_tokens"):
                        payload.pop(key, None)
                    self._supports_json_mode = False
                    self._resolved_tokens_field = None
                    return await self._request("POST", "/chat/completions", payload)
                raise

    async def generate(self, prompt, schema=None, *, section=""):
        payload = self._payload([{"role": "user", "content": schema_instruction(prompt, schema)}])
        if schema is not None and self._supports_json_mode:
            payload["response_format"] = {"type": "json_object"}
        result = await self._post_with_fallback(payload)
        return self._text(result)

    async def _check_model(self):
        self._model_required()
        try:
            data = await self._request("GET", "/models")
        except ProviderHttpError as exc:
            if exc.status not in (404, 405, 501):
                raise
        else:
            rows = data.get("data", []) if isinstance(data, dict) else []
            models = {item.get("id") for item in rows if isinstance(item, dict)}
            if self.model in models:
                return
        await super()._check_model()

    async def vision_ocr(self, image_path, mode):
        instruction, media_type, encoded = image_payload(image_path, mode)
        payload = self._payload([{"role": "user", "content": [
            {"type": "text", "text": instruction},
            {"type": "image_url", "image_url": {"url": f"data:{media_type};base64,{encoded}"}},
        ]}])
        if mode == "page" and self._supports_json_mode:
            payload["response_format"] = {"type": "json_object"}
        return self._text(await self._post_with_fallback(payload))

    async def stream_chat(self, messages, context):
        history = [{"role": "system", "content": chat_instruction(context)}] + messages
        payload = self._payload(history)
        payload["stream"] = True
        try:
            async for event in self._events("/chat/completions", payload):
                if isinstance(event.get("error"), dict):
                    raise ProviderError(str(event["error"].get("message") or "OpenAI-compatible API streaming error"))
                choices = event.get("choices") or []
                delta = choices[0].get("delta") if choices and isinstance(choices[0], dict) else None
                if isinstance(delta, dict) and (text := delta.get("content")):
                    yield text
        except ProviderHttpError as exc:
            if exc.status not in (400, 422) or "max_completion_tokens" not in payload:
                raise
            payload.pop("max_completion_tokens", None)
            payload["max_tokens"] = self.max_tokens
            self._resolved_tokens_field = "max_tokens"
            async for event in self._events("/chat/completions", payload):
                if isinstance(event.get("error"), dict):
                    raise ProviderError(str(event["error"].get("message") or "OpenAI-compatible API streaming error"))
                choices = event.get("choices") or []
                delta = choices[0].get("delta") if choices and isinstance(choices[0], dict) else None
                if isinstance(delta, dict) and (text := delta.get("content")):
                    yield text
