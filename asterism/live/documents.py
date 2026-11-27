"""Structure-preserving HTML text parsing and question-ranked extraction windows."""

from dataclasses import dataclass
from datetime import date
from html.parser import HTMLParser
from itertools import groupby
import json
import re
import unicodedata
from urllib.parse import urljoin, urlsplit, urlunsplit


REPRESENTATION_VERSION = "html_table_v1"
PLAIN_TEXT_VERSION = "plain_text_v1"
MAX_DOCUMENT_TEXT_BYTES = 256 * 1024

WINDOW_BUDGET = 28_000
WINDOW_TARGET = 7_000
WINDOW_MAX = 9_500
MAX_WINDOWS = 4
_OMITTED_TEXT = "\n[…]\n"
SURROUNDING_CONTEXT_CHARS = 400

_VOID = {
    "area",
    "base",
    "br",
    "col",
    "embed",
    "hr",
    "img",
    "input",
    "link",
    "meta",
    "param",
    "source",
    "track",
    "wbr",
}
_INERT = {
    "script",
    "style",
    "template",
    "noscript",
    "iframe",
    "object",
    "svg",
    "canvas",
    "textarea",
    "select",
    "nav",
    "footer",
}
_HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLOCK = {
    "address",
    "article",
    "aside",
    "blockquote",
    "br",
    "dd",
    "details",
    "div",
    "dl",
    "dt",
    "figcaption",
    "figure",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "li",
    "main",
    "ol",
    "p",
    "pre",
    "section",
    "summary",
    "ul",
}
_PUBLICATION_META = {
    "article:published_time",
    "og:published_time",
    "datepublished",
    "publish-date",
    "publication-date",
    "published_time",
    "pubdate",
    "citation_publication_date",
    "citation_online_date",
    "citation_date",
    "dc.date",
    "dc.date.issued",
    "dcterms.issued",
    "prism.publicationdate",
}
_HIDDEN_STYLE = re.compile(
    r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*hidden)\b", re.IGNORECASE
)
_DATE = re.compile(r"(\d{4})[-/](\d{2})[-/](\d{2})(?:[Tt ].+)?")
MAX_JSONLD_BYTES = 64 * 1024
MAX_HTML_ELEMENTS = 64_000
MAX_HIDDEN_DEPTH = 128


def _parse_pub_date(value: str | None) -> date | None:
    text = (value or "").strip()
    match = _DATE.fullmatch(text)
    if not match:
        return None
    year, month, day = map(int, match.groups())
    if not 1900 <= year <= 2100:
        return None
    try:
        return date(year, month, day)
    except ValueError:
        return None


def unique_json_keys(pairs):
    value = dict(pairs)
    if len(value) != len(pairs):
        raise ValueError("JSON document contains an ambiguous duplicate key")
    return value


def _extract_jsonld_dates(raw: str) -> set[date]:
    if not raw or len(raw.encode("utf-8", errors="ignore")) > MAX_JSONLD_BYTES:
        return set()
    try:
        data = json.loads(raw, object_pairs_hook=unique_json_keys)
    except (ValueError, RecursionError):
        return set()
    found: set[date] = set()
    stack = [data]
    visited = 0
    while stack and visited < 200:
        visited += 1
        node = stack.pop()
        if isinstance(node, dict):
            if isinstance(node.get("datePublished"), str):
                parsed = _parse_pub_date(node["datePublished"])
                if parsed is not None:
                    found.add(parsed)
            for child in node.values():
                if isinstance(child, (dict, list)):
                    stack.append(child)
        elif isinstance(node, list):
            for child in node[:50]:
                if isinstance(child, (dict, list)):
                    stack.append(child)
    return found
