"""MCP server + browser-fallback guard tests."""

import asyncio

import pytest


class TestFallbackGuard:
    """The `vincula` guard must reject a wrong PDF served under a claimed-DOI URL."""

    DOI = "10.1016/j.lmot.2020.101694"
    WRONG_TEXT = "FIT Clinical Decision Making A646 JACC March 17, 2015 Volume 65"

    def test_url_with_doi_is_not_evidence(self):
        from scihub_cli.core.content_guard import vincula

        assert not vincula(
            self.DOI, f"https://sci.bban.top/pdf/{self.DOI}.pdf", texto=self.WRONG_TEXT
        )

    def test_doi_in_pdf_text_is_evidence(self):
        from scihub_cli.core.content_guard import vincula

        assert vincula(
            self.DOI,
            f"https://sci.bban.top/pdf/{self.DOI}.pdf",
            texto=f"Learning and Motivation 71 (2020) {self.DOI}",
        )

    def test_opaque_storage_path_on_trusted_host_is_evidence(self):
        from scihub_cli.core.content_guard import vincula

        assert vincula(
            self.DOI, "https://sci-net.xyz/storage/9744890/" + "a" * 64 + "/Title.pdf", texto=""
        )
        assert vincula(self.DOI, "https://sci-hub.ru/storage/2024/1/abc/paper.pdf", texto="")

    def test_publisher_and_unknown_hosts_rejected(self):
        from scihub_cli.core.content_guard import vincula

        assert not vincula(
            self.DOI, f"https://onlinelibrary.wiley.com/doi/pdf/{self.DOI}", texto=self.WRONG_TEXT
        )
        assert not vincula(self.DOI, "https://exemplo.invalid/x.pdf", texto=self.WRONG_TEXT)


def _schemas():
    pytest.importorskip("mcp")
    from scihub_cli.mcp_server import mcp

    return {t.name: t.inputSchema for t in asyncio.run(mcp.list_tools())}


class TestMcpServer:
    def test_tools_registered(self):
        pytest.importorskip("mcp")
        import asyncio

        from scihub_cli.mcp_server import mcp

        tools = asyncio.run(mcp.list_tools())
        names = {t.name for t in tools}
        assert names == {"extrair_dois_csv", "baixar_batch", "fallback_navegador", "verificar"}

    def test_schemas_are_portable(self):
        """OpenAI/Gemini hosts validate JSON Schema strictly: no unions, no $ref, valid names."""
        pytest.importorskip("mcp")
        import asyncio
        import re

        from scihub_cli.mcp_server import mcp

        for tool in asyncio.run(mcp.list_tools()):
            assert re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", tool.name), tool.name
            schema = tool.inputSchema
            assert schema.get("type") == "object"
            blob = str(schema)
            for banned in ("anyOf", "oneOf", "$ref", "patternProperties"):
                assert banned not in blob, f"{tool.name} uses {banned}"

    @pytest.mark.parametrize("tool", ["baixar_batch", "fallback_navegador", "verificar"])
    def test_doi_parameter_is_a_plain_string(self, tool):
        """A JSON array of DOIs does not survive the trip through an MCP host.

        Hosts that relay the call as free-form JSON wrap the array as
        ``{"item": [...]}`` and reject it before the tool runs, so the DOI
        list is accepted as text instead.
        """
        schema = _schemas()[tool]
        doi_param = schema["properties"]["dois"]
        assert doi_param["type"] == "string", f"{tool}.dois must be a string"

    def test_dois_are_split_from_free_text(self):
        from scihub_cli.mcp_server import _split_dois

        assert _split_dois("10.1002/da.22788\n10.1007/s00737-015-0512-5") == [
            "10.1002/da.22788",
            "10.1007/s00737-015-0512-5",
        ]
        assert _split_dois("10.1002/da.22788, 10.1007/s00737-015-0512-5") == [
            "10.1002/da.22788",
            "10.1007/s00737-015-0512-5",
        ]
        assert _split_dois("") == []

    def test_baixar_batch_writes_one_doi_per_line(self, tmp_path, monkeypatch):
        """The CLI reads a file with one DOI per line; that is what the tool must produce."""
        from scihub_cli import mcp_server

        written = {}

        def fake_run(args, timeout):
            written["doifile"] = args[-1]
            return {"exit_code": 0, "output": "", "stderr_tail": ""}

        monkeypatch.setattr(mcp_server, "_run", fake_run)
        mcp_server.baixar_batch(
            dois="10.1002/da.22788\n10.1007/s00737-015-0512-5",
            outdir=str(tmp_path / "out"),
        )

        with open(written["doifile"]) as f:
            assert f.read().split() == ["10.1002/da.22788", "10.1007/s00737-015-0512-5"]


