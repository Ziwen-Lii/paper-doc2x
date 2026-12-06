from collections import Counter
import re

PLACEHOLDER = re.compile(r"\[\[(?:MATH|CITE)_\d+\]\]")
TOKEN_SHAPE = re.compile(r"\[\[(?:MATH|CITE)_[^\[\]\s]*\]\]")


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
    for result in outputs:
        if result.id not in expected:
            raise TranslationValidationError("The response included an unexpected translation ID")
        if result.id in actual:
            raise TranslationValidationError(f"Duplicate translation ID {result.id}")
        actual[result.id] = result.zh

    accepted, errors = {}, {}
    for identifier, source in expected.items():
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
