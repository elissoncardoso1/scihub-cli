"""MCP server + browser-fallback guard tests."""

import asyncio

import pytest


class TestFallbackGuard:
    """The `vincula` guard must reject a wrong PDF served under a claimed-DOI URL."""

    DOI = "10.1016/j.lmot.2020.101694"
    WRONG_TEXT = "FIT Clinical Decision Making A646 JACC March 17, 2015 Volume 65"

    def test_url_with_doi_is_not_evidence(self):
        from scihub_cli.fallback_navegador import vincula

        assert not vincula(
            self.DOI, f"https://sci.bban.top/pdf/{self.DOI}.pdf", texto=self.WRONG_TEXT
        )

    def test_doi_in_pdf_text_is_evidence(self):
        from scihub_cli.fallback_navegador import vincula

        assert vincula(
            self.DOI,
            f"https://sci.bban.top/pdf/{self.DOI}.pdf",
            texto=f"Learning and Motivation 71 (2020) {self.DOI}",
        )

    def test_opaque_storage_path_on_trusted_host_is_evidence(self):
        from scihub_cli.fallback_navegador import vincula

        assert vincula(
            self.DOI, "https://sci-net.xyz/storage/9744890/" + "a" * 64 + "/Title.pdf", texto=""
        )
        assert vincula(self.DOI, "https://sci-hub.ru/storage/2024/1/abc/paper.pdf", texto="")

    def test_publisher_and_unknown_hosts_rejected(self):
        from scihub_cli.fallback_navegador import vincula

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
