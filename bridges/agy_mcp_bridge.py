"""Advertise the two local academic tools over MCP stdio."""

import argparse
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
import sys

from mcp.server.fastmcp import FastMCP

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from backend.app.providers.agy_adapter import AgyAcpProvider, AgyPrintProvider
from backend.app.providers.base import (
    BatchContext, TRANSLATION_SCHEMA, TranslateItem, extract_json, make_translation_prompt,
)


def create_server(provider: AgyPrintProvider | AgyAcpProvider) -> FastMCP:
    @asynccontextmanager
    async def lifespan(_server):
        try:
            yield {}
        finally:
            await provider.aclose()

    server = FastMCP("paper-doc2x-agy", lifespan=lifespan)

    @server.tool()
    async def translate_academic_batch(
        items_json: str = "", glossary_json: str = "{}", style: str = "academic_fluent",
        context_brief: str = "", prompt: str = "", output_schema: dict | None = None,
    ) -> str:
        """Translate protected academic blocks, or a prepared academic translation prompt."""
        schema = TRANSLATION_SCHEMA if output_schema is None else output_schema or None
        if not prompt:
            schema = TRANSLATION_SCHEMA
            items = json.loads(items_json)
            if not isinstance(items, list):
                raise ValueError("items_json must be an array of translation blocks.")
            prompt = make_translation_prompt(
                [TranslateItem.model_validate(item) for item in items],
                BatchContext(paper_brief=context_brief, glossary=json.loads(glossary_json), style_preset=style),
            )
        result = await provider.generate(prompt, schema)
        return json.dumps(extract_json(result), ensure_ascii=False) if schema is not None else result

    @server.tool()
    async def paper_qa(question: str, excerpts_json: str) -> str:
        """Answer a paper question from supplied excerpts and cite page locations."""
        excerpts = json.loads(excerpts_json)
        if not isinstance(excerpts, (list, dict)):
            raise ValueError("excerpts_json must be an array or object of paper excerpts.")
        prompt = (
            "Answer the question using only the supplied paper excerpts. Cite each supporting "
            "page as [p.X]. Say when the excerpts do not contain the answer.\n"
            + json.dumps({"question": question, "excerpts": excerpts}, ensure_ascii=False)
        )
        return await provider.generate(prompt)

    return server


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("print", "acp"), default="print")
    parser.add_argument("--binary", default=os.environ.get("PAPER_DOC2X_AGY_BINARY"))
    parser.add_argument("--model", default=os.environ.get("PAPER_DOC2X_AGY_MODEL"))
    parser.add_argument("--timeout", type=float, default=90)
    args = parser.parse_args()
    cls = AgyPrintProvider if args.mode == "print" else AgyAcpProvider
    provider = cls({"binary": args.binary, "model": args.model, "timeout_s": args.timeout})
    create_server(provider).run(transport="stdio")


if __name__ == "__main__":
    main()
