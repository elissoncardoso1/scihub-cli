"""Book stage: LibGen parsing, routing and the download/absence/offline outcomes.

The markup fixture is a real LibGen results table captured from the archive,
so the parser is checked against what the app actually serves.
"""

import hashlib
from pathlib import Path

from scihub_cli.client import SciHubClient
from scihub_cli.core.library_gate import (
    FONTES_OFFLINE_PREFIX,
    LibraryStatus,
    is_book_identifier,
)
from scihub_cli.mcp_server import _classe
from scihub_cli.sources.libgen_source import (
    LibGenRecord,
    parse_results,
    search_books,
)

FIXTURE = Path(__file__).parent / "fixtures" / "libgen_results.html"
_NGINX = "<html><head><title>Welcome to nginx!</title></head><body></body></html>"


def _fixture_html() -> str:
    return FIXTURE.read_text(encoding="utf-8")


def _online(name: str) -> LibraryStatus:
    return LibraryStatus(name, True, "respondendo")


def _offline(name: str) -> LibraryStatus:
    return LibraryStatus(name, False, "apenas o placeholder do nginx")


def _client(tmp_path, book_statuses) -> SciHubClient:
    client = SciHubClient(output_dir=str(tmp_path), only_scihub=True)
    client.source_manager.enable_year_routing = False
    # Freeze both gates so no request leaves the test.
    client._library_gate = {
        "sci-hub": LibraryStatus("sci-hub", None, "sem checagem"),
        **book_statuses,
    }
    return client


def _pdf_response(pdf_bytes: bytes, url: str):
    """Response double covering what FileDownloader reads from a stream."""

    class _Response:
        status_code = 200
        text = ""

        def __init__(self):
            self.url = url
            self.headers = {
                "Content-Type": "application/pdf",
                "Content-Length": str(len(pdf_bytes)),
            }

        def iter_content(self, chunk_size=8192):  # noqa: ARG002
            yield pdf_bytes

        @property
        def content(self):
            return pdf_bytes

    return _Response()


def test_parse_results_reads_the_real_table():
    records = parse_results(_fixture_html())

    assert len(records) == 4
    pdf = [record for record in records if record.is_pdf]
    assert len(pdf) == 1
    assert pdf[0].md5 == "df6f07c6a5eb2e2f27dc4a6a3225dade"
    assert pdf[0].file_id == "108123708"
    assert pdf[0].title
    assert {record.extension for record in records} >= {"pdf", "epub", "mobi"}


def test_search_books_calls_nginx_placeholder_offline(monkeypatch):
    class _Response:
        status_code = 200
        text = _NGINX

    monkeypatch.setattr(
        "scihub_cli.sources.libgen_source.requests.get", lambda *a, **k: _Response()
    )

    records, reason = search_books("9780061120084", "https://libgen.li")

    assert records == []
    assert reason is not None and "nginx" in reason


def test_search_books_returns_no_records_when_the_table_has_no_match(monkeypatch):
    class _Response:
        status_code = 200
        text = "<html><body><table id='tablelibgen'></table> " + "x" * 600 + "</body></html>"

    monkeypatch.setattr(
        "scihub_cli.sources.libgen_source.requests.get", lambda *a, **k: _Response()
    )

    records, reason = search_books("0000000000000", "https://libgen.li")

    assert records == []
    assert reason is None  # the app answered: absence, not an outage


def test_book_is_discarded_only_when_its_own_libraries_are_offline(monkeypatch, tmp_path):
    monkeypatch.setattr("scihub_cli.client.probe_libgen", lambda: _offline("libgen"))
    monkeypatch.setattr("scihub_cli.client.probe_annas", lambda: _offline("annas"))
    client = _client(tmp_path, {"libgen": _offline("libgen"), "annas": _offline("annas")})

    result = client.download_paper("9780061120084")

    assert result.success is False
    assert result.error is not None and result.error.startswith(FONTES_OFFLINE_PREFIX)
    assert "libgen" in result.error and "annas" in result.error
    assert _classe(result.error) == "fontes_offline"


def test_book_absence_is_reported_when_the_library_answers(monkeypatch, tmp_path):
    client = _client(tmp_path, {"libgen": _online("libgen"), "annas": _offline("annas")})
    monkeypatch.setattr(
        "scihub_cli.client.libgen_search_any",
        lambda query, *a, **k: ([], "", "https://libgen.li"),
    )

    result = client.download_paper("9780061120084")

    assert result.success is False
    assert "Livro nao encontrado" in (result.error or "")
    assert _classe(result.error or "") == "registro_ausente"


def test_book_without_pdf_records_is_classified_as_missing_pdf(monkeypatch, tmp_path):
    records = [r for r in parse_results(_fixture_html()) if not r.is_pdf]
    client = _client(tmp_path, {"libgen": _online("libgen"), "annas": _offline("annas")})
    monkeypatch.setattr(
        "scihub_cli.client.libgen_search_any",
        lambda query, *a, **k: (records, "", "https://libgen.li"),
    )

    result = client.download_paper("9780061120084")

    assert result.success is False
    assert "Livro sem pdf" in (result.error or "")
    assert _classe(result.error or "") == "fonte_sem_pdf"


