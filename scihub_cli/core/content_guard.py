"""Confere se um PDF baixado é mesmo o artigo pedido.

Evidência é (a) o DOI impresso nas duas primeiras páginas, (b) o título de
metadado conferindo com o texto da página 1, ou (c) caminho de storage opaco
num host de mirror/Sci-Net — ali o registro é chaveado pelo DOI, então um
acerto não pode ser outro artigo. URL com o DOI é uma *alegação*, não
evidência: o mirror constrói `https://sci.bban.top/pdf/<doi>.pdf` para
registros que não tem e responde com qualquer coisa (um PDF de cardiologia
entrou no lugar de um artigo de Learning and Motivation).

Sai daqui do fallback de navegador e passa a valer para TODO download,
inclusive o caminho CLI — era o único guard que faltava.
"""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

from ..config.mirrors import MirrorConfig

# Caminho de storage (hash/uuid), típico dos mirrors.
CAMINHO_OPACO = re.compile(r"^/(?:storage|downloads?)/|/[0-9a-f]{32,}", re.IGNORECASE)
HOSTS_CONFIAVEIS = {urlparse(m).netloc for m in MirrorConfig.get_all_mirrors()} | {"sci-net.xyz"}


def texto_primeiras_paginas(caminho: str | Path, paginas: int = 2) -> str:
    """Texto das primeiras `paginas` do PDF; vazio se não houver/for escaneado."""
    import pymupdf  # lazy: só custa quando já temos bytes na mão

    try:
        with pymupdf.open(caminho) as doc:
            return "".join(doc[i].get_text() for i in range(min(paginas, len(doc))))
    except Exception:
        return ""


def _norm(s: str) -> str:
    s = re.sub(r"[^a-z0-9 ]", " ", (s or "").lower())
    return re.sub(r"\s+", " ", s).strip()


# Páginas sem conteúdo extraível de verdade (PDF escaneado, só carimbo de
# copyright: medido em 10.1038/323533a0, 40 chars/página) não provam nem
# refutam nada — abaixo disso o guard fica inconclusivo e mantém o arquivo.
# ponytail: teto conhecido = um artigo errado também imagem passa; upgrade =
# OCR da capa (pixmap + tesseract) antes de descartar.
_MIN_TEXTO_CONFERIVEL = 150


def vincula(
    doi: str,
    url: str,
    pdf: str | Path | None = None,
    texto: str | None = None,
    titulo: str | None = None,
) -> bool:
    """O arquivo é mesmo o artigo pedido? False = descartar (conteudo_divergente)."""
    extraido = texto is None
    if texto is None:
        if pdf is None:
            return False
        texto = texto_primeiras_paginas(pdf)
    if extraido and len(texto.strip()) < _MIN_TEXTO_CONFERIVEL:
        # Extraído do arquivo e quase vazio: inconclusivo, não é prova de
        # divergência — mantém. `texto=` explícito do chamador não entra aqui.
        return True
    if not texto.strip():
        return True
    if doi and _norm(doi) in _norm(texto):
        return True
    if titulo:
        # Casa pelo começo do título, sem subtítulo: o Crossref traz
        # "Título: Subtítulo" e o PDF pode imprimir só a parte antes dos ":".
        base = _norm(titulo.split(":")[0])
        alvo = " ".join(base.split()[:8])
        if len(alvo) >= 15 and alvo in _norm(texto):
            return True
    partes = urlparse(url)
    return partes.netloc in HOSTS_CONFIAVEIS and bool(CAMINHO_OPACO.search(partes.path))


def titulo_crossref(doi: str, timeout: float = 10.0) -> str | None:
    """Título de referência via Crossref quando o download veio sem metadado.

    Último recurso do guard: espelho não devolve metadado, e artigo antigo
    pode não imprimir o DOI nas duas primeiras páginas.
    """
    import requests

    from ..config.settings import settings

    params = {"mailto": settings.email} if settings.email else {}
    try:
        response = requests.get(
            f"https://api.crossref.org/works/{doi}",
            params=params,
            timeout=timeout,
            headers={"User-Agent": f"scihub-cli/1.0 (mailto:{settings.email or 'none'})"},
        )
        if response.status_code != 200:
            return None
        titulos = response.json().get("message", {}).get("title") or []
        return titulos[0] if titulos else None
    except Exception:
        return None
