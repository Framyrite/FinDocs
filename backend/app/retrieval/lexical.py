"""Deterministic lexical retrieval over persisted document chunks."""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import groupby
from typing import Protocol

from app.documents.models import Document, DocumentStatus
from app.processing.models import Chunk, DocumentBlock, ProcessingResult

TOP_K = 3
MIN_COVERAGE = 0.6
FALLBACK_COVERAGE = 0.5
MIN_FALLBACK_MATCHES = 3

# Query-only grammatical terms. Stored chunks keep their original normalization.
QUERY_FILLER_STEMS = frozenset({"был", "были", "было", "каком", "кем", "году"})
ROMAN_DIGITS = frozenset("IVXLCDM")
ACRONYM_WORD = re.compile(r"([A-Z]{2,5})(?:[1-9])?", re.ASCII)

STOP_WORDS = frozenset(
    [
        "без",
        "для",
        "если",
        "или",
        "как",
        "какой",
        "когда",
        "который",
        "между",
        "может",
        "над",
        "надо",
        "наш",
        "него",
        "нее",
        "нет",
        "они",
        "она",
        "оно",
        "при",
        "про",
        "сам",
        "свой",
        "так",
        "также",
        "там",
        "тогда",
        "того",
        "тоже",
        "уже",
        "чем",
        "чего",
        "через",
        "что",
        "эта",
        "это",
        "этот",
        "эти",
    ]
)

# Stems use five characters. Longer prefixes already match without joining.
PDF_WORD_BREAK = re.compile(
    r"(?<!\w)([A-Za-zА-Яа-яЁё][a-zа-яё]{0,3})[-\u00ad\u2010][ \t]*\r?\n[ \t]*(?=[a-zа-яё])"
)


def search_text(text: str, kind: str) -> str:
    """Build a transient PDF search view without changing stored evidence."""
    if kind != "pdf" or "\n" not in text:
        return text
    return PDF_WORD_BREAK.sub(r"\1", text)


# Longer joins are used only for the PDF tie-breaker, not retrieval coverage.
PDF_LONG_WORD_BREAK = re.compile(
    r"(?<!\w)([A-Za-zА-Яа-яЁё][a-zа-яё]*)[-\u00ad\u2010][ \t]*\r?\n[ \t]*(?=[a-zа-яё])"
)


QUERY_SOURCE_PHRASES = re.compile(
    r"\b(?:упомина(?:ется|ются)\s+в|согласно)\s+(?:статье|тексте|тексту|документе|документу|отч[её]те|отч[её]ту)(?!\s*(?:№\s*)?\d)\b",
    re.IGNORECASE,
)

# Only an explicit sentence lookup can use the quoted prefix alone.
SENTENCE_LOOKUP = re.compile(
    r"(?:приведи(?:те)?|найди(?:те)?|покажи(?:те)?)\s+(?:дословно\s+)?предложение"
    r"(?:\s+из\s+(?:документа|текста))?,?\s+(?:которое\s+начинается|начинающееся)"
    r'\s+со\s+слов\s+(?:«([^»]+)»|„([^“]+)“|“([^”]+)”|"([^"]+)")'
    r"[.!?]?(?:\s+сохрани(?:те)?\s+(?:исходн(?:ую|ое)\s+)?(?:запись|написание)"
    r"\s+(?:числа|суммы|даты|валюты)(?:\s+и\s+валюты)?"
    r"(?:\s+как\s+в\s+(?:тексте|оригинале|документе))?\.?)?",
    re.IGNORECASE,
)

WORD_PATTERN = re.compile(r"[^\W_]+", re.UNICODE)


def normalize_stems(text: str) -> list[str]:
    """Normalize Unicode words according to the MVP 0.2 contract."""
    normalized = text.lower().replace("ё", "е")

    return [
        word[:5]
        for word in WORD_PATTERN.findall(normalized)
        if len(word) >= 3 and word not in STOP_WORDS
    ]


