#!/usr/bin/env python3
"""MCP server for scihub-cli.

Exposes the batch-download pipeline as MCP tools so MCP hosts (Claude Desktop,
Hermes, ...) can call it without wiring shell commands:

- extrair_dois_csv: extract DOIs from a Scopus-style CSV export
- baixar_batch: run the CLI batch downloader (full OA chain by default)
- fallback_navegador: real-browser fallback for DOIs the CLI cannot find
- verificar: map downloaded PDFs back to DOIs (PyMuPDF, DOI on first 2 pages)

Install: pip install "scihub-cli[mcp]"  (fallback tool additionally needs
the [browser] extra). Run: scihub-mcp
"""

from __future__ import annotations

import csv
import json
import os
import re
import subprocess
import sys
import tempfile

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("scihub")


def _run(args: list[str], timeout: int) -> dict:
    try:
        r = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return {"exit_code": -1, "output": f"TIMEOUT after {timeout}s", "stderr_tail": ""}
    return {
        "exit_code": r.returncode,
        "output": (r.stdout or "")[-3000:],
        "stderr_tail": (r.stderr or "")[-1500:],
    }


def _mcp_extra_missing() -> dict:
    return {
        "exit_code": -1,
        "output": "PyMuPDF not installed. Install with: pip install 'scihub-cli[mcp]'",
    }


def _split_dois(dois: str) -> list[str]:
    """Split a DOI list from free text (one per line, comma- or space-separated)."""
    return [d for d in re.split(r"[\s,]+", dois.strip()) if d]


# Falha -> classe que o agente usa para decidir o próximo passo.
# Ordem importa: a classe mais específica vem primeiro.  "fontes offline" abre
# a lista porque só uma biblioteca fora do ar autoriza desistir do item — e ela
# manda o agente repetir mais tarde em vez de tratar como registro ausente.
_CLASSES = (
    ("fontes offline", "fontes_offline"),
    ("livro nao encontrado", "registro_ausente"),
    ("sem rota de download", "fonte_sem_pdf"),
    ("livro sem pdf", "fonte_sem_pdf"),
    ("conteudo_divergente", "conteudo_divergente"),
    ("placeholder brochure", "registro_ausente"),
    ("all sources failed", "fonte_sem_pdf"),
    ("could not find pdf url", "fonte_sem_pdf"),
    ("no untried download url", "fonte_sem_pdf"),
    ("access denied (403)", "gate_403"),
    ("http 403", "gate_403"),
    ("not a valid pdf", "resposta_nao_pdf"),
    ("html instead of pdf", "resposta_nao_pdf"),
    ("timeout", "timeout"),
    ("deadline", "timeout"),
)


def _classe(erro: str) -> str:
    lowered = (erro or "").lower()
    for token, classe in _CLASSES:
        if token in lowered:
            return classe
    return "erro"


def _baixar_batch_estruturado(res: dict, dois: list[str], outdir: str, only_scihub: bool) -> dict:
    """Turn the CLI run + download-report.json into an actionable JSON result."""
    saida: dict = {"exit_code": res.get("exit_code"), "outdir": outdir}
    if res.get("exit_code") == -1:  # subprocess killed by the tool timeout
        saida["falhas"] = dict.fromkeys(dois, "timeout")
        saida["erro"] = res.get("output") or "timeout"
        return saida
    report = os.path.join(outdir, "download-report.json")
    if not os.path.exists(report):
        saida["erro"] = ("sem_relatorio: " + (res.get("output") or ""))[-400:]
        return saida
    with open(report, encoding="utf-8") as f:
        payload = json.load(f)
    resultados = payload.get("results", [])
    saida["obtidos"] = [r.get("identifier") for r in resultados if r.get("success")]
    falhas: dict = {}
    for r in resultados:
        if r.get("success"):
            continue
        classe = _classe(r.get("error") or "")
        # A cadeia completa já esgotou as fontes sancionadas: repetir a mesma
        # chamada não muda nada — o agente precisa saber para não tentar de novo.
        if classe == "fonte_sem_pdf" and not only_scihub:
            classe = "indisponivel_oa"
        falhas[r.get("identifier")] = classe
    saida["falhas"] = falhas
    # Estado das bibliotecas no momento da rodada: permite distinguir "não
    # existe" de "fonte fora do ar" sem reexecutar a checagem.
    saida["fontes"] = payload.get("libraries")
    saida["report"] = report
    return saida


def vibe_mcp_add_command(remote_url: str = "") -> list[str]:
    """The `vibe mcp add` command that registers this server in Mistral Vibe.

    Without ``remote_url`` it registers a local stdio server via uvx; with one it
    registers the streamable-http endpoint for the remote-only hosts.
    """
    if remote_url:
        return [
            "vibe",
            "mcp",
            "add",
            "scihub",
            "--url",
            remote_url,
            "--transport",
            "streamable-http",
        ]
    return [
        "vibe",
        "mcp",
        "add",
        "scihub",
        "--transport",
        "stdio",
        "--command",
        "uvx",
        "--arg=--from",
        "--arg=scihub-cli[mcp] @ git+https://github.com/elissoncardoso1/scihub-cli.git",
        "--arg=scihub-mcp",
    ]


