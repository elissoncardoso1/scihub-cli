"""Availability gate for the libraries this pipeline touches.

Sci-Hub indexes articles; LibGen and Anna's Archive are different libraries
(books), so one library being offline never proves that an item is absent from
another.  The gate probes each library and reports ``fontes_offline`` when the
sources that actually hold an item are unreachable, which is the only state in
which a download may be given up on — an item that is merely missing from an
online library stays a ``registro_ausente``.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import requests

from ..utils.logging import get_logger

logger = get_logger(__name__)

# Stable token: MCP maps failures to a class by matching this exact wording.
FONTES_OFFLINE_PREFIX = "Fontes offline"

LIBGEN_BASE_URLS = (
    "https://libgen.li",
    "https://libgen.gs",
    "https://libgen.rs",
    "https://libgen.is",
    "https://libgen.vg",
)
ANNAS_BASE_URLS = (
    "https://annas-archive.gl",
    "https://annas-archive.gd",
    "https://annas-archive.pk",
)

# A real LibGen app answers this query with its result table; a host whose
# front-end is down answers with the stock nginx page instead.
LIBGEN_PROBE_PATH = "/index.php?req=a&columns%5B%5D=t&objects%5B%5D=f&res=5"
_PROBE_TIMEOUT = 8.0
_PROBE_WORKERS = 5

NGINX_PLACEHOLDER = "welcome to nginx"
_ANNAS_SHUTDOWN_NOTICE = "the end of anna's archive"


@dataclass(frozen=True)
class LibraryStatus:
    """Availability of one library, with the evidence behind it.

    ``online`` is tri-state: ``None`` means nothing has been asked yet, which is
    what a run that never consulted the library reports — a library must not be
    called online (or offline) before somebody probes it.
    """

    name: str
    online: bool | None
    detail: str

    def as_dict(self) -> dict[str, object]:
        return {"online": self.online, "detail": self.detail}


def _fetch(url: str, *, timeout: float = _PROBE_TIMEOUT) -> str:
    """GET one probe URL, bypassing ambient proxies the way the mirror check does."""
    try:
        response = requests.get(
            url,
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 (compatible; scihub-cli/status)"},
            proxies={"http": None, "https": None},
        )
    except requests.RequestException as exc:
        logger.debug("Library probe failed for %s: %s", url, exc)
        return ""
    return (response.text or "")[:8000]


# Libraries the article path never consults: reported as unprobed so a snapshot
# always carries the same three keys without spending requests on them.
UNPROBED_LIBRARIES = {
    "libgen": LibraryStatus("libgen", None, "consultado apenas quando os espelhos caem"),
    "annas": LibraryStatus("annas", None, "consultado apenas quando os espelhos caem"),
}


def probe_libgen(timeout: float = _PROBE_TIMEOUT) -> LibraryStatus:
    """Probe every LibGen candidate and keep the first host that runs the app."""

    def _one(base: str) -> tuple[str, str] | None:
        body = _fetch(f"{base}{LIBGEN_PROBE_PATH}", timeout=timeout)
        lowered = body.lower()
        if not body:
            return base, "sem resposta"
        if NGINX_PLACEHOLDER in lowered:
            return base, "apenas o placeholder do nginx"
        if "md5=" in lowered or "<table" in lowered or "libgen" in lowered:
            return base, "respondendo"
        return None  # answer from something that is not the LibGen app

    with ThreadPoolExecutor(max_workers=_PROBE_WORKERS) as pool:
        outcomes = [o for o in pool.map(_one, LIBGEN_BASE_URLS) if o]

    healthy = [base for base, verdict in outcomes if verdict == "respondendo"]
    if healthy:
        return LibraryStatus("libgen", True, f"app respondendo em {healthy[0]}")
    detail = "; ".join(f"{base.removeprefix('https://')}: {verdict}" for base, verdict in outcomes)
    return LibraryStatus("libgen", False, detail or "sem resposta")


def probe_annas(timeout: float = _PROBE_TIMEOUT) -> LibraryStatus:
    """Probe Anna's Archive; a 200 carrying the shutdown notice still means offline."""

    def _one(base: str) -> tuple[str, str] | None:
        body = _fetch(base + "/", timeout=timeout)
        lowered = body.lower()
        if not body:
            return base, "sem resposta"
        if _ANNAS_SHUTDOWN_NOTICE in lowered:
            return base, "encerrou em 2026-12-16 (acao de enforcement)"
        return base, "respondendo"

    with ThreadPoolExecutor(max_workers=_PROBE_WORKERS) as pool:
        outcomes = [o for o in pool.map(_one, ANNAS_BASE_URLS) if o]

    healthy = [base for base, verdict in outcomes if verdict == "respondendo"]
    if healthy:
        return LibraryStatus("annas", True, f"respondendo em {healthy[0]}")
    detail = "; ".join(f"{base.removeprefix('https://')}: {verdict}" for base, verdict in outcomes)
    return LibraryStatus("annas", False, detail or "sem resposta")


