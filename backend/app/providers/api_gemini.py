from urllib.parse import quote

from .api_common import JsonApiProvider, ProviderHttpError, chat_instruction, image_payload, schema_instruction


class GeminiProvider(JsonApiProvider):
    kind = "gemini"
    name = "Gemini API"
    default_base_url = "https://generativelanguage.googleapis.com/v1beta"
    default_api_prefix = "/v1beta"

    def _auth_headers(self, config):
        return {"x-goog-api-key": config["api_key"]} if config.get("api_key") else {}

    def _model_path(self):
        self._model_required()
        return "/models/" + quote(self.model.removeprefix("models/"), safe="")

    def _payload(self, contents):
        return {"contents": contents, "generationConfig": {"maxOutputTokens": self.max_tokens}}

    @staticmethod
    def _text(result):
        candidates = result.get("candidates", []) if isinstance(result, dict) else []
        if not candidates:
            return ""
        return "".join(
            item.get("text", "") for item in candidates[0].get("content", {}).get("parts", [])
            if isinstance(item, dict) and not item.get("thought", False)
        )

    @classmethod
    def _require_text(cls, result):
        answer = cls._text(result)
        if not answer.strip():
            raise RuntimeError("Gemini API returned no text")
        return answer

    async def generate(self, prompt, schema=None, *, section=""):
        instruction = schema_instruction(prompt, schema)
        payload = self._payload([{"role": "user", "parts": [{"text": instruction}]}])
        options = payload["generationConfig"]
        if schema is not None:
            options.update(responseMimeType="application/json", responseJsonSchema=schema)
        path = self._model_path() + ":generateContent"
        try:
            result = await self._request("POST", path, payload)
        except ProviderHttpError as exc:
            if schema is None or exc.status not in (400, 422):
                raise
            options.pop("responseJsonSchema")
            result = await self._request("POST", path, payload)
        return self._require_text(result)

    async def _check_model(self):
        try:
            await self._request("GET", self._model_path())
        except ProviderHttpError as exc:
            if exc.status not in (404, 405, 501):
                raise
            await super()._check_model()

    async def vision_ocr(self, image_path, mode):
        instruction, media_type, encoded = image_payload(image_path, mode)
        payload = self._payload([{"role": "user", "parts": [
            {"text": instruction}, {"inlineData": {"mimeType": media_type, "data": encoded}},
        ]}])
        return self._require_text(await self._request("POST", self._model_path() + ":generateContent", payload))

    async def stream_chat(self, messages, context):
        contents = [
            {
                "role": "model" if message["role"] == "assistant" else "user",
                "parts": [{"text": message["content"]}],
            }
            for message in messages
        ]
        payload = self._payload(contents)
        payload["systemInstruction"] = {"parts": [{"text": chat_instruction(context)}]}
        async for event in self._events(self._model_path() + ":streamGenerateContent?alt=sse", payload):
            if event.get("error"):
                raise RuntimeError("Gemini API reported a streaming error")
            if text := self._text(event):
                yield text