def _latin_acronyms(text: str) -> set[str]:
    """Find Latin abbreviations, including a trailing one-digit footnote."""
    acronyms = set()
    for word in WORD_PATTERN.findall(text):
        match = ACRONYM_WORD.fullmatch(word)
        if match is None:
            continue
        acronym = match.group(1)
        if not set(acronym) <= ROMAN_DIGITS:
            acronyms.add(acronym.lower())
    return acronyms


def _is_compound(question: str) -> bool:
    """Treat coordinated questions conservatively during fallback."""
    return "&" in question or "и" in [word.casefold() for word in WORD_PATTERN.findall(question)]


class SearchableDocument(Protocol):
    """A ready document paired with its persisted processing result."""

    document: Document
    result: ProcessingResult


@dataclass(frozen=True, slots=True)
class RankedChunk:
    """A matching chunk with its original block and ranking metrics."""

    document: Document
    block: DocumentBlock
    chunk: Chunk
    coverage: float
    match_count: int


@dataclass(frozen=True, slots=True)
class LexicalMatch:
    """Score for a text at its input position; ties retain input order."""

    index: int
    coverage: float
    match_count: int
    acronym_hits: int


def rank_texts(
    question: str,
    texts: Iterable[str],
    *,
    kinds: Iterable[str] | None = None,
    pages: Iterable[int | None] | None = None,
    positions: Iterable[int] | None = None,
    single_document: bool = False,
) -> list[LexicalMatch]:
    """Apply guarded lexical ranking, expanding grammar only after a refusal."""
    texts = list(texts)
    formats = list(kinds) if kinds is not None else None
    page_list = list(pages) if pages is not None else None
    position_list = list(positions) if positions is not None else None
    if (
        single_document
        and formats is not None
        and page_list is not None
        and position_list is not None
    ):
        bibliography = _bibliographic_matches(question, texts, formats, page_list, position_list)
        if bibliography:
            return bibliography
    expanded = QUERY_SOURCE_PHRASES.sub(" ", question)
    expanded = re.sub(r"\bв\s+какие\s+(годы)\b", r"в \1", expanded, flags=re.IGNORECASE)
    if not _is_compound(question):
        expanded = re.sub(r"\b(?:какая|какие|сколько)\b", " ", expanded, flags=re.IGNORECASE)
    if not (set(normalize_stems(expanded)) - QUERY_FILLER_STEMS) and not _latin_acronyms(question):
        return []
    original = _rank_texts(question, texts, formats)
    if single_document:
        ordinal = _ordinal_match(question, texts, formats)
        if ordinal and all(item.index != ordinal[0].index for item in original):
            # Preserve the order of the normal ranking, including PDF tie-breakers.
            candidate = ordinal[0]
            position = next(
                (i for i, hit in enumerate(original) if hit.coverage < candidate.coverage),
                len(original),
            )
            original.insert(position, candidate)
            return original[:TOP_K]
    if not original and expanded != question:
        original = _rank_texts(expanded, texts, formats, guard_question=question)
    if original:
        return original

    return _sentence_prefix_matches(question, texts, formats)


def _sentence_prefix_matches(question, texts, formats):
    """Match literal opening words only after normal retrieval found nothing."""
    lookup = SENTENCE_LOOKUP.fullmatch(question.strip())
    if not lookup:
        return []
    phrase = next(group for group in lookup.groups() if group is not None)
    terms = normalize_stems(phrase)
    if len(set(terms)) < 2:
        return []
    literal = r"\s+".join(map(re.escape, phrase.split()))
    pattern = re.compile(r"(?:^|[.!?])\s*" + literal + r"(?!\w)", re.I | re.M)
    hits = []
    for index, text in enumerate(texts):
        view = search_text(text, formats[index]) if formats else text
        if pattern.search(view):
            hits.append(LexicalMatch(index, 1.0, len(terms), len(_latin_acronyms(phrase))))
            if len(hits) == TOP_K:
                break
    return hits


