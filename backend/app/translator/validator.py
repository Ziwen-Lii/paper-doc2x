from collections import Counter
import re

PLACEHOLDER = re.compile(r"\[\[(?:MATH|CITE)_\d+\]\]")
TOKEN_SHAPE = re.compile(r"\[\[\s*(?:MATH|CITE)\s*_[^\[\]]*\]\]", re.I)


class TranslationValidationError(ValueError):
    pass


def validate_placeholders(source: str, translated: str) -> None:
    if not translated.strip():
        raise TranslationValidationError("Translation is empty")
    if any(not PLACEHOLDER.fullmatch(token) for token in TOKEN_SHAPE.findall(translated)):
        raise TranslationValidationError("The response has a malformed math or citation placeholder")
    expected = Counter(PLACEHOLDER.findall(source))
    received = Counter(PLACEHOLDER.findall(translated))
    problems = []
    if missing := list((expected - received).elements()):
        problems.append("Missing placeholder " + ", ".join(missing))
    if added := list((received - expected).elements()):
        problems.append("Unexpected placeholder " + ", ".join(added))
    if problems:
        raise TranslationValidationError(". ".join(problems))


def validate_batch(items, outputs) -> tuple[dict[str, str], dict[str, str]]:
    expected = {item.id: item.text for item in items}
    actual = {}
    duplicates: set[str] = set()
    unexpected = 0
    for result in outputs:
        if result.id not in expected:
            unexpected += 1
            continue
        if result.id in actual:
            duplicates.add(result.id)
            continue
        actual[result.id] = result.zh

    if not actual and unexpected:
        raise TranslationValidationError("The response included only unexpected translation IDs")

    accepted, errors = {}, {}
    for identifier, source in expected.items():
        if identifier in duplicates:
            errors[identifier] = f"Duplicate translation ID {identifier}"
            continue
        if identifier not in actual:
            errors[identifier] = f"Missing translation ID {identifier}"
            continue
        try:
            validate_placeholders(source, actual[identifier])
        except TranslationValidationError as error:
            errors[identifier] = str(error)
        else:
            accepted[identifier] = actual[identifier].strip()
    return accepted, errors