def test_book_downloads_and_matches_the_published_md5(monkeypatch, tmp_path):
    pdf_bytes = b"%PDF-1.4\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n"
    md5 = hashlib.md5(pdf_bytes).hexdigest()
    record = LibGenRecord(
        md5=md5,
        title="A Verified Book",
        author="Nobody",
        year="1999",
        extension="pdf",
        file_id="123",
    )
    client = _client(tmp_path, {"libgen": _online("libgen"), "annas": _offline("annas")})
    monkeypatch.setattr(
        "scihub_cli.client.libgen_search_any",
        lambda query, *a, **k: ([record], "", "https://libgen.li"),
    )

    class _Response:
        status_code = 200
        text = ""

        def __init__(self):
            self.url = "https://libgen.li/file.php?id=123"
            self.headers = {
                "Content-Type": "application/pdf",
                "Content-Length": str(len(pdf_bytes)),
            }

        def iter_content(self, chunk_size=8192):  # noqa: ARG002
            yield pdf_bytes

        @property
        def content(self):
            return pdf_bytes

    monkeypatch.setattr(
        "scihub_cli.core.downloader.requests.Session.get",
        lambda self, *a, **k: _Response(),
    )

    result = client.download_paper("9780061120084")

    assert result.success is True, result.error
    assert result.source == "LibGen"
    assert Path(result.file_path).read_bytes() == pdf_bytes
    assert result.metadata["md5"] == md5


def test_md5_mismatch_is_rejected_and_the_file_removed(monkeypatch, tmp_path):
    pdf_bytes = b"%PDF-1.4\nnot the published file\n%%EOF\n"
    record = LibGenRecord(
        md5="0" * 32,
        title="Tampered",
        author="Nobody",
        year="1999",
        extension="pdf",
        file_id="123",
    )
    client = _client(tmp_path, {"libgen": _online("libgen"), "annas": _offline("annas")})
    monkeypatch.setattr(
        "scihub_cli.client.libgen_search_any",
        lambda query, *a, **k: ([record], "", "https://libgen.li"),
    )

    class _Response:
        status_code = 200
        text = ""

        def __init__(self):
            self.url = "https://libgen.li/file.php?id=123"
            self.headers = {
                "Content-Type": "application/pdf",
                "Content-Length": str(len(pdf_bytes)),
            }

        def iter_content(self, chunk_size=8192):  # noqa: ARG002
            yield pdf_bytes

        @property
        def content(self):
            return pdf_bytes

    monkeypatch.setattr(
        "scihub_cli.core.downloader.requests.Session.get",
        lambda self, *a, **k: _Response(),
    )

    result = client.download_paper("9780061120084")

    assert result.success is False
    assert "conteudo_divergente" in (result.error or "")
    assert list(tmp_path.glob("*.pdf")) == []
    assert _classe(result.error or "") == "conteudo_divergente"


def test_identifiers_are_routed_to_their_own_library():
    assert is_book_identifier("9780061120084")  # valid ISBN-13
    assert is_book_identifier("0061120081")  # valid ISBN-10
    assert is_book_identifier("a" * 32)  # file MD5
    assert not is_book_identifier("9780061120085")  # bad check digit
    assert not is_book_identifier("10.1234/abcd")  # DOI: article chain
    assert not is_book_identifier("https://libgen.li/book/index.php?md5=aa")
    assert not is_book_identifier("10.1038/nature12373")


def test_batch_file_sends_an_isbn_through_the_book_stage(monkeypatch, tmp_path):
    """The MCP/CLI path: a book identifier in a batch never reaches Sci-Hub."""
    pdf_bytes = b"%PDF-1.4\n1 0 obj <<>> endobj\ntrailer <<>>\n%%EOF\n"
    record = LibGenRecord(
        md5=hashlib.md5(pdf_bytes).hexdigest(),
        title="Batch Book",
        author="Nobody",
        year="1999",
        extension="pdf",
        file_id="321",
    )
    ids = tmp_path / "ids.txt"
    ids.write_text("978-0-06-112008-4\n", encoding="utf-8")

    client = _client(tmp_path, {"libgen": _online("libgen"), "annas": _offline("annas")})
    searches: list[str] = []

    def _search(query, *args, **kwargs):
        searches.append(query)
        return [record], "", "https://libgen.li"

    monkeypatch.setattr("scihub_cli.client.libgen_search_any", _search)
    monkeypatch.setattr(
        "scihub_cli.core.downloader.requests.Session.get",
        lambda self, *a, **k: _pdf_response(pdf_bytes, "https://libgen.li/file.php?id=321"),
    )

    results = client.download_from_file(str(ids), parallel=1)

    assert len(results) == 1
    assert results[0].success is True, results[0].error
    assert results[0].source == "LibGen"
    # Hyphens are stripped for the lookup, and Sci-Hub was never consulted.
    assert searches == ["9780061120084"]
    assert results[0].file_path
    assert Path(results[0].file_path).name == "Batch Book.pdf"
