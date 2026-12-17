"""LibGen book lookup — a different library from Sci-Hub, consulted for books only.

The parser works off the results table ``#tablelibgen`` exactly as the app
renders it (fixture: tests/fixtures/libgen_results.html), and never off a page
that is merely the stock nginx placeholder: a mirror answering that way is
offline, not empty.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from urllib.parse import quote

import requests

from ..core.library_gate import LIBGEN_BASE_URLS, NGINX_PLACEHOLDER
from ..utils.logging import get_logger

logger = get_logger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
    )
}
_PROBE_TIMEOUT = 20.0

_SEARCH_PATH = (
    "/index.php?req={query}&columns%5B%5D=t&columns%5B%5D=a&objects%5B%5D=f&topics%5B%5D=l&res=25"
)
_RESULTS_TABLE_RE = re.compile(r'<table[^>]*id="tablelibgen"[^>]*>(.*?)</table>', re.S)
_ROW_RE = re.compile(r"<tr[^>]*>(.*?)</tr>", re.S)
_CELL_RE = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_MD5_RE = re.compile(r"md5=([0-9a-fA-F]{32})")
_FILE_ID_RE = re.compile(r"file\.php\?id=(\d+)")

_KNOWN_EXTENSIONS = frozenset(
    {
        "pdf",
        "epub",
        "djvu",
        "mobi",
        "azw",
        "azw3",
        "fb2",
        "txt",
        "doc",
        "docx",
        "rtf",
        "chm",
        "cbz",
        "cbr",
        "zip",
        "rar",
    }
)


@dataclass(frozen=True)
class LibGenRecord:
    """One row of the LibGen results table."""

    md5: str
    title: str
    author: str
    year: str
    extension: str
    file_id: str

    @property
    def is_pdf(self) -> bool:
        return self.extension == "pdf"


def _text(fragment: str) -> str:
    """Plain text of a cell, entities resolved.

    Tooltips are rendered with ``data-html="true"`` and embed a literal ``<br>``
    inside the ``title`` attribute, so attributes have to go before tags —
    otherwise their content leaks into the text.
    """
    without_attrs = re.sub(r'\s[a-zA-Z_:][-a-zA-Z0-9_:.]*="[^"]*"', " ", fragment)
    text = re.sub(r"<[^>]+>", " ", without_attrs)
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def parse_results(html_text: str) -> list[LibGenRecord]:
    """Read every row of ``#tablelibgen``; rows without an MD5 are not records."""
    table = _RESULTS_TABLE_RE.search(html_text)
    if not table:
        return []

    records: list[LibGenRecord] = []
    for row in _ROW_RE.findall(table.group(1)):
        md5_match = _MD5_RE.search(row)
        if not md5_match:
            continue
        cells = [_text(cell) for cell in _CELL_RE.findall(row)]
        file_match = _FILE_ID_RE.search(row)
        extension = next((c.lower() for c in cells if c.lower() in _KNOWN_EXTENSIONS), "")
        # The title is the text of the record link: start after the tag that
        # carries href="edition.php?id=..., stop at its </a> — regexes over the
        # start-tag misread tooltips that embed <br> inside the title attribute.
        title = ""
        href_at = row.find('href="edition.php?id=')
        if href_at != -1:
            tag_end = row.find(">", href_at)
            link_end = row.find("</a>", tag_end)
            if tag_end != -1 and link_end != -1:
                title = _text(row[tag_end + 1 : link_end].split("<br", 1)[0])
        if not title:
            title = next(
                (c for c in cells if c and c.lower() not in _KNOWN_EXTENSIONS and not c.isdigit()),
                cells[0] if cells else "",
            )
        records.append(
            LibGenRecord(
                md5=md5_match.group(1).lower(),
                title=title,
                author=cells[1] if len(cells) > 1 else "",
                year=cells[3] if len(cells) > 3 else "",
                extension=extension,
                file_id=file_match.group(1) if file_match else "",
            )
        )
    return records