def _ordinal_match(question, texts, formats):
    """Find a specific ordinal-and-noun phrase, guarded by its requested context."""
    if _is_compound(question) or _latin_acronyms(question):
        return []
    words = WORD_PATTERN.findall(question)
    if any(w.isdecimal() or (i > 0 and w.istitle()) for i, w in enumerate(words)):
        return []
    stems = [w.lower().replace("ё", "е")[:5] for w in words]
    ordinals = {"первы", "второ", "трети", "четве", "пятый"}
    pairs = [
        (stems[i], stems[-1])
        for i in range(len(stems) - 1)
        if stems[i] in ordinals
        and 0 < len(stems) - 1 - i <= 3
        and len(stems[-1]) >= 4
        and stems[-1] not in ordinals
    ]
    if not pairs:
        return []
    chronological = any(w.startswith("хроно") for w in stems)
    found = []
    for i, text in enumerate(texts):
        view = search_text(text, formats[i]) if formats else text
        tokens = [
            (m.group().lower().replace("ё", "е")[:5], m.start())
            for m in WORD_PATTERN.finditer(view)
        ]
        for (one, pos), (two, _) in zip(tokens, tokens[1:], strict=False):
            if (one, two) not in pairs:
                continue
            if (
                chronological
                and len(
                    set(re.findall(r"(?<!\d)(?:1[0-9]{3}|20[0-9]{2})(?!\d)", view[pos : pos + 350]))
                )
                < 2
            ):
                continue
            found.append(i)
            break
    if len(found) != 1:
        return []
    query_stems = set(normalize_stems(question)) - QUERY_FILLER_STEMS
    view = search_text(texts[found[0]], formats[found[0]]) if formats else texts[found[0]]
    matches = query_stems & set(normalize_stems(view))
    # Two terms alone do not establish the context of a contract or a deadline.
    # Allow short person questions and periods supported by a nearby date range.
    meaningful = query_stems - {"кто"}
    if chronological:
        meaningful = {stem for stem in meaningful if not stem.startswith("хроно")}
    if not meaningful or len(matches & meaningful) / len(meaningful) < FALLBACK_COVERAGE:
        return []
    if len(matches & meaningful) < MIN_FALLBACK_MATCHES and not (
        chronological or (stems[0] == "кто" and 3 <= len(stems) <= 5 and stems[2] in ordinals)
    ):
        return []
    coverage = len(matches) / len(query_stems)
    return [LexicalMatch(found[0], coverage, len(matches), 0)]


BIB_AUTHOR = frozenset({"автор", "автора", "автором"})
BIB_PUBLICATION = frozenset(
    {"статья", "статьи", "статью", "публикация", "публикации", "публикацию"}
)
BIB_JOURNAL = frozenset({"журнал", "журнале", "журнала"})
BIB_YEAR = frozenset({"год", "году", "года", "когда"})
BIB_PUBLISHED = frozenset({"опубликована", "опубликовано", "вышла", "вышло"})
BIB_GRAMMAR = frozenset(
    {
        "кто",
        "как",
        "где",
        "какой",
        "каком",
        "какая",
        "какие",
        "какую",
        "в",
        "и",
        "этой",
        "эта",
        "данной",
        "данная",
        "этого",
        "этот",
        "назови",
        "назовите",
        "является",
        "название",
        "называется",
        "укажи",
        "укажите",
        "каков",
        "каково",
    }
)
BIB_ALLOWED = BIB_AUTHOR | BIB_PUBLICATION | BIB_JOURNAL | BIB_YEAR | BIB_PUBLISHED | BIB_GRAMMAR


