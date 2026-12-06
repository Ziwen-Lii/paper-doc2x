from .api_common import JsonApiProvider, ProviderHttpError, chat_instruction, image_payload, schema_instruction


class OpenAICompatibleProvider(JsonApiProvider):
    kind = "openai_compat"
    name = "OpenAI-compatible API"
    default_base_url = "https://api.openai.com/v1"
    default_api_prefix = "/v1"

    max_tokens_field = "max_completion_tokens"

    def _auth_headers(self, config):
        api_key = config.get("api_key")
        return {"Authorization": f"Bearer {api_key}"} if api_key else {}

    def _payload(self, messages):
        self._model_required()
        payload = {"model": self.model, "messages": messages}
        # Compatible hosts may use the older name or omit this option entirely.
        field = self.config.get("max_tokens_field", self.max_tokens_field)
        if field in {"max_tokens", "max_completion_tokens"}:
            payload[field] = self.max_tokens
        return payload

    @staticmethod
    def _text(body):
        try:
            content = body["choices"][0]["message"]["content"]
        except (IndexError, KeyError, TypeError):
            content = None
        if isinstance(content, list):
            content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
        if not isinstance(content, str) or not content.strip():
            raise RuntimeError("OpenAI-compatible API returned no text")
        return content

    async def generate(self, prompt, schema=None, *, section=""):
        payload = self._payload([{"role": "user", "content": schema_instruction(prompt, schema)}])
        if schema is not None:
            payload["response_format"] = {"type": "json_object"}
        try:
            result = await self._request("POST", "/chat/completions", payload)
        except ProviderHttpError as exc:
            # Local compatible servers vary in the optional parameters they implement.
            optional = "response_format" in payload or any(
                key in payload for key in ("max_completion_tokens", "max_tokens")
            )
            if exc.status not in (400, 422) or not optional:
                raise
            for key in ("response_format", "max_completion_tokens", "max_tokens"):
                payload.pop(key, None)
            result = await self._request("POST", "/chat/completions", payload)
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
        return self._text(await self._request("POST", "/chat/completions", payload))

    async def stream_chat(self, messages, context):
        history = [{"role": "system", "content": chat_instruction(context)}] + messages
        payload = self._payload(history)
        payload["stream"] = True
        async for event in self._events("/chat/completions", payload):
            choices = event.get("choices") or []
            if choices and (text := choices[0].get("delta", {}).get("content")):
                yield text
