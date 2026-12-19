"""Alpha generation input, output, and validation (contract section 14.10)."""

import re
from dataclasses import dataclass, replace
from datetime import date
from typing import Literal, Protocol

from app.domain.retrieval import RetrievedChunk
from app.retrieval.lexical import normalize_stems, search_text

MAX_SOURCES = 10
# Horizontal spaces keep facts from consuming the next line or list item.
_SPACE = r"[ \t\u00a0\u202f]"
_MONTH_PATTERNS = (
    r"январ[ьяею]|янв|january|jan",
    r"феврал[ьяею]|фев|february|feb",
    r"март[аеу]?|мар|march|mar",
    r"апрел[ьяею]|апр|april|apr",
    r"ма[йяею]|may",
    r"июн[ьяею]|июн|june|jun",
    r"июл[ьяею]|июл|july|jul",
    r"август[аеу]?|авг|august|aug",
    r"сентябр[ьяею]|сен|сент|september|sep|sept",
    r"октябр[ьяею]|окт|october|oct",
    r"ноябр[ьяею]|ноя|november|nov",
    r"декабр[ьяею]|дек|december|dec",
)
_MONTH = "(?:" + "|".join(_MONTH_PATTERNS) + ")"
_YEAR_SUFFIX = rf"(?:{_SPACE}*(?:г(?:од(?:а)?)?\.?|year))?"
MONTH = re.compile(_MONTH + r"\b\.?", re.IGNORECASE)
_TEXT_DATE = re.compile(
    rf"(?P<day>\d{{1,2}})\.?{_SPACE}+(?P<month>{_MONTH})\.?{_SPACE}+"
    rf"(?P<year>\d{{4}}){_YEAR_SUFFIX}",
    re.IGNORECASE,
)
_DOTTED_DATE = re.compile(r"(?P<day>\d{1,2})\.(?P<month>\d{1,2})\.(?P<year>\d{4})")
_ISO_DATE = re.compile(r"(?P<year>\d{4})-(?P<month>\d{2})-(?P<day>\d{2})")
_MAGNITUDE = (
    r"(?:тысяч(?:а|и|у|ей)?|тыс\.?|миллион(?:а|ов)?|млн\.?|миллиард(?:а|ов)?|"
    r"млрд\.?|thousand|million|billion|k|m|bn)"
)
_PERCENT = r"(?:процент(?:а|ов|у|е|ом|ами|ах|ы)?|percent|per[ \t\u00a0\u202f]+cent)"
_CURRENCY = (
    r"(?:руб(?:л(?:ей|я|ь))?\.?|евро|доллар(?:ов|а)?|копе(?:ек|йка|йки)|"
    r"rubles?|rub|euros?|eur|dollars?|usd|cents?)"
)
NUMERIC_FACT = re.compile(
    rf"(?<!\w)(?:[€₽$]{_SPACE}*)?[+−-]?\d+"
    rf"(?:[.,/:–-]\d+|{_SPACE}\d{{3}}(?!\d))*"
    rf"(?:\.?{_SPACE}+{_MONTH}\b\.?(?:{_SPACE}+\d{{4}}{_YEAR_SUFFIX})?"
    rf"|{_SPACE}*[%€₽$]|{_SPACE}+{_MAGNITUDE}(?!\w)(?:{_SPACE}+(?:{_CURRENCY}(?!\w)|[€₽$]))?"
    rf"|{_SPACE}+(?:{_CURRENCY}|{_PERCENT})(?!\w))?",
    re.IGNORECASE,
)

LIST_MARKER = re.compile(r"(?m)^[ \t]*(?P<number>\d+)(?P<separator>[.)])[ \t]+(?=[^\s\d])")


def safe_span(
    text: str, start: int, end: int, numeric_matches: tuple[re.Match, ...] | None = None
) -> tuple[int, int]:
    """Trim partial words and numeric facts without extending the requested span."""
    original_start, original_end = start, end
    for match in numeric_matches if numeric_matches is not None else NUMERIC_FACT.finditer(text):
        if match.start() < start < match.end():
            start = match.end()
        if match.start() < end < match.end():
            end = match.start()
    while 0 < start < len(text) and text[start - 1].isalnum() and text[start].isalnum():
        start += 1
    while 0 < end < len(text) and text[end - 1].isalnum() and text[end].isalnum():
        end -= 1
    if start >= end:
        return original_start, original_start
    return max(start, original_start), min(end, original_end)


@dataclass(frozen=True, slots=True)
class ContextFragment:
    fragment_id: str
    chunk: RetrievedChunk
    label: str