def _bibliographic_matches(
    question: str,
    texts: list[str],
    formats: list[str],
    pages: list[int | None],
    positions: list[int],
) -> list[LexicalMatch]:
    """Use a recognizable first-page header for explicit article metadata questions."""
    words = [word.casefold().replace("ё", "е") for word in WORD_PATTERN.findall(question)]
    if not words or _latin_acronyms(question) or any(word.isdecimal() for word in words):
        return []
    if any(word not in BIB_ALLOWED for word in words):
        return []
    terms = set(words)
    author = bool(terms & BIB_AUTHOR)
    publication = bool(terms & BIB_PUBLICATION)
    journal = bool(terms & BIB_JOURNAL)
    year = bool(terms & BIB_YEAR)
    location = "где" in terms and bool(terms & BIB_PUBLISHED)
    if author and (journal or year or location) or not (author or journal or year or location):
        return []
    if (author or year or location) and not publication:
        return []
    header = [
        (i, text)
        for i, (text, kind, page, pos) in enumerate(
            zip(texts, formats, pages, positions, strict=True)
        )
        if kind == "pdf" and page == 1 and pos < 5
    ]
    issues = [
        i
        for i, text in header
        if re.search(r"\b(?:18|19|20)\d{2}\b.{0,30}№\s*\d", text, re.S)
        and re.search(r"\b(?:вестник|журнал)\b", text, re.I)
    ]
    authors = [
        i
        for i, text in header
        if re.fullmatch(r"\s*[А-ЯЁ]\.\s*[А-ЯЁ]\.\s*[А-ЯЁ][а-яё-]{2,}\s*", text)
    ]
    if not issues or not authors:
        return []
    chosen = authors if author else issues
    # Each returned block contains all requested fields of its metadata class.
    return [LexicalMatch(i, 1.0, 0, 0) for i in chosen[:TOP_K]]


