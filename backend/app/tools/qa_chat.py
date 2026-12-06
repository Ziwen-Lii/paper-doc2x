"""Rank local paper excerpts and validate the page references in streamed answers."""

from collections import Counter
from dataclasses import dataclass, field
from math import log
import re


_WORDS = re.compile(r"[\u3400-\u9fff]+|[^\W_\u3400-\u9fff]+", re.UNICODE)
_CJK = re.compile(r"[\u3400-\u9fff]")
_STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "did", "do", "does", "for",
    "from", "how", "in", "is", "it", "of", "on", "or", "page", "paper", "p", "that", "the",
    "their", "they", "this", "to", "was", "were", "what", "when", "where", "which", "who",
    "with", "would", "you", "你的", "什么", "如何", "作者", "论文", "是否", "这个",
}
_PAGE_QUERY = re.compile(r"\b(?:p\.|page)\s*(\d+)\b|第\s*(\d+)\s*页", re.IGNORECASE)
_CITATION = re.compile(r"\[\s*p\s*\.\s*([0-9]{1,6})\s*\]", re.IGNORECASE)
_PARTIAL = re.compile(r"\[\s*(?:p\s*(?:\.\s*[0-9]*\s*)?)?", re.IGNORECASE)
_CONTENT_BLOCKS = {"title", "heading", "paragraph", "caption", "footnote", "reference", "table"}


def terms(text: str) -> list[str]:
    tokens = []
    for match in _WORDS.finditer(text.casefold()):
        word = match[0]
        if _CJK.match(word):
            tokens.extend(word)
            tokens.extend(word[index:index + 2] for index in range(len(word) - 1) if word[index:index + 2] not in _STOP)
        elif word not in _STOP and (len(word) > 1 or word.isdigit()):
            tokens.append(word)
    return tokens


@dataclass(frozen=True)
class Excerpt:
    page: int
    block_id: str
    section: str
    source: str

    def for_prompt(self) -> str:
        heading = f" · {self.section}" if self.section else ""
        return f"[p.{self.page}]{heading}\n{self.source}"


def _excerpt(text: str, keys: list[str], limit: int = 740) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= limit:
        return cleaned
    folded = cleaned.casefold()
    places = [position for key in keys if len(key) > 1 and (position := folded.find(key)) != -1]
    first = max(0, min(places) - 90) if places else 0
    first = min(first, len(cleaned) - limit)
    return ("…" if first else "") + cleaned[first:first + limit] + ("…" if first + limit < len(cleaned) else "")


def retrieve(blocks: list[dict], question: str, limit: int = 7) -> list[Excerpt]:
    candidates = [block for block in blocks if block.get("block_type") in _CONTENT_BLOCKS and block.get("source_text", "").strip()]
    if not candidates or limit < 1:
        return []
    query = Counter(terms(question))
    targets = {int(match[1] or match[2]) for match in _PAGE_QUERY.finditer(question)}
    corpus = [
        Counter(terms(" ".join((
            block["source_text"], block.get("translated_md") or "", block.get("section_path") or "",
        ))))
        for block in candidates
    ]
    sizes = [max(1, words.total()) for words in corpus]
    average = sum(sizes) / len(corpus)
    frequencies = Counter(word for words in corpus for word in query if word in words)
    weights = {
        word: log(1 + (len(corpus) - count + 0.5) / (count + 0.5))
        for word, count in frequencies.items()
    }
    scores = []
    for index, (block, words, size) in enumerate(zip(candidates, corpus, sizes, strict=True)):
        denominator = 1.2 * (0.25 + 0.75 * size / average)
        score = sum(
            weights[word] * count * 2.2 * words[word] / (words[word] + denominator)
            for word, count in query.items() if words[word]
        )
        scores.append((block["page_no"] in targets, score, index))
    ranked = sorted(scores, key=lambda item: (-item[0], -item[1], item[2]))
    per_page = Counter()
    excerpts = []
    for targeted, score, index in ranked:
        block = candidates[index]
        number = block["page_no"]
        if per_page[number] >= (5 if targeted else 3):
            continue
        if not targeted and score == 0 and len(excerpts) >= 3:
            break
        source = _excerpt(block["source_text"], list(query))
        excerpts.append(Excerpt(number, block["id"], block.get("section_path") or "", source))
        per_page[number] += 1
        if len(excerpts) == limit:
            break
    return excerpts


@dataclass
class CitationStream:
    """Hold an unfinished citation between tokens and never emit unsupported anchors."""

    allowed: set[int]
    found: set[int] = field(default_factory=set)
    pending: str = ""

    def feed(self, text: str, *, final: bool = False) -> str:
        text = self.pending + text
        self.pending = ""
        last = text.rfind("[")
        if last >= 0 and len(text) - last <= 40 and _PARTIAL.fullmatch(text[last:]):
            if not final:
                self.pending = text[last:]
            else:
                # A truncated page citation cannot serve as evidence.
                if not text[last:].strip().lower().startswith("[p"):
                    return _CITATION.sub(self._replace, text)
            text = text[:last]
        return _CITATION.sub(self._replace, text)

    def _replace(self, match: re.Match) -> str:
        number = int(match[1])
        if number not in self.allowed:
            return ""
        self.found.add(number)
        return f"[p.{number}]"