@mcp.tool()
def extrair_dois_csv(csv_path: str, doi_col: str = "DOI") -> str:
    """Extrai DOIs de um CSV estilo export do Scopus (células com abstract longo OK).

    Retorno JSON: {"total_rows", "dois", "sem_doi", "coluna_ausente",
    "colunas_disponiveis"}. Se `doi_col` não existir no CSV, responde
    coluna_ausente=true com as colunas disponíveis — nunca uma lista vazia
    silenciosa.
    """
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        reader = csv.DictReader(f)
        rows = list(reader)
        colunas = list(reader.fieldnames or [])
    if doi_col not in colunas:
        return json.dumps(
            {
                "total_rows": len(rows),
                "dois": [],
                "sem_doi": [],
                "coluna_ausente": True,
                "colunas_disponiveis": colunas,
            },
            ensure_ascii=False,
        )
    dois, sem_doi = [], []
    for n, r in enumerate(rows, 1):
        d = (r.get(doi_col) or "").replace("https://doi.org/", "").strip()
        (dois if d else sem_doi).append(d if d else f"line {n}: EID={r.get('EID', '?')}")
    uniq = list(dict.fromkeys(dois))
    return json.dumps(
        {
            "total_rows": len(rows),
            "dois": uniq,
            "sem_doi": sem_doi,
            "coluna_ausente": False,
            "colunas_disponiveis": colunas,
        },
        ensure_ascii=False,
    )


@mcp.tool()
def baixar_batch(dois: str, outdir: str, only_scihub: bool = False, timeout_s: int = 240) -> str:
    """Baixa PDFs para uma lista de DOIs. `dois` é texto: um por linha, ou separado por vírgula/espaço.

    Padrão (only_scihub=false): cadeia completa — acesso aberto primeiro
    (Unpaywall, OpenAlex, Europe PMC, arXiv) e Sci-Hub no fim; cobre DOI
    recente e antigo, 60-90s por DOI em DOI sem cópia OA. Divida o lote.
    only_scihub=true: só os espelhos do Sci-Hub — rápido (~10s), mas cobre
    só o que os espelhos indexaram (~ate 2021) e devolve fonte_sem_pdf para
    quase todo DOI >=2022.
    Limite por chamada: 25-30 DOIs e timeout_s<=240 (hosts MCP cortam em 300s;
    acima disso a chamada é derrubada e o processo continua órfão).
    Retorno JSON: {"exit_code", "obtidos": [...], "falhas": {doi: classe},
    "report": ..., "outdir", "fontes": {biblioteca: {online, detail}}}.
    Classes: indisponivel_oa (a cadeia completa já
    esgotou as fontes sancionadas — NÃO repita a chamada; use repositório ou
    acesso manual), fontes_offline (espelhos/bibliotecas fora do artigo —
    repita mais tarde; libgen e annas são bibliotecas de livros e não
    substituem o artigo), fonte_sem_pdf (só com only_scihub=true — refaça com a
    cadeia completa), gate_403 (publisher bloqueou — rota de repositório/OA),
    registro_ausente, timeout, conteudo_divergente, resposta_nao_pdf, erro.
    Com falhas, rechame com fallback_navegador; confira os arquivos com
    verificar — nunca conte pelo log.
    """
    os.makedirs(outdir, exist_ok=True)
    doifile = os.path.join(tempfile.mkdtemp(), "dois.txt")
    with open(doifile, "w") as f:
        f.write("\n".join(_split_dois(dois)) + "\n")
    args = (
        [
            sys.executable,
            "-m",
            "scihub_cli.scihub_dl_refactored",
            "-o",
            outdir,
        ]
        + (["--only-scihub"] if only_scihub else [])
        + [doifile]
    )
    res = _run(args, timeout_s)
    return json.dumps(
        _baixar_batch_estruturado(res, _split_dois(dois), outdir, only_scihub),
        ensure_ascii=False,
    )