def bounded_fragments(
    fragments: tuple[ContextFragment, ...], query: str
) -> tuple[ContextFragment, ...]:
    """Choose one relevant, exact span per retrieved chunk before model generation."""
    terms = set(normalize_stems(query))
    result = []
    for fragment in fragments:
        chunk = fragment.chunk
        if len(chunk.content) <= 4000:
            windows = [(0, len(chunk.content))]
        else:
            numeric_matches = tuple(NUMERIC_FACT.finditer(chunk.content))
            windows = [
                safe_span(
                    chunk.content, start, min(start + 4000, len(chunk.content)), numeric_matches
                )
                for start in range(0, len(chunk.content), 3500)
            ]

            def window_score(span, chunk=chunk):
                content = chunk.content[span[0] : span[1]]
                view = search_text(content, chunk.anchor.kind)
                stems = set(normalize_stems(content))
                if view != content:
                    stems.update(normalize_stems(view))
                return -len(terms & stems), span[0] == span[1]

            windows.sort(key=window_score)
        start, end = windows[0]
        if start == end:
            continue
        result.append(
            ContextFragment(
                f"F{len(result) + 1}",
                replace(
                    chunk,
                    content=chunk.content[start:end],
                    start_char=chunk.start_char + start,
                    end_char=chunk.start_char + end,
                ),
                fragment.label,
            )
        )
    return tuple(result)


@dataclass(frozen=True, slots=True)
class HistoryTurn:
    question: str
    answer: str


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    question: str
    fragments: tuple[ContextFragment, ...]
    history: tuple[HistoryTurn, ...] = ()
    allow_partial: bool = False


@dataclass(frozen=True, slots=True)
class GenerationResult:
    supported: Literal["full", "partial", "none"]
    answer: str
    used_fragments: tuple[str, ...]


class AlphaLLMAdapter(Protocol):
    def prepare_generation(self, request: GenerationRequest) -> GenerationRequest: ...

    def generate_prepared(self, request: GenerationRequest) -> GenerationResult: ...


class AlphaAdapterBridge:
    """Adapt legacy and test adapters once at the Alpha boundary."""

    def __init__(self, adapter):
        self.adapter = adapter

    def prepare_generation(self, request: GenerationRequest) -> GenerationRequest:
        prepare = getattr(self.adapter, "prepare_generation", None)
        return prepare(request) if prepare is not None else request

    def generate_prepared(self, request: GenerationRequest) -> GenerationResult:
        generate = getattr(self.adapter, "generate_prepared", None)
        if generate is not None:
            return generate(request)
        return self.adapter.generate(request)


INSUFFICIENT = GenerationResult("none", "", ())


def _normalize_numeric_fact(value: str) -> str:
    match = (
        _DOTTED_DATE.fullmatch(value) or _ISO_DATE.fullmatch(value) or _TEXT_DATE.fullmatch(value)
    )
    if match is not None:
        month_text = match.group("month")
        month = (
            int(month_text)
            if month_text.isdecimal()
            else next(
                number
                for number, pattern in enumerate(_MONTH_PATTERNS, start=1)
                if re.fullmatch(pattern, month_text, re.IGNORECASE)
            )
        )
        try:
            day = date(int(match.group("year")), month, int(match.group("day")))
            return "date:" + day.isoformat()
        except ValueError:
            pass
    return re.sub(
        r"(?:процент(?:а|ов|у|е|ом|ами|ах|ы)?|percent)$",
        "%",
        re.sub(r"\s+", "", value.casefold()).replace("−", "-"),
    )


def validate_generation_result(
    request: GenerationRequest, result: GenerationResult
) -> GenerationResult:
    """Discard answers that use unknown evidence or introduce numeric facts."""
    fragment_by_id = {fragment.fragment_id: fragment for fragment in request.fragments}
    used = tuple(dict.fromkeys(result.used_fragments))
    answer = result.answer.strip()
    if "\0" in answer or any("\ud800" <= char <= "\udfff" for char in answer):
        return INSUFFICIENT
    if (
        len(fragment_by_id) != len(request.fragments)
        or result.supported == "none"
        or (result.supported == "partial" and not request.allow_partial)
        or not answer
        or not 1 <= len(used) <= MAX_SOURCES
        or any(fragment_id not in fragment_by_id for fragment_id in used)
    ):
        return INSUFFICIENT

    def facts(text: str) -> set[str]:
        candidates = tuple(LIST_MARKER.finditer(text))
        markers = set()
        index = 0
        while index < len(candidates):
            first = candidates[index]
            run = [first]
            while index + 1 < len(candidates):
                current, following = candidates[index], candidates[index + 1]
                if (
                    int(following.group("number")) != int(current.group("number")) + 1
                    or following.group("separator") != first.group("separator")
                    or text[current.end() : following.start()].count("\n") != 1
                ):
                    break
                run.append(following)
                index += 1
            if (
                len(run) >= 2
                and int(first.group("number")) == 1
                and not any(MONTH.match(text, marker.end()) for marker in run)
            ):
                markers.update(marker.start() for marker in run)
            index += 1
        return {
            _normalize_numeric_fact(match.group())
            for match in NUMERIC_FACT.finditer(text)
            if not any(
                marker.start() in markers and marker.start() <= match.start() < marker.end()
                for marker in candidates
            )
        }

    supported_facts = set().union(*(facts(fragment_by_id[key].chunk.content) for key in used))
    if not facts(answer) <= supported_facts:
        return INSUFFICIENT
    return GenerationResult(result.supported, answer, used)
