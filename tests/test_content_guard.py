"""Guard de conteúdo: todo download tem que conferir com o DOI/título pedido."""

from pathlib import Path

import pymupdf

from scihub_cli.core.content_guard import texto_primeiras_paginas, vincula

DOI = "10.1016/j.lmot.2020.101694"
BBAN = f"https://sci.bban.top/pdf/{DOI}.pdf"
WRONG = "FIT Clinical Decision Making A646 JACC March 17, 2015 Volume 65"


def _pdf(path: Path, texto: str) -> Path:
    import textwrap

    doc = pymupdf.open()
    page = doc.new_page()
    if texto:
        # Quebra em linhas: insert_text não envolve e a linha longa é cortada
        # na borda da página (o texto fora do corte não é extraído de volta).
        page.insert_text((72, 72), textwrap.fill(texto, 80))
    doc.save(path)
    doc.close()
    return path


# Corpo que simula uma página real (> _MIN_TEXTO_CONFERIVEL): abaixo disso o
# guard é inconclusivo por desenho e o teste não exercitaria a comparação.
_CORPO = (
    "Behavior analysis applies to the present study of operant conditioning "
    "and schedules of reinforcement in applied settings. " * 2
)
ERRADO = WRONG + " " + _CORPO


def test_caso_negativo_sintetico_pdf_errado_e_descartado(tmp_path: Path):
    """O mirror serve um PDF válido (header %PDF ok) de OUTRO artigo: descartar."""
    errado = _pdf(tmp_path / "errado.pdf", ERRADO)
    assert texto_primeiras_paginas(errado).strip()
    assert not vincula(DOI, BBAN, pdf=errado)


def test_doi_impresso_nas_duas_primeiras_paginas_confere(tmp_path: Path):
    bom = _pdf(tmp_path / "bom.pdf", f"Learning and Motivation 71 (2020)\n{DOI}\n{_CORPO}")
    assert vincula(DOI, BBAN, pdf=bom)


def test_titulo_de_metadado_confere_quando_o_doi_nao_impresso(tmp_path: Path):
    titulo = "A comparison of two pairing procedures to establish praise as a reinforcer"
    sem_doi = _pdf(tmp_path / "sem_doi.pdf", titulo.upper() + "\n" + _CORPO)
    assert vincula(DOI, BBAN, pdf=sem_doi, titulo=titulo)
    # Título de metadado que não bate com o PDF = artigo errado.
    assert not vincula(DOI, BBAN, pdf=sem_doi, titulo="Totally different article title")


def test_titulo_com_subtitulo_casa_pelo_prefixo(tmp_path: Path):
    """O PDF pode imprimir o título sem o subtítulo que o Crossref traz junto."""
    impresso = "Learning representations by back-propagating errors " + _CORPO
    arq = _pdf(tmp_path / "nature.pdf", impresso)
    assert vincula(
        "10.1038/323533a0",
        "https://sci.bban.top/pdf/10.1038/323533a0.pdf",
        pdf=arq,
        titulo="Learning representations by back-propagating errors: a detailed account",
    )


def test_pdf_só_com_carimbo_é_inconclusivo(tmp_path: Path):
    """Medido em 10.1038/323533a0: 40 chars/página de copyright, sem texto real."""
    carimbado = _pdf(tmp_path / "carimbo.pdf", "© Nature Publishing Group\n1986\n")
    assert len(texto_primeiras_paginas(carimbado).strip()) < 150
    assert vincula(
        "10.1038/323533a0", "https://sci.bban.top/pdf/10.1038/323533a0.pdf", pdf=carimbado
    )


def test_pdf_sem_texto_extraivel_e_inconclusivo(tmp_path: Path):
    vazio = _pdf(tmp_path / "vazio.pdf", "")
    assert texto_primeiras_paginas(vazio) == ""
    assert vincula(DOI, BBAN, pdf=vazio)


def test_caminho_opaco_em_host_confiavel_continua_valendo(tmp_path: Path):
    assert vincula(DOI, "https://sci-net.xyz/storage/9744890/" + "a" * 64 + "/T.pdf", texto="")
    assert vincula(DOI, "https://sci-hub.ru/storage/2024/1/abc/paper.pdf", texto="")
    assert not vincula(DOI, "https://onlinelibrary.wiley.com/doi/pdf/" + DOI, texto=WRONG)
