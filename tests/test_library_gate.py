"""Library gate: per-library availability and the fontes_offline classification."""

import json
from pathlib import Path

from scihub_cli.core import library_gate
from scihub_cli.core.library_gate import (
    FONTES_OFFLINE_PREFIX,
    LibraryStatus,
    offline_error,
    probe_annas,
    probe_libgen,
    probe_scihub,
)
from scihub_cli.mcp_server import _classe
from scihub_cli.models import DownloadResult

_NGINX = "<html><head><title>Welcome to nginx!</title></head><body></body></html>"
_LIBGEN_ROWS = (
    "<html><head><title>Libgen</title></head><body>"
    '<a href="book/index.php?md5=0123456789abcdef0123456789abcdef">row</a>'
    "</body></html>"
)
_ANNAS_SHUTDOWN = "<html><body><h1>The end of Anna's Archive</h1>locked out</body></html>"
_ANNAS_LIVE = "<html><body><h1>Anna's Archive</h1>search books</body></html>"


def _offline_statuses() -> dict[str, LibraryStatus]:
    return {
        "sci-hub": LibraryStatus(
            "sci-hub", False, "nenhum dos 10 espelhos passou na checagem de artigo"
        ),
        "libgen": LibraryStatus("libgen", False, "libgen.li: apenas o placeholder do nginx"),
        "annas": LibraryStatus(
            "annas", False, "annas-archive.gl: encerrou em 2026-12-16 (acao de enforcement)"
        ),
    }


class _DeadMirrorManager:
    mirrors = ["https://sci-hub.dead"]
    cached_mirror = None
    all_mirrors_down = True

    def get_working_mirror(self, force_refresh: bool = False):  # noqa: ARG002
        raise Exception("All mirrors are unavailable")


def _patch_fetch(monkeypatch, body_for_url):
    def fake_fetch(url: str, *, timeout: float = 8.0) -> str:  # noqa: ARG001
        return body_for_url(url)

    monkeypatch.setattr(library_gate, "_fetch", fake_fetch)


def test_libgen_offline_when_only_nginx_answers(monkeypatch):
    _patch_fetch(monkeypatch, lambda url: _NGINX)

    status = probe_libgen()

    assert status.online is False
    assert "nginx" in status.detail


def test_libgen_online_when_the_app_returns_rows(monkeypatch):
    _patch_fetch(monkeypatch, lambda url: _LIBGEN_ROWS)

    status = probe_libgen()

    assert status.online is True
    assert "respondendo" in status.detail


def test_libgen_offline_when_nobody_answers(monkeypatch):
    _patch_fetch(monkeypatch, lambda url: "")

    status = probe_libgen()

    assert status.online is False
    assert "sem resposta" in status.detail


def test_annas_offline_when_the_shutdown_notice_is_served(monkeypatch):
    # HTTP 200 with the closure notice is still an offline library.
    _patch_fetch(monkeypatch, lambda url: _ANNAS_SHUTDOWN)

    status = probe_annas()

    assert status.online is False
    assert "2026-12-16" in status.detail


def test_annas_online_when_a_mirror_serves_the_site(monkeypatch):
    _patch_fetch(monkeypatch, lambda url: _ANNAS_LIVE)

    status = probe_annas()

    assert status.online is True


def test_scihub_offline_when_no_mirror_passes_the_article_check():
    status = probe_scihub(_DeadMirrorManager())

    assert status.online is False
    assert "nenhum dos 1" in status.detail


def test_scihub_is_undeclared_before_anyone_asks():
    """Reading the gate must not make requests: the chain does the probing."""

    class _Untouched:
        mirrors = ["https://sci-hub.a"]

        def get_working_mirror(self, force_refresh: bool = False):  # noqa: ARG002
            raise AssertionError("gate probed the network")

    status = probe_scihub(_Untouched())

    assert status.online is None


def test_scihub_status_command_forces_a_real_probe():
    class _HealthyMirrorManager:
        mirrors = ["https://sci-hub.a", "https://sci-hub.b"]
        cached_mirror = None
        all_mirrors_down = False

        def get_working_mirror(self, force_refresh: bool = False) -> str:  # noqa: ARG002
            return "https://sci-hub.b"

    status = probe_scihub(_HealthyMirrorManager(), force_probe=True)

    assert status.online is True
    assert "sci-hub.b" in status.detail


def test_offline_error_leads_with_the_classified_token():
    message = offline_error(_offline_statuses())

    assert message.startswith(FONTES_OFFLINE_PREFIX)
    # Every library is named so the reader knows what was checked.
    assert "sci-hub" in message and "libgen" in message and "annas" in message


def test_mcp_classifier_reads_the_offline_token_as_retry_later():
    assert _classe(offline_error(_offline_statuses())) == "fontes_offline"


def test_client_drops_scihub_and_reports_offline(monkeypatch, tmp_path):
    from scihub_cli.client import SciHubClient

    monkeypatch.setattr("scihub_cli.client.probe_libgen", lambda: _offline_statuses()["libgen"])
    monkeypatch.setattr("scihub_cli.client.probe_annas", lambda: _offline_statuses()["annas"])

    client = SciHubClient(
        mirror_manager=_DeadMirrorManager(),  # type: ignore[arg-type]
        output_dir=str(tmp_path),
        only_scihub=True,
    )
    client.source_manager.enable_year_routing = False

    result = client.download_paper("10.1234/abcd")

    assert result.success is False
    assert result.error is not None and result.error.startswith(FONTES_OFFLINE_PREFIX)
    # The chain must not keep a source the gate already proved unreachable.
    assert "Sci-Hub" not in client.source_manager.sources


def test_report_carries_the_library_state(tmp_path):
    from scihub_cli.scihub_dl_refactored import _write_report

    failed = DownloadResult(
        identifier="10.1234/abcd",
        normalized_identifier="10.1234/abcd",
        success=False,
        error=offline_error(_offline_statuses()),
    )

    report_path = _write_report([failed], str(tmp_path), libraries=_offline_statuses())
    payload = json.loads(Path(report_path).read_text(encoding="utf-8"))

    assert payload["libraries"]["sci-hub"]["online"] is False
    assert "nginx" in payload["libraries"]["libgen"]["detail"]
    assert payload["results"][0]["error"].startswith(FONTES_OFFLINE_PREFIX)
