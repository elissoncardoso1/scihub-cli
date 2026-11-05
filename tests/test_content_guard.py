"""Guard de conteúdo: todo download tem que conferir com o DOI/título pedido."""

from pathlib import Path

import pymupdf

from scihub_cli.core.content_guard import texto_primeiras_paginas, vincula

DOI = "10.1016/j.lmot.2020.101694"
BBAN = f"https://sci.bban.top/pdf/{DOI}.pdf"
WRONG = "FIT Clinical Decision Making A646 JACC March 17, 2015 Volume 65"


def _pdf(path: Path, texto: str) -> Path:
    doc = pymupdf.open()
    page = doc.new_page()
    if texto:
        page.insert_text((72, 72), texto)
    doc.save(path)
    doc.close()
    return path


def test_caso_negativo_sintetico_pdf_errado_e_descartado(tmp_path: Path):
    """O mirror serve um PDF válido (header %PDF ok) de OUTRO artigo: descartar."""
    errado = _pdf(tmp_path / "errado.pdf", WRONG)
    assert texto_primeiras_paginas(errado).strip()
    assert not vincula(DOI, BBAN, pdf=errado)


def test_doi_impresso_nas_duas_primeiras_paginas_confere(tmp_path: Path):
    bom = _pdf(tmp_path / "bom.pdf", f"Learning and Motivation 71 (2020)\n{DOI}")
    assert vincula(DOI, BBAN, pdf=bom)


def test_titulo_de_metadado_confere_quando_o_doi_nao_impresso(tmp_path: Path):
    titulo = "A comparison of two pairing procedures to establish praise as a reinforcer"
    sem_doi = _pdf(tmp_path / "sem_doi.pdf", titulo.upper())
    assert vincula(DOI, BBAN, pdf=sem_doi, titulo=titulo)
    # Título de metadado que não bate com o PDF = artigo errado.
    assert not vincula(DOI, BBAN, pdf=sem_doi, titulo="Totally different article title")


def test_pdf_sem_texto_extraivel_e_inconclusivo(tmp_path: Path):
    vazio = _pdf(tmp_path / "vazio.pdf", "")
    assert texto_primeiras_paginas(vazio) == ""
    assert vincula(DOI, BBAN, pdf=vazio)


def test_caminho_opaco_em_host_confiavel_continua_valendo(tmp_path: Path):
    assert vincula(DOI, "https://sci-net.xyz/storage/9744890/" + "a" * 64 + "/T.pdf", texto="")
    assert vincula(DOI, "https://sci-hub.ru/storage/2024/1/abc/paper.pdf", texto="")
    assert not vincula(DOI, "https://onlinelibrary.wiley.com/doi/pdf/" + DOI, texto=WRONG)