def search_books(
    query: str, base_url: str, timeout: float = _PROBE_TIMEOUT
) -> tuple[list[LibGenRecord], str | None]:
    """Search one mirror.

    Returns ``(records, offline_reason)``: an ``offline_reason`` means this
    mirror did not answer with the LibGen app at all — that is a dead source,
    not a missing book.
    """
    url = f"{base_url}{_SEARCH_PATH.format(query=quote(query))}"
    try:
        response = requests.get(
            url,
            timeout=timeout,
            headers=_HEADERS,
            proxies={"http": None, "https": None},
        )
    except requests.RequestException as exc:
        logger.debug("LibGen mirror unreachable (%s): %s", base_url, exc)
        return [], "sem resposta"
    body = response.text or ""
    if NGINX_PLACEHOLDER in body.lower():
        return [], "apenas o placeholder do nginx"
    if response.status_code != 200:
        return [], f"HTTP {response.status_code}"
    if "tablelibgen" not in body and len(body) < 500:
        # Empty shell instead of the app: a dead mirror, not a miss.
        return [], "resposta sem a tabela de resultados"
    return parse_results(body), None


def search_book_any(
    query: str,
    bases: tuple[str, ...] = LIBGEN_BASE_URLS,
    timeout: float = _PROBE_TIMEOUT,
) -> tuple[list[LibGenRecord], str, str]:
    """Try each mirror until one answers.

    Returns ``(records, offline_reason, base_url)``; the reason is set only
    when every candidate stayed offline, which is the state where the book's
    own sources are all unreachable.
    """
    reasons: list[str] = []
    for base in bases:
        records, reason = search_books(query, base, timeout=timeout)
        if reason is None:
            return records, "", base
        reasons.append(f"{base.removeprefix('https://')}: {reason}")
    return [], "; ".join(reasons), ""


def download_url(base_url: str, record: LibGenRecord) -> str | None:
    """Record page for a row: ``file.php?id=`` is where the file links live."""
    if not record.file_id:
        return None
    return f"{base_url}/file.php?id={record.file_id}"


def record_url(base_url: str, md5: str) -> str:
    """Record page addressed by MD5 — index.php?req= does not resolve MD5s."""
    return f"{base_url}/ads.php?md5={md5}"


def fetch_record_page(url: str, timeout: float = _PROBE_TIMEOUT) -> str | None:
    """Fetch one record page; ``None`` means this mirror did not answer."""
    try:
        response = requests.get(
            url,
            timeout=timeout,
            headers=_HEADERS,
            proxies={"http": None, "https": None},
        )
    except requests.RequestException as exc:
        logger.debug("LibGen record page unreachable (%s): %s", url, exc)
        return None
    body = response.text or ""
    if NGINX_PLACEHOLDER in body.lower() or response.status_code != 200:
        return None
    return body


_IPFS_URL_RE = re.compile(r"https://[^/\"'\s]+/ipfs/[a-z0-9]{46,}")
_GET_LINK_RE = re.compile(r'href="(get\.php\?md5=[0-9a-f]{32}&key=[A-Z0-9]+)"')


def extract_file_urls(page_html: str, base_url: str = "") -> list[str]:
    """Delivery routes offered by a record page, in the order worth trying.

    LibGen's own ``get.php`` link (it carries a per-record key) comes first,
    then the IPFS gateways.  ``localhost`` and ``.onion`` are dropped: neither
    can be fetched over plain HTTP, so offering them would turn a working
    lookup into a dead download attempt.
    """
    urls: list[str] = []

    def _add(url: str) -> None:
        if url not in urls:
            urls.append(url)

    for relative in _GET_LINK_RE.findall(page_html):
        _add(f"{base_url.rstrip('/')}/{relative}" if base_url else relative)
    for url in _IPFS_URL_RE.findall(page_html):
        host = url.split("/")[2]
        if host == "localhost" or host.endswith(".onion"):
            continue
        _add(url)
    return urls