_WORD = re.compile(r"[a-z0-9]{2,}")
_STOPWORDS = {
    "about",
    "after",
    "also",
    "and",
    "are",
    "between",
    "did",
    "does",
    "for",
    "from",
    "has",
    "have",
    "how",
    "into",
    "its",
    "more",
    "not",
    "that",
    "the",
    "their",
    "they",
    "this",
    "was",
    "were",
    "what",
    "when",
    "where",
    "which",
    "who",
    "with",
}
_FINANCE_SIGNAL = re.compile(
    r"(?:[$€£₹¥]|\b(?:usd|eur|gbp|inr|million|billion|thousand|crore|lakh|"
    r"fiscal|fy\s*\d{2,4}|pledg\w*|disburs\w*|appropr\w*|obligat\w*|authoriz\w*|"
    r"deliver\w*|holding\w*|income|worth|asset\w*|aid|grant\w*|loan\w*|note\s*\d+|"
    r"footnote|unit|table:)\b)",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class ParsedHtml:
    text: str
    title: str
    dates: frozenset[date]
    links: tuple[str, ...] = ()


@dataclass
class _TableCell:
    is_header: bool
    colspan: int
    rowspan: int
    parts: list[str]


@dataclass
class _TableRow:
    section: str
    group: int
    cells: list[_TableCell]


@dataclass
class _TableState:
    caption_parts: list[str]
    rows: list[_TableRow]
    section: str = "tbody"
    group: int = 0
    in_caption: bool = False
    current_row: _TableRow | None = None
    current_cell: _TableCell | None = None


class DocumentTooLarge(ValueError):
    """The expanded representation exceeds the capture text limit."""


def _clean_inline(text: str) -> str:
    return " ".join(text.split())


def _parse_span(value: str | None, *, minimum: int, maximum: int) -> int:
    value = (value or "").strip()
    if not re.fullmatch(r"[0-9]+", value):
        return 1
    return min(maximum, max(minimum, int((value.lstrip("0") or "0")[:6])))


def _aligned_rows(rows: list[_TableRow]):
    # Track occupied columns separately for each row group; rowspan=0 lasts to its end.
    size = 0
    for _, group in groupby(rows, key=lambda row: row.group):
        group_rows = list(group)
        carried = {}
        for index, row in enumerate(group_rows):
            carried = {col: pair for col, pair in carried.items() if pair[1] > index}
            columns = {col: pair[0] for col, pair in carried.items()}
            col = 0
            for cell in row.cells:
                while col in columns:
                    col += 1
                if (col + cell.colspan) * 3 > MAX_DOCUMENT_TEXT_BYTES:
                    raise DocumentTooLarge("Expanded table exceeds the capture text limit")
                value = _clean_inline("".join(cell.parts)).replace("|", "/")
                end = index + cell.rowspan if cell.rowspan else len(group_rows)
                for offset in range(cell.colspan):
                    target = col + offset
                    if target in columns:
                        # Real-world HTML tables often carry overlapping spans; keep the
                        # occupied cell intact instead of discarding the entire document.
                        continue
                    columns[target] = value if offset == 0 else ""
                    if end > index + 1:
                        carried[target] = (columns[target], end)
                col += cell.colspan
            width = max(columns, default=-1) + 1
            size += width * 3 + sum(map(len, columns.values()))
            if size > MAX_DOCUMENT_TEXT_BYTES:
                raise DocumentTooLarge("Expanded table exceeds the capture text limit")
            yield row, [columns.get(c, "") for c in range(width)]


def _render_table(table: _TableState) -> str:
    lines: list[str] = []
    caption = _clean_inline("".join(table.caption_parts))
    if caption:
        lines.append(f"Table: {caption}")

    body_rows: list[tuple[str, bool, list[str]]] = []
    foot_lines: list[str] = []
    for row, values in _aligned_rows(table.rows):
        all_header = bool(row.cells) and all(cell.is_header for cell in row.cells)
        if not any(values):
            continue
        if row.section == "tfoot":
            foot_lines.append(" ".join(filter(None, values)))
        else:
            body_rows.append((row.section, all_header, values))

    if body_rows:
        width = max(len(values) for _, _, values in body_rows)
        if width * len(body_rows) * 3 > MAX_DOCUMENT_TEXT_BYTES:
            raise DocumentTooLarge("Expanded table exceeds the capture text limit")
        header_emitted = False
        for index, (section, all_header, values) in enumerate(body_rows):
            padded = values + [""] * (width - len(values))
            lines.append("| " + " | ".join(padded) + " |")
            is_header_row = section == "thead" or (index == 0 and all_header)
            next_is_header = (
                index + 1 < len(body_rows)
                and (body_rows[index + 1][0] == "thead" or body_rows[index + 1][1])
            )
            if is_header_row and not next_is_header and not header_emitted:
                lines.append("| " + " | ".join("---" for _ in range(width)) + " |")
                header_emitted = True

    for note in foot_lines:
        lines.append(note)

    return "\n".join(lines)


class _StructuredPageParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self.meta_dates: set[date] = set()
        self.jsonld_dates: set[date] = set()
        self.time_dates: set[date] = set()
        self.raw_links: list[str] = []
        self._seen_links: set[str] = set()
        self._hidden: list[str] = []
        self._jsonld_parts: list[str] | None = None
        self._elements = 0
        self._head = False
        self._title = False
        self._tables: list[_TableState] = []
        self._sup_depth = 0
        self._sup_parts: list[str] = []

    def _append_text(self, value: str) -> None:
        if self._sup_depth:
            self._sup_parts.append(value)
            return
        if self._tables:
            table = self._tables[-1]
            if table.in_caption:
                table.caption_parts.append(value)
            elif table.current_cell is not None:
                table.current_cell.parts.append(value)
            return
        self.parts.append(value)

    def handle_starttag(self, tag, values):
        self._elements += 1
        if self._elements > MAX_HTML_ELEMENTS:
            raise DocumentTooLarge("HTML exceeds the parser element limit.")
        attrs = dict(values)
        if (
            not self._hidden
            and tag == "script"
            and (attrs.get("type") or "").split(";", 1)[0].strip().lower()
            == "application/ld+json"
        ):
            self._hidden.append(tag)
            self._jsonld_parts = []
            return
        if (
            self._hidden
            or tag in _INERT
            or "hidden" in attrs
            or (
                (attrs.get("aria-hidden") or "").lower() == "true"
                or _HIDDEN_STYLE.search(attrs.get("style") or "")
            )
        ):
            if tag not in _VOID:
                if len(self._hidden) >= MAX_HIDDEN_DEPTH:
                    raise DocumentTooLarge("Hidden HTML exceeds the parser nesting limit.")
                self._hidden.append(tag)
            return
        if tag == "head":
            self._head = True
            return
        if tag == "body":
            self._head = self._title = False
            return
        if tag == "title":
            self._title = True
            return
        if tag == "meta":
            keys = {
                (attrs.get(key) or "").lower()
                for key in ("property", "name", "itemprop")
            }
            content = (attrs.get("content") or "").strip()
            if keys & _PUBLICATION_META:
                parsed = _parse_pub_date(content)
                if parsed is not None:
                    self.meta_dates.add(parsed)
            return
        if self._head:
            return
        if tag == "time" and (
            (attrs.get("itemprop") or "").lower() == "datepublished"
            or "pubdate" in attrs
        ):
            parsed = _parse_pub_date(attrs.get("datetime"))
            if parsed is not None:
                self.time_dates.add(parsed)
        if tag == "a":
            href = (attrs.get("href") or "").strip()
            if href and href not in self._seen_links and len(self.raw_links) < 2000:
                self._seen_links.add(href)
                self.raw_links.append(href)
        if tag == "sup":
            self._sup_depth += 1
            if self._sup_depth == 1:
                self._sup_parts = []
            return
        if tag == "table":
            self._tables.append(_TableState(caption_parts=[], rows=[]))
            return
        if self._tables:
            table = self._tables[-1]
            if tag == "caption":
                table.in_caption = True
            elif tag in {"thead", "tbody", "tfoot"}:
                table.section = tag
                table.group += 1
            elif tag == "tr":
                row = _TableRow(section=table.section, group=table.group, cells=[])
                table.rows.append(row)
                table.current_row = row
                table.current_cell = None
            elif tag in {"th", "td"}:
                if table.current_row is None:
                    row = _TableRow(section=table.section, group=table.group, cells=[])
                    table.rows.append(row)
                    table.current_row = row
                cell = _TableCell(
                    is_header=(tag == "th"),
                    colspan=_parse_span(attrs.get("colspan"), minimum=1, maximum=1000),
                    rowspan=_parse_span(attrs.get("rowspan"), minimum=0, maximum=65534),
                    parts=[],
                )
                table.current_row.cells.append(cell)
                table.current_cell = cell
            elif tag == "br":
                self._append_text(" ")
            return
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self._hidden:
            if tag in self._hidden:
                while self._hidden.pop() != tag:
                    pass
                if tag == "script" and self._jsonld_parts is not None:
                    self.jsonld_dates.update(
                        _extract_jsonld_dates("".join(self._jsonld_parts))
                    )
                    self._jsonld_parts = None
            return
        if tag == "head":
            self._head = self._title = False
            return
        if tag == "title":
            self._title = False
            return
        if self._head:
            return
        if tag == "sup" and self._sup_depth:
            self._sup_depth -= 1
            if self._sup_depth == 0:
                marker = _clean_inline("".join(self._sup_parts))
                self._sup_parts = []
                if marker:
                    self._append_text(f" [{marker}]")
            return
        if self._tables:
            table = self._tables[-1]
            if tag == "caption":
                table.in_caption = False
            elif tag in {"thead", "tbody", "tfoot"}:
                table.section = "tbody"
                table.group += 1
            elif tag in {"th", "td"}:
                table.current_cell = None
            elif tag == "tr":
                table.current_row = None
                table.current_cell = None
            elif tag == "table":
                finished = self._tables.pop()
                rendered = _render_table(finished)
                if rendered:
                    if self._tables:
                        self._append_text(f" {rendered} ")
                    else:
                        self.parts.append(f"\n{rendered}\n")
            return
        if tag in _BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._jsonld_parts is not None:
            if sum(map(len, self._jsonld_parts)) + len(data) <= MAX_JSONLD_BYTES:
                self._jsonld_parts.append(data)
            return
        if self._hidden:
            return
        if self._title:
            self.title_parts.append(data)
        elif not self._head:
            self._append_text(data)


def normalized_text(value: str) -> str:
    lines = (" ".join(line.split()) for line in value.splitlines())
    return "\n".join(line for line in lines if line)


_LINK_DOCUMENT_PRIORITY = re.compile(
    r"(?:\.pdf(?:\?|$)|sec\.gov|gleif\.org)", re.IGNORECASE
)
_LINK_PATH_PRIORITY = re.compile(
    r"(?:disclosure|filing|annual|report|budget|appropriation|"
    r"aid|grant|investor|financial|ethics|fec)",
    re.IGNORECASE,
)
_LINK_HOST_PRIORITY = re.compile(
    r"(?:treasury|sec\.gov|gleif\.org|ethics|fec)", re.IGNORECASE
)


def _harvest_links(raw_links: list[str], base_url: str | None) -> tuple[str, ...]:
    if not base_url or not raw_links:
        return ()
    scored: list[tuple[int, int, str]] = []
    seen: set[str] = set()
    for idx, href in enumerate(raw_links):
        if href.startswith(("#", "javascript:", "mailto:", "tel:")):
            continue
        try:
            resolved = urljoin(base_url, href)
            parts = urlsplit(resolved)
        except ValueError:
            continue
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            continue
        cleaned = urlunsplit(parts._replace(fragment=""))
        if len(cleaned) > 2048 or cleaned in seen:
            continue
        seen.add(cleaned)
        path_and_query = f"{parts.path}?{parts.query}" if parts.query else parts.path
        priority = (
            (3 if _LINK_DOCUMENT_PRIORITY.search(cleaned) else 0)
            + (2 if _LINK_PATH_PRIORITY.search(path_and_query) else 0)
            + (1 if _LINK_HOST_PRIORITY.search(parts.hostname) else 0)
        )
        scored.append((-priority, idx, cleaned))
    scored.sort()
    return tuple(url for _, _, url in scored[:15])


def parse_html(raw: str, *, base_url: str | None = None) -> ParsedHtml:
    parser = _StructuredPageParser()
    parser.feed(raw)
    parser.close()
    text = normalized_text("".join(parser.parts))
    title = _clean_inline("".join(parser.title_parts))[:240]
    links = _harvest_links(parser.raw_links, base_url)
    # Prefer explicit publication meta tags, then JSON-LD datePublished, then <time>.
    dates = parser.meta_dates or parser.jsonld_dates or parser.time_dates
    return ParsedHtml(
        text=text, title=title, dates=frozenset(dates), links=links
    )


@dataclass(frozen=True)
class _Line:
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class _Block:
    start: int
    end: int
    text: str
    is_table: bool
    heading: _Line | None
    table_header: tuple[int, int, str] | None


@dataclass(frozen=True)
class HeaderContext:
    start_offset: int
    end_offset: int
    text: str

    def to_payload(self) -> dict:
        return {
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
        }


@dataclass(frozen=True)
class ExtractionWindow:
    index: int
    start_offset: int
    end_offset: int
    text: str
    headers: tuple[HeaderContext, ...]
    matched_questions: tuple[int, ...]

    def to_payload(self) -> dict:
        return {
            "index": self.index,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "headers": [header.to_payload() for header in self.headers],
            "matched_questions": list(self.matched_questions),
        }


@dataclass(frozen=True)
class WindowSelection:
    windows: tuple[ExtractionWindow, ...]
    examined_ranges: tuple[tuple[int, int], ...]
    unexamined_ranges: tuple[tuple[int, int], ...]
    total_characters: int
    examined_characters: int
    truncated: bool
    source_text: str

    def provider_payload(self) -> dict:
        segments = []
        cursor = 0
        for start, end in self.examined_ranges:
            length = end - start
            segments.append({
                "snapshot_start": start, "snapshot_end": end,
                "source_text_start": cursor, "source_text_end": cursor + length,
            })
            cursor += length + len(_OMITTED_TEXT)
        return {
            "source_text": self.source_text,
            "source_segments": segments,
            "windows": [window.to_payload() for window in self.windows],
        }

    def coverage_summary(self) -> dict:
        return {
            "total_characters": self.total_characters,
            "examined_characters": self.examined_characters,
            "windows_examined": len(self.windows),
            "examined_ranges": [[start, end] for start, end in self.examined_ranges],
            "unexamined_ranges": [
                [start, end] for start, end in self.unexamined_ranges
            ],
            "truncated": self.truncated,
        }


def _tokens(value: str) -> set[str]:
    folded = unicodedata.normalize("NFKD", value).casefold()
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return {
        token
        for token in _WORD.findall(folded)
        if token not in _STOPWORDS and (len(token) >= 3 or token.isdigit())
    }


def _split_lines(text: str) -> list[_Line]:
    lines: list[_Line] = []
    offset = 0
    for part in text.splitlines(keepends=True):
        stripped = part.rstrip("\r\n")
        lines.append(_Line(offset, offset + len(stripped), stripped))
        offset += len(part)
    if not lines and text:
        lines.append(_Line(0, len(text), text))
    return lines


def _looks_like_heading(line: str) -> bool:
    if not line or line.startswith("|") or len(line) > 120:
        return False
    if line.endswith(".") or line.startswith("["):
        return False
    words = line.split()
    return 1 <= len(words) <= 14


def _looks_like_unit_or_note(line: str) -> bool:
    return bool(
        re.match(
            r"^(?:note\b|footnote\b|source\b|units?\b|\[\d+\]|\[\w\]|\*|\((?:amounts|in|usd|eur|gbp|inr|all\s+figures))",
            line,
            re.IGNORECASE,
        )
    )


def _group_blocks(text: str) -> list[_Block]:
    lines = _split_lines(text)
    blocks: list[_Block] = []
    active_heading: _Line | None = None
    index = 0
    count = len(lines)
    while index < count:
        line = lines[index]
        is_table_start = line.text.startswith("Table:") or line.text.startswith("| ")
        if is_table_start:
            start = line.start
            end = line.end
            header_end = line.end
            cursor = index + 1
            seen_separator = False
            while cursor < count and (
                lines[cursor].text.startswith("| ")
                or lines[cursor].text.startswith("Table:")
                or _looks_like_unit_or_note(lines[cursor].text)
            ):
                if (
                    lines[cursor].text.startswith("| ---")
                    and not seen_separator
                ):
                    header_end = lines[cursor].end
                    seen_separator = True
                end = lines[cursor].end
                cursor += 1
            table_header = (
                (start, header_end, text[start:header_end])
                if header_end > start
                else None
            )
            blocks.append(
                _Block(
                    start=start,
                    end=end,
                    text=text[start:end],
                    is_table=True,
                    heading=active_heading,
                    table_header=table_header,
                )
            )
            index = cursor
            continue
        if _looks_like_heading(line.text):
            active_heading = line
        blocks.append(
            _Block(
                start=line.start,
                end=line.end,
                text=line.text,
                is_table=False,
                heading=active_heading if active_heading != line else None,
                table_header=None,
            )
        )
        index += 1
    return blocks


def merge_ranges(ranges: list[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    cleaned = sorted((start, end) for start, end in ranges if end > start)
    if not cleaned:
        return ()
    merged = [cleaned[0]]
    for start, end in cleaned[1:]:
        prev_start, prev_end = merged[-1]
        if start <= prev_end:
            merged[-1] = (prev_start, max(prev_end, end))
        else:
            merged.append((start, end))
    return tuple(merged)


def _complement_ranges(
    text: str, covered: tuple[tuple[int, int], ...]
) -> tuple[tuple[int, int], ...]:
    missing: list[tuple[int, int]] = []
    cursor = 0
    total = len(text)
    for start, end in covered:
        if start > cursor and text[cursor:start].strip():
            missing.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < total and text[cursor:total].strip():
        missing.append((cursor, total))
    return tuple(missing)


def range_covered(
    start: int, end: int, ranges: tuple[tuple[int, int], ...] | list[list[int]]
) -> bool:
    return any(r_start <= start and end <= r_end for r_start, r_end in ranges)


def _build_candidates(text: str, blocks: list[_Block], budget: int) -> list[tuple[int, int, tuple[HeaderContext, ...]]]:
    candidates: list[tuple[int, int, tuple[HeaderContext, ...]]] = []
    index = 0
    count = len(blocks)
    while index < count:
        first = blocks[index]
        start = first.start
        end = first.end
        headers: dict[tuple[int, int], HeaderContext] = {}
        if first.heading and first.heading.end <= start:
            headers[(first.heading.start, first.heading.end)] = HeaderContext(
                first.heading.start, first.heading.end, first.heading.text
            )
        cursor = index + 1
        while cursor < count:
            nxt = blocks[cursor]
            if nxt.end - start > min(WINDOW_MAX, budget):
                break
            if end - start >= WINDOW_TARGET and (nxt.is_table or _looks_like_heading(nxt.text)):
                break
            end = nxt.end
            cursor += 1
        # Split an oversized single block along line boundaries while keeping its table header.
        if end - start > min(WINDOW_MAX, budget):
            table_hdr = first.table_header
            sub_start = start
            while sub_start < end:
                ctx = dict(headers)
                if table_hdr and table_hdr[1] <= sub_start:
                    ctx[(table_hdr[0], table_hdr[1])] = HeaderContext(*table_hdr)
                sub_end = min(end, sub_start + min(WINDOW_TARGET, budget))
                if sub_end < end:
                    # Prefer a complete row, then a complete word in long paragraphs.
                    boundary = text.rfind("\n", sub_start, sub_end)
                    if boundary == -1:
                        boundary = text.rfind(" ", sub_start, sub_end)
                    if boundary != -1:
                        sub_end = boundary + 1
                candidates.append(
                    (sub_start, sub_end, tuple(ctx[k] for k in sorted(ctx)))
                )
                sub_start = sub_end
        else:
            candidates.append((start, end, tuple(headers[k] for k in sorted(headers))))
        index = cursor
    return candidates


def _score_candidate(
    window_text: str,
    header_text: str,
    question_tokens: list[set[str]],
    goal_tokens: set[str],
) -> tuple[float, list[float]]:
    combined = f"{header_text}\n{window_text}"
    found = _tokens(combined)
    table_bonus = 3.0 if "| " in window_text else 0.0
    finance_hits = min(len(_FINANCE_SIGNAL.findall(combined)), 12) * 0.45
    per_question: list[float] = []
    for q_tokens in question_tokens:
        overlap = len(found & q_tokens)
        ratio = overlap / max(len(q_tokens), 1)
        per_question.append(overlap * 2.5 + ratio * 6.0 + table_bonus + finance_hits)
    goal_overlap = len(found & goal_tokens)
    overall = (
        (max(per_question) if per_question else 0.0)
        + sum(per_question) * 0.25
        + goal_overlap * 1.5
        + table_bonus
        + finance_hits
    )
    return overall, per_question


def select_windows(
    text: str,
    scope,
    *,
    budget: int = WINDOW_BUDGET,
    max_windows: int = MAX_WINDOWS,
) -> WindowSelection:
    if budget < 1 or max_windows < 1:
        raise ValueError("Extraction budget and window count must be positive")
    total = len(text)
    if total <= budget:
        window = ExtractionWindow(
            index=0,
            start_offset=0,
            end_offset=total,
            text=text,
            headers=(),
            matched_questions=tuple(range(len(scope.questions))),
        )
        ranges = ((0, total),) if total else ()
        return WindowSelection(
            windows=(window,),
            examined_ranges=ranges,
            unexamined_ranges=(),
            total_characters=total,
            examined_characters=total,
            truncated=False,
            source_text=text,
        )

    blocks = _group_blocks(text)
    candidates = _build_candidates(text, blocks, budget)
    question_tokens = [_tokens(question) for question in scope.questions]
    goal_tokens = _tokens(scope.goal) | {
        token for query in scope.queries for token in _tokens(query)
    }

    scored = []
    for idx, (start, end, headers) in enumerate(candidates):
        window_text = text[start:end]
        header_text = "\n".join(header.text for header in headers)
        overall, per_question = _score_candidate(
            window_text, header_text, question_tokens, goal_tokens
        )
        scored.append((idx, start, end, headers, overall, per_question))

    chosen_indices: list[int] = []
    examined = ()

    def try_add(item) -> bool:
        nonlocal examined
        idx, start, end, headers, _, _ = item
        if idx in chosen_indices or len(chosen_indices) >= max_windows:
            return False
        ranges = merge_ranges([*examined, (start, end), *(
            (h.start_offset, h.end_offset) for h in headers
        )])
        payload_size = sum(b - a for a, b in ranges) + (len(ranges) - 1) * len(_OMITTED_TEXT)
        if payload_size > budget:
            return False
        chosen_indices.append(idx)
        examined = ranges
        return True

    # Ensure each approved question gets its highest-ranked window first.
    for q_idx in range(len(question_tokens)):
        best = max(scored, key=lambda item: (item[5][q_idx], item[4], -item[1]))
        try_add(best)

    # Fill remaining window budget by overall score.
    for item in sorted(scored, key=lambda item: (item[4], -item[1]), reverse=True):
        if len(chosen_indices) >= max_windows:
            break
        try_add(item)

    chosen_items = [scored[idx] for idx in sorted(chosen_indices)]
    windows: list[ExtractionWindow] = []
    for out_idx, (_, start, end, headers, _, per_question) in enumerate(chosen_items):
        matched = tuple(
            q_idx
            for q_idx, score in enumerate(per_question)
            if score > 0
        ) or tuple(range(len(question_tokens)))
        window_text = text[start:end]
        windows.append(
            ExtractionWindow(
                index=out_idx,
                start_offset=start,
                end_offset=end,
                text=window_text,
                headers=headers,
                matched_questions=matched,
            )
        )
    unexamined = _complement_ranges(text, examined)
    examined_chars = sum(end - start for start, end in examined)
    return WindowSelection(
        windows=tuple(windows),
        examined_ranges=examined,
        unexamined_ranges=unexamined,
        total_characters=total,
        examined_characters=examined_chars,
        truncated=bool(unexamined),
        source_text=_OMITTED_TEXT.join(text[start:end] for start, end in examined),
    )


def surrounding_context(
    text: str,
    start: int,
    end: int,
    *,
    radius: int = SURROUNDING_CONTEXT_CHARS,
) -> tuple[str, str]:
    before_start = max(0, start - radius)
    after_end = min(len(text), end + radius)
    return text[before_start:start], text[end:after_end]