def probe_scihub(mirror_manager, *, force_probe: bool = False) -> LibraryStatus:
    """Read Sci-Hub availability from the mirror manager's own probe results.

    No request is made here: the chain probes mirrors article-by-article and the
    manager remembers a total failure, so this stays free on the happy path.
    ``force_probe`` (the ``status`` command) asks the mirrors directly.
    """
    configured = len(getattr(mirror_manager, "mirrors", []) or [])
    cached = getattr(mirror_manager, "cached_mirror", None)
    if cached:
        return LibraryStatus("sci-hub", True, f"espelho saudavel: {cached}")
    if not force_probe and getattr(mirror_manager, "all_mirrors_down", False):
        return LibraryStatus(
            "sci-hub",
            False,
            f"nenhum dos {configured} espelhos passou na checagem de artigo",
        )

    if force_probe:
        try:
            working = mirror_manager.get_working_mirror(force_refresh=True)
        except Exception as exc:
            logger.warning("Sci-Hub library offline: %s", exc)
            return LibraryStatus(
                "sci-hub",
                False,
                f"nenhum dos {configured} espelhos passou na checagem de artigo",
            )
        return LibraryStatus("sci-hub", True, f"espelho saudavel: {working}")

    return LibraryStatus("sci-hub", None, f"{configured} espelhos; ainda nao checado")


def check_libraries(mirror_manager) -> dict[str, LibraryStatus]:
    """Probe all three libraries (used by ``scihub-cli status``)."""
    return {
        "sci-hub": probe_scihub(mirror_manager, force_probe=True),
        "libgen": probe_libgen(),
        "annas": probe_annas(),
    }


def offline_error(statuses: dict[str, LibraryStatus]) -> str:
    """Failure text for an item whose own sources are all unreachable.

    Keeps ``FONTES_OFFLINE_PREFIX`` at the front so the MCP classifier reads it
    as a retry-later state instead of "registro ausente".
    """
    parts = [
        f"{status.name}: {status_label(status.online)} ({status.detail})"
        for status in statuses.values()
    ]
    return f"{FONTES_OFFLINE_PREFIX}: " + "; ".join(parts) + ". Repetir mais tarde."


def status_label(online: bool | None) -> str:
    if online is None:
        return "sem checagem"
    return "online" if online else "offline"


_MD5_RE = re.compile(r"^[0-9a-fA-F]{32}$")


def _isbn_checksum_ok(value: str) -> bool:
    """ISBN-10/13 check digit, the only thing that separates a book id from noise."""
    if len(value) == 10:
        total = 0
        for position, char in enumerate(value):
            digit = 10 if char in "Xx" else int(char)
            if position == 9 and char in "Xx":
                digit = 10
            total += digit * (10 - position)
        return total % 11 == 0
    if len(value) == 13:
        digits = [int(char) for char in value]
        total = sum(digit * (1 if index % 2 == 0 else 3) for index, digit in enumerate(digits))
        return total % 10 == 0
    return False


def is_book_identifier(value: str) -> bool:
    """True for identifiers held by the book libraries (ISBN or file MD5).

    Anything else — DOI, URL, arXiv, PMC — belongs to the article chain, and a
    book library must never answer for it: they are different collections.
    """
    token = (value or "").strip()
    if not token or "/" in token or token.startswith(("http://", "https://")):
        return False
    if _MD5_RE.match(token):
        return True
    digits = token.replace("-", "").replace(" ", "")
    return bool(digits.isdigit() and len(digits) in (10, 13) and _isbn_checksum_ok(digits))