@mcp.tool()
def fallback_navegador(dois: str, outdir: str, timeout_s: int = 240) -> str:
    """Re-tentativa com navegador real (Chrome do sistema, perfil persistente) para DOIs que o baixar_batch não obteve.

    `dois` é texto: um por linha, ou separado por vírgula/espaço.
    Limite: 4-5 DOIs por chamada (a chamada é bloqueante e o host MCP corta em
    300s) — passe um DOI por vez acima disso.
    Requer o extra [browser]: pip install 'scihub-cli[mcp,browser]'.
    Retorno JSON: {"exit_code", "obtidos": N, "falhas": {doi: status},
    "relatorio": ...}. status: falhou | erro | timeout.
    """
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        return json.dumps(
            {
                "exit_code": -1,
                "erro": "playwright não instalado. Instale com: "
                "pip install 'scihub-cli[mcp,browser]' (usa o Chrome do sistema).",
            },
            ensure_ascii=False,
        )
    doifile = os.path.join(tempfile.mkdtemp(), "dois.txt")
    with open(doifile, "w") as f:
        f.write("\n".join(_split_dois(dois)) + "\n")
    res = _run(
        [sys.executable, "-m", "scihub_cli.fallback_navegador", doifile, "-o", outdir],
        timeout_s,
    )
    relatorio = os.path.join(outdir, "relatorio_fallback.json")
    saida: dict = {"exit_code": res.get("exit_code"), "relatorio": relatorio}
    if res.get("exit_code") == -1:
        saida["falhas"] = dict.fromkeys(_split_dois(dois), "timeout")
        saida["erro"] = res.get("output") or "timeout"
        return json.dumps(saida, ensure_ascii=False)
    if os.path.exists(relatorio):
        with open(relatorio, encoding="utf-8") as f:
            itens = json.load(f)
        ok = {"baixado", "ja_tinha"}
        saida["obtidos"] = sum(1 for i in itens if i.get("status") in ok)
        saida["falhas"] = {
            i.get("doi"): i.get("status") or "erro" for i in itens if i.get("status") not in ok
        }
    else:
        saida["erro"] = (res.get("output") or "sem_relatorio")[-400:]
    return json.dumps(saida, ensure_ascii=False)


@mcp.tool()
def verificar(outdir: str, dois: str = "") -> str:
    """Confere os PDFs de `outdir` contra os DOIs (DOI nas 2 primeiras páginas).

    `dois` é texto: um por linha, ou separado por vírgula/espaço. Vazio deriva
    a lista dos nomes de arquivo em `outdir`.
    Retorno JSON: {"obtidos": {doi: arquivo}, "invalidos": {doi: {...}},
    "erros": {...}, "ausentes": [...]}. Conte por aqui, nunca pelo log.
    """
    try:
        import pymupdf
    except ImportError:
        return json.dumps(_mcp_extra_missing(), ensure_ascii=False)

    def norm(s: str) -> str:
        s = re.sub(r"[^a-z0-9 ]", " ", s.lower())
        return re.sub(r"\s+", " ", s).strip()

    files = [f for f in os.listdir(outdir) if f.lower().endswith(".pdf")]
    dois_list = _split_dois(dois)
    if not dois_list:
        dois_list = [f.rsplit(".", 1)[0].replace("_", "/", 1) for f in files]
    mapeados: dict = {}
    ausentes = list(dois_list)
    for fn in files:
        stem = fn[:-4]
        esperado = stem.replace("_", "/")  # the CLI's sanitized-DOI filename form
        doi_alvo = next(
            (d for d in dois_list if esperado.startswith(d) or d in stem.replace("_", "/")),
            None,
        )
        try:
            doc = pymupdf.open(os.path.join(outdir, fn))
            txt = norm(" ".join(doc[i].get_text() for i in range(min(2, len(doc)))))
            if doi_alvo:
                ok = norm(doi_alvo) in txt  # norm strips ./_ on both sides
                mapeados[doi_alvo] = {"arquivo": fn, "paginas": len(doc), "valido": ok}
                if ok and doi_alvo in ausentes:
                    ausentes.remove(doi_alvo)
        except Exception as e:
            mapeados[doi_alvo or fn] = {"erro": str(e)[:120]}
    return json.dumps(
        {
            "obtidos": {d: v.get("arquivo") for d, v in mapeados.items() if v.get("valido")},
            "invalidos": {
                d: v
                for d, v in mapeados.items()
                if isinstance(v, dict) and not v.get("valido", True) and "erro" not in v
            },
            "erros": {d: v for d, v in mapeados.items() if "erro" in v},
            "ausentes": ausentes,
        },
        ensure_ascii=False,
    )


def main() -> None:
    """Run the MCP server. Transport via --transport or MCP_TRANSPORT (stdio|sse|streamable-http)."""
    import argparse

    ap = argparse.ArgumentParser(description="scihub-cli MCP server")
    ap.add_argument(
        "--transport",
        default=os.environ.get("MCP_TRANSPORT", "stdio"),
        choices=["stdio", "sse", "streamable-http"],
        help="stdio (local hosts) or streamable-http (remote hosts: ChatGPT, Claude.ai)",
    )
    ap.add_argument(
        "--host",
        default=os.environ.get("MCP_HOST", "127.0.0.1"),
        help="bind address for streamable-http (default 127.0.0.1; use 0.0.0.0 to expose)",
    )
    ap.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("MCP_PORT", "8000")),
        help="port for streamable-http (default 8000)",
    )
    args = ap.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)


if __name__ == "__main__":
    main()
