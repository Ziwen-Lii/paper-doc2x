from urllib.parse import quote

from .api_common import (
    JsonApiProvider, ProviderHttpError, chat_instruction, image_payload,
    normalize_chat_messages, schema_instruction,
)
from .base import ProviderError


class AnthropicProvider(JsonApiProvider):
    kind = "anthropic"
    name = "Anthropic API"
    default_base_url = "https://api.anthropic.com/v1"
    default_api_prefix = "/v1"

    def __init__(self, config: dict):
        super().__init__(config)
        self._supports_output_config = True

    def _auth_headers(self, config):
        headers = {"anthropic-version": str(config.get("api_version") or "2023-06-01")}
        if api_key := config.get("api_key"):
            headers["x-api-key"] = api_key
        return headers

    def _payload(self, messages):
        self._model_required()
        return {"model": self.model, "max_tokens": self.max_tokens, "messages": messages}

    @staticmethod
    def _text(result):
        content = result.get("content", []) if isinstance(result, dict) else []
        answer = "".join(
            block.get("text", "") for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
        if not answer.strip():
            reason = result.get("stop_reason") if isinstance(result, dict) else None
            suffix = f" (stop_reason={reason})" if reason else ""
            raise ProviderError(f"Anthropic API returned no text{suffix}")
        return answer

    async def generate(self, prompt, schema=None, *, section=""):
        user = {"role": "user", "content": schema_instruction(prompt, schema)}
        payload = self._payload([user])
        if schema is not None and self._supports_output_config:
            payload["output_config"] = {"format": {"type": "json_schema", "schema": schema}}
        try:
            result = await self._request("POST", "/messages", payload)
        except ProviderHttpError as exc:
            if "output_config" not in payload or exc.status not in (400, 422):
                raise
            self._supports_output_config = False
            payload.pop("output_config", None)
            result = await self._request("POST", "/messages", payload)
        return self._text(result)

    async def _check_model(self):
        self._model_required()
        try:
            await self._request("GET", "/models/" + quote(self.model, safe=""))
        except ProviderHttpError as exc:
            if exc.status not in (404, 405, 501):
                raise
            await super()._check_model()

    async def vision_ocr(self, image_path, mode):
        instruction, media_type, encoded = image_payload(image_path, mode)
        payload = self._payload([{"role": "user", "content": [
            {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": encoded}},
            {"type": "text", "text": instruction},
        ]}])
        return self._text(await self._request("POST", "/messages", payload))

    async def stream_chat(self, messages, context):
        payload = self._payload(normalize_chat_messages(messages))
        payload.update(system=chat_instruction(context), stream=True)
        async for event in self._events("/messages", payload):
            if event.get("type") == "error":
                err = event.get("error")
                msg = err.get("message") if isinstance(err, dict) else str(err or "")
                raise ProviderError(f"Anthropic API streaming error: {msg}" if msg else "Anthropic API reported a streaming error")
            if event.get("type") == "content_block_delta":
                delta = event.get("delta") or {}
                if delta.get("type") == "text_delta" and (text := delta.get("text")):
                    yield text