def test_baixar_batch_returns_structured_json(tmp_path, monkeypatch):
    """The tool must hand the agent classes, not a raw log tail."""
    import json

    from scihub_cli import mcp_server

    outdir = tmp_path / "out"
    outdir.mkdir()
    (outdir / "download-report.json").write_text(
        json.dumps(
            {
                "results": [
                    {"identifier": "10.1/ok", "success": True},
                    {
                        "identifier": "10.2/no-source",
                        "success": False,
                        "error": "Could not find PDF URL for 10.2/no-source from any source",
                    },
                    {"identifier": "10.3/gate", "success": False, "error": "Access denied (403)"},
                    {
                        "identifier": "10.4/wrong",
                        "success": False,
                        "error": "conteudo_divergente: o PDF nao confere",
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        mcp_server, "_run", lambda args, timeout: {"exit_code": 1, "output": "", "stderr_tail": ""}
    )
    out = json.loads(mcp_server.baixar_batch(dois="10.1/ok\n10.2/no-source", outdir=str(outdir)))

    assert out["obtidos"] == ["10.1/ok"]
    assert out["falhas"] == {
        "10.2/no-source": "indisponivel_oa",  # cadeia completa esgotada: não repetir
        "10.3/gate": "gate_403",
        "10.4/wrong": "conteudo_divergente",
    }
    assert out["report"].endswith("download-report.json")

    # Mesma falha vinda do modo só-espelhos fica re-tentável (cadeia completa).
    out_espelhos = json.loads(
        mcp_server.baixar_batch(dois="10.2/no-source", outdir=str(outdir), only_scihub=True)
    )
    assert out_espelhos["falhas"]["10.2/no-source"] == "fonte_sem_pdf"


def test_baixar_batch_timeout_maps_every_doi(tmp_path, monkeypatch):
    import json

    from scihub_cli import mcp_server

    monkeypatch.setattr(
        mcp_server,
        "_run",
        lambda args, timeout: {
            "exit_code": -1,
            "output": f"TIMEOUT after {timeout}s",
            "stderr_tail": "",
        },
    )
    out = json.loads(mcp_server.baixar_batch(dois="10.1/a\n10.2/b", outdir=str(tmp_path)))

    assert out["falhas"] == {"10.1/a": "timeout", "10.2/b": "timeout"}
    assert "240" in out["erro"]


def test_extrair_csv_coluna_ausente(tmp_path):
    import json

    from scihub_cli import mcp_server

    csv_path = tmp_path / "export.csv"
    csv_path.write_text("EID,Title\n2-s2.0-1,Sem DOI aqui\n", encoding="utf-8")

    out = json.loads(mcp_server.extrair_dois_csv(str(csv_path), doi_col="DOI"))

    assert out["coluna_ausente"] is True
    assert out["colunas_disponiveis"] == ["EID", "Title"]
    assert out["dois"] == []


def test_timeout_s_default_fits_the_mcp_host_cap():
    """Hosts cut MCP calls at 300s: the tool default must sit below that."""
    assert _schemas()["baixar_batch"]["properties"]["timeout_s"]["default"] == 240
    assert _schemas()["fallback_navegador"]["properties"]["timeout_s"]["default"] == 240


def test_baixar_batch_defaults_to_the_full_chain():
    """Mirror-only mode returned 0/5 for 2022+ DOIs; the OA chain is the default."""
    assert _schemas()["baixar_batch"]["properties"]["only_scihub"]["default"] is False
