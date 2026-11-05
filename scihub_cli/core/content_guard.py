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


def vincula(
    doi: str,
    url: str,
    pdf: str | Path | None = None,
    texto: str | None = None,
    titulo: str | None = None,
) -> bool:
    """O arquivo é mesmo o artigo pedido? False = descartar (conteudo_divergente)."""
    if texto is None:
        if pdf is None:
            return False
        texto = texto_primeiras_paginas(pdf)
    if not texto.strip():
        # Sem texto extraível (PDF escaneado): inconclusivo, não é prova de
        # divergência — mantém. ponytail: upgrade = OCR da capa (pixmap+tesseract)
        # se escaneados errados começarem a passar.
        return True
    if doi and _norm(doi) in _norm(texto):
        return True
    if titulo:
        alvo = _norm(titulo)
        # Título curto demais casa por acaso; exige corpo suficiente.
        if len(alvo) >= 15 and alvo in _norm(texto):
            return True
    partes = urlparse(url)
    return partes.netloc in HOSTS_CONFIAVEIS and bool(CAMINHO_OPACO.search(partes.path))
