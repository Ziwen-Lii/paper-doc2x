from collections.abc import Iterable, Iterator
from dataclasses import dataclass
import hashlib
import json
import re

from ..providers.base import BatchContext, TranslateItem
from .validator import PLACEHOLDER, TranslationValidationError, validate_placeholders

API_KINDS = {"openai_compat", "anthropic", "gemini"}
HIGH_THROUGHPUT_KINDS = API_KINDS | {"codex_app_server"}
SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+|(?<=[。！？])")
EAST_ASIAN = re.compile(r"[\u2e80-\u9fff\uac00-\ud7ff]")


@dataclass(frozen=True)
class Unit:
    item: TranslateItem
    blocks: tuple[dict, ...]
    section: str
    preceding: str
    token_maps: tuple[dict[str, str], ...]


def _make_unit(parts: list[dict], preceding: str) -> Unit:
    if len(parts) == 1:
        block = parts[0]
        return Unit(
            TranslateItem(id=block["id"], type=block["block_type"], text=block["source_md"]),
            (block,), block["section_path"], preceding, ({},),
        )

    counts = {"MATH": 0, "CITE": 0}
    texts, inverses = [], []
    for block in parts:
        mapping = {}

        def replace(match):
            original = match[0]
            if original not in mapping:
                kind = original[2:].split("_", 1)[0]
                mapping[original] = f"[[{kind}_{counts[kind]}]]"
                counts[kind] += 1
            return mapping[original]

        texts.append(PLACEHOLDER.sub(replace, block["source_md"]))
        inverses.append({global_token: local for local, global_token in mapping.items()})

    first = parts[0]
    joined = texts[0]
    for nxt in texts[1:]:
        if joined.endswith("-") and len(joined) >= 2 and joined[-2].isalpha() and nxt[:1].islower():
            joined = joined[:-1] + nxt
        else:
            joined = joined + " " + nxt
    return Unit(
        TranslateItem(id=first["id"], type=first["block_type"], text=joined),
        tuple(parts), first["section_path"], preceding, tuple(inverses),
    )


def create_units(rows: Iterable[dict], preceding_by_id: dict[str, str]) -> Iterator[Unit]:
    """Group split paragraphs sharing merge_group_id even across intervening captions/tables."""
    row_list = list(rows)
    groups: dict[str, list[dict]] = {}
    for block in row_list:
        gid = block.get("merge_group_id")
        if gid:
            groups.setdefault(gid, []).append(block)
    for parts in groups.values():
        parts.sort(key=lambda b: b.get("merge_part", 0))

    emitted_groups: set[str] = set()
    for block in row_list:
        gid = block.get("merge_group_id")
        if gid and gid in groups and len(groups[gid]) > 1:
            if gid in emitted_groups:
                continue
            parts = groups[gid]
            contiguous = all(
                parts[i].get("merge_part", 0) == parts[i - 1].get("merge_part", 0) + 1
                for i in range(1, len(parts))
            )
            if contiguous:
                emitted_groups.add(gid)
                yield _make_unit(parts, preceding_by_id.get(parts[0]["id"], ""))
                continue
        yield _make_unit([block], preceding_by_id.get(block["id"], ""))


def preceding_context(rows: Iterable[dict]) -> dict[str, str]:
    contexts = {}
    previous = ""
    for block in rows:
        contexts[block["id"]] = previous
        if block["block_type"] in {"paragraph", "caption", "footnote", "heading", "title", "reference"}:
            previous = " ".join(SENTENCE_BREAK.split(block["source_text"])[-2:])[-650:]
    return contexts


def batch_units(units: Iterable[Unit], kind: str) -> Iterator[list[Unit]]:
    target, max_items = (1200, 8) if kind in HIGH_THROUGHPUT_KINDS else (750, 5)
    batch = []
    used = 0
    for unit in units:
        text = unit.item.text
        cjk = len(EAST_ASIAN.findall(text))
        estimate = max(1, (len(text) - cjk) // 4 + cjk) + 12
        if batch and (len(batch) >= max_items or used + estimate > target or batch[-1].section != unit.section):
            yield batch
            batch = []
            used = 0
        batch.append(unit)
        used += estimate
    if batch:
        yield batch


def matched_terms(glossary: dict[str, str], source: str) -> dict[str, str]:
    folded = source.casefold()
    return {
        term: target for term, target in glossary.items()
        if (
            re.search(r"(?<!\w)" + re.escape(term.casefold()) + r"(?!\w)", folded)
            if term.isascii() and term[:1].isalnum() and term[-1:].isalnum()
            else term.casefold() in folded
        )
    }


def context_for(document: dict, job: dict, units: list[Unit], glossary: dict[str, str]) -> BatchContext:
    return BatchContext(
        source_lang=document["source_lang"],
        target_lang=document["target_lang"],
        style_preset=job["style_preset"],
        paper_brief=document.get("meta", {}).get("paper_brief", ""),
        section_path=units[0].section,
        glossary=matched_terms(glossary, " ".join(unit.item.text for unit in units)),
        prev_context=units[0].preceding,
        instruction=job["instruction"],
    )


def cache_key(unit: Unit, context: BatchContext, provider_id: str = "") -> str:
    payload = [
        unit.item.text,
        [part["source_md"] for part in unit.blocks],
        context.source_lang,
        context.target_lang,
        context.style_preset,
        sorted(matched_terms(context.glossary, unit.item.text).items()),
        context.instruction,
        provider_id,
    ]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def split_translation(unit: Unit, translated: str) -> list[str]:
    if len(unit.blocks) == 1:
        validate_placeholders(unit.item.text, translated)
        return [translated.strip()]

    owners = {token: i for i, tokens in enumerate(unit.token_maps) for token in tokens}
    tokens = list(PLACEHOLDER.finditer(translated))
    lengths = [max(1, len(block["source_md"])) for block in unit.blocks]
    total = sum(lengths)
    cumulative = 0
    boundaries = [0]
    for part, length in enumerate(lengths[:-1]):
        cumulative += length
        ideal = round(len(translated) * cumulative / total)
        lower = max(
            [boundaries[-1] + 1] + [m.end() for m in tokens if owners.get(m[0], part + 1) <= part]
        )
        upper = min(
            [len(translated) - len(lengths) + part + 1]
            + [m.start() for m in tokens if owners.get(m[0], part) > part]
        )
        if lower > upper:
            raise TranslationValidationError("Keep placeholders from each source paragraph in their original paragraph order")
        near = min(max(ideal, lower), upper)
        candidates = range(max(lower, near - 12), min(upper, near + 12) + 1)
        boundary = min(
            candidates,
            key=lambda pos: (
                0 if translated[pos - 1] in "。！？；，.!?;," else 1 if translated[pos - 1].isspace() else 2,
                abs(pos - ideal),
            ),
        )
        boundaries.append(boundary)
    boundaries.append(len(translated))

    result = []
    for index, local_tokens in enumerate(unit.token_maps):
        text = translated[boundaries[index]:boundaries[index + 1]].strip()
        text = PLACEHOLDER.sub(lambda match: local_tokens.get(match[0], match[0]), text)
        validate_placeholders(unit.blocks[index]["source_md"], text)
        result.append(text)
    return result