def _rank_texts(question, texts, kinds, *, guard_question=None):
    acronyms = _latin_acronyms(question)
    question_stems = (set(normalize_stems(question)) - QUERY_FILLER_STEMS) | acronyms
    if not question_stems:
        return []
    formats = list(kinds) if kinds is not None else []
    views = (
        [search_text(text, kind) for text, kind in zip(texts, formats, strict=True)]
        if kinds is not None
        else texts
    )
    long_query = (
        {
            word[:length]
            for word in WORD_PATTERN.findall(question.lower().replace("ё", "е"))
            if word[:5] in question_stems
            for length in range(7, min(len(word), 12) + 1)
        }
        if "pdf" in formats
        else set()
    )
    named_terms = {
        word.casefold()
        for word in WORD_PATTERN.findall(question)
        if len(word) >= 3 and word.isascii() and word.isalpha() and word.istitle()
    }
    for content in views:
        if not named_terms:
            break
        lowered = content.casefold()
        named_terms = {word for word in named_terms if word not in lowered}
    named_term_missing = bool(named_terms)
    guard_words = WORD_PATTERN.findall(guard_question or "")
    required_names = {
        w.casefold()
        for w in guard_words
        if len(w) >= 3 and w.isascii() and w.isalpha() and w.istitle()
    }
    required_numbers = {w for w in guard_words if w.isdecimal()}
    required_acronyms = _latin_acronyms(guard_question or "")
    compound = _is_compound(guard_question or question)
    strict: list[LexicalMatch] = []
    fallback: list[LexicalMatch] = []
    for index, (content, view) in enumerate(zip(texts, views, strict=True)):
        if guard_question is not None:
            words = {w.casefold() for w in WORD_PATTERN.findall(view)}
            if not (
                required_names <= words
                and required_numbers <= words
                and required_acronyms <= _latin_acronyms(view)
            ):
                continue
        terms = normalize_stems(content)
        for acronym in _latin_acronyms(content):
            if acronym not in terms:
                terms.append(acronym)
        if view != content:
            # Keep genuine hyphenated components and count shared stems only once.
            terms = list((Counter(terms) | Counter(normalize_stems(view))).elements())
        matched = question_stems & set(terms)
        if not matched:
            continue
        coverage = len(matched) / len(question_stems)
        acronym_hits = len(acronyms & matched)
        result = LexicalMatch(
            index,
            coverage,
            sum(term in question_stems for term in terms),
            acronym_hits,
        )
        if coverage >= MIN_COVERAGE:
            strict.append(result)
        elif (
            coverage >= FALLBACK_COVERAGE
            and len(matched) >= MIN_FALLBACK_MATCHES
            and not named_term_missing
            and (
                acronym_hits == len(acronyms)
                if acronyms and compound
                else acronym_hits > 0 or not compound
            )
        ):
            fallback.append(result)
    best_strict_acronyms = max((item.acronym_hits for item in strict), default=0)
    use_fallback = not strict or (bool(acronyms) and best_strict_acronyms < len(acronyms))
    candidates = strict + (fallback if use_fallback else [])
    if acronyms:
        anchored = [item for item in candidates if item.acronym_hits > 0]
        if anchored:
            candidates = anchored
    candidates.sort(
        key=lambda item: (-item.acronym_hits, -item.coverage, -item.match_count, item.index)
    )
    query_numbers = set(re.findall(r"(?<!\w)\d+(?!\w)", question))
    if "pdf" not in formats or (not long_query and not query_numbers):
        return candidates[:TOP_K]

    def precision(item):
        # Reward progressively longer common prefixes without changing eligibility.
        joined = PDF_LONG_WORD_BREAK.sub(r"\1", texts[item.index]).lower().replace("ё", "е")
        hits = {
            word[:length]
            for word in WORD_PATTERN.findall(joined)
            if word[:5] in question_stems
            for length in range(7, min(len(word), 12) + 1)
        }
        numbers = set(re.findall(r"(?<!\w)\d+(?!\w)", texts[item.index]))
        return (len(query_numbers & numbers), len(long_query & hits))

    # Stable sorting preserves frequency and input order for equal precision.
    # Only swap PDF slots, so a PDF cannot displace another format.
    reordered = []
    for _, tied in groupby(candidates, key=lambda item: (item.acronym_hits, item.coverage)):
        group = list(tied)
        pdf = [item for item in group if formats[item.index] == "pdf"]
        if len(pdf) > 1:
            pdf.sort(key=precision, reverse=True)
        ordered = iter(pdf)
        reordered.extend(next(ordered) if formats[item.index] == "pdf" else item for item in group)
        if len(reordered) >= TOP_K:
            break
    return reordered[:TOP_K]


class LexicalRetriever:
    """Rank trusted TXT chunks with strict and guarded fallback passes."""

    def retrieve(
        self,
        question: str,
        documents: Iterable[SearchableDocument],
    ) -> list[RankedChunk]:
        """Prefer 0.6 coverage; expand only with multiple meaningful matches."""
        # Materialize the iterable once; scope and readiness are never expanded.
        valid_chunks: list[tuple[Document, DocumentBlock, Chunk]] = []
        for selected in documents:
            document = selected.document
            if document.status != DocumentStatus.READY:
                continue

            blocks_by_id = {block.id: block for block in selected.result.blocks}
            for chunk in selected.result.chunks:
                block = blocks_by_id.get(chunk.block_id)
                if (
                    block is None
                    or chunk.document_id != document.id
                    or block.document_id != document.id
                ):
                    continue
                # Never rank corrupted chunk text as evidence.
                if block.content[chunk.start_char : chunk.end_char] != chunk.content:
                    continue

                valid_chunks.append((document, block, chunk))

        # Pre-sort ties exactly as in the original retriever.
        valid_chunks.sort(key=lambda item: item[2].position)
        valid_chunks.sort(key=lambda item: item[1].position)
        valid_chunks.sort(key=lambda item: item[0].id)
        valid_chunks.sort(key=lambda item: item[0].created_at, reverse=True)
        matches = rank_texts(question, (chunk.content for _, _, chunk in valid_chunks))
        return [
            RankedChunk(*valid_chunks[match.index], match.coverage, match.match_count)
            for match in matches
        ]
