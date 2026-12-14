"""Small readers that normalize one field of a verdict and report what is wrong with it."""

import re
from typing import Any

Errors = list[str]
_DIGITS = re.compile(r"[0-9]{1,15}")


def clean(value: object) -> str:
    """Return the stripped text of a string value, or an empty string for anything else."""
    return value.strip() if isinstance(value, str) else ""


def sequence(data: dict[str, Any], key: str, errors: Errors) -> list[Any]:
    """Return the list under `key`, an empty one when absent; a non-list is an error."""
    value = data.get(key)
    if value is None:
        return []
    if not isinstance(value, list):
        errors.append(f"{key} must be a list")
        return []
    return value


def records(
    data: dict[str, Any], key: str, required_text: tuple[str, ...], errors: Errors
) -> list[dict[str, Any]]:
    """Return the list under `key` as dicts whose `required_text` fields are non-empty strings."""
    result = []
    for number, item in enumerate(sequence(data, key, errors), 1):
        if not isinstance(item, dict):
            errors.append(f"{key}[{number}] must be an object")
            continue
        result.append(_with_text(item, f"{key}[{number}]", required_text, errors))
    return result


def _with_text(
    item: dict[str, Any], where: str, required_text: tuple[str, ...], errors: Errors
) -> dict[str, Any]:
    record = dict(item)
    for name in required_text:
        record[name] = clean(item.get(name))
        if not record[name]:
            errors.append(f"{where}: missing {name}")
    return record


def line_number(value: object, allow_zero: bool, where: str, errors: Errors) -> int:
    """Return the line as an integer; text such as "12" is accepted, `true` and `1.5` are not."""
    minimum = 0 if allow_zero else 1
    text = str(value).strip()
    number = int(text) if _DIGITS.fullmatch(text) else None
    if number is None or number < minimum:
        errors.append(f"{where}: line must be an integer >= {minimum}")
        return 0
    return number


def questions(data: dict[str, Any], key: str, errors: Errors) -> list[dict[str, Any]]:
    """Closed questions: numbered options, one of them recommended, a reason."""
    result = records(data, key, ("question", "reason"), errors)
    for number, question in enumerate(result, 1):
        where = f"{key}[{number}]"
        options = question.get("options")
        question["options"] = [clean(option) for option in options] if isinstance(options, list) else []
        question["recommended"] = clean(question.get("recommended"))
        if not question["options"] or not question["recommended"]:
            errors.append(f"{where}: a closed question needs options and recommended")
        elif question["recommended"] not in question["options"]:
            errors.append(f"{where}: recommended must be one of the options")
    return result


def choice(value: str, allowed: tuple[str, ...], where: str, errors: Errors) -> str:
    """Return `value` and record an error when it is not one of `allowed`."""
    if value not in allowed:
        errors.append(f"{where} must be {'|'.join(allowed)}")
    return value
