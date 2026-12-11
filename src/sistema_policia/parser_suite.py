from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Any

import pymupdf as fitz

logger = logging.getLogger(__name__)

_NUP_FORMATADO_RE = re.compile(r"\b(\d{5})\.(\d{6})/(\d{4})-(\d{2})\b")
_NUP_DIGITOS_RE = re.compile(r"(?<!\d)(\d{5})(\d{6})(\d{4})(\d{2})(?!\d)")
_DATA_HORA_SUITE_RE = re.compile(r"\b(\d{2}/\d{2}/\d{4})(?:\s+(?:às|as)?\s*(\d{2}:\d{2}))?\b", re.IGNORECASE)
_DATA_BR_RE = re.compile(r"\b(\d{2})/(\d{2})/(\d{4})\b")
_PRAZO_TEXTO_RE = re.compile(r"\bPrazo\s*:?\s*(\d{2}/\d{2}/\d{4})\b", re.IGNORECASE)
_HC_FRASE_RE = re.compile(r"\bhabeas[\s\-]+corpus\b", re.IGNORECASE)
_HC_SIGLA_RE = re.compile(
    r"\bH\.?\s*C\.?\s*(?:n[º°o\.]*|crim|c[íi]vel|preventiv|repressiv|liberat[óo]ri|\d{3,})",
    re.IGNORECASE,
)
_HC_FILENAME_RE = re.compile(r"(?:^|[\s_\-.])hc(?:[\s_\-.]|$)", re.IGNORECASE)

_KERNING_FIXES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bAssunt\s+o\b", re.IGNORECASE), "Assunto"),
    (re.compile(r"\bÓ\s+rgão\b", re.IGNORECASE), "Órgão"),
    (re.compile(r"\bOr\s+gão\b", re.IGNORECASE), "Órgão"),
    (re.compile(r"\bNí\s+vel\b", re.IGNORECASE), "Nível"),
    (re.compile(r"\bSituaç\s+ão\b", re.IGNORECASE), "Situação"),
    (re.compile(r"\bInteressad\s+o\b", re.IGNORECASE), "Interessado"),
    (re.compile(r"\bUnidad\s+e\b", re.IGNORECASE), "Unidade"),
    (re.compile(r"\bPrioridad\s+e\b", re.IGNORECASE), "Prioridade"),
    (re.compile(r"\bPraz\s+o\b", re.IGNORECASE), "Prazo"),
]

_MAX_OCR_PAGES = 10


@dataclass(frozen=True)
class DadosExtraidosPDF:
    """Metadados e texto completo extraídos de um PDF administrativo do Suite."""

    nup: str | None = None
    nup_digitos: str = ""
    assunto: str = ""
    interessado: str = ""
    orgao_origem: str = ""
    unidade_atual: str = ""
    nivel_acesso: str = "Normal"
    prioridade_sugerida: str = "NORMAL"
    prazo_sugerido: str = ""
    trecho_sugerido: str = ""
    situacao_suite: str = ""
    data_abertura_suite: str = ""
    texto_extraido: str = ""
    num_paginas: int = 0
    usou_ocr: bool = False
    origem_layout: str = "DESCONHECIDO"
    eh_hc: bool = False


def _detectar_habeas_corpus(assunto: str, texto_completo: str, filename: str = "") -> bool:
    """Identifica menções explícitas a Habeas Corpus no assunto, texto ou nome do arquivo."""
    if assunto and (_HC_FRASE_RE.search(assunto) or _HC_SIGLA_RE.search(assunto)):
        return True
    amostra = texto_completo[:12000] if texto_completo else ""
    if amostra and (_HC_FRASE_RE.search(amostra) or _HC_SIGLA_RE.search(amostra)):
        return True
    if filename and _HC_FILENAME_RE.search(Path(filename).stem):
        return True
    return False


def normalizar_nup(texto_ou_nome: str) -> tuple[str, str] | None:
    """Extrai e padroniza o primeiro NUP encontrado como (NNNNN.NNNNNN/AAAA-DD, 17_digitos)."""
    if not texto_ou_nome:
        return None
    m = _NUP_FORMATADO_RE.search(texto_ou_nome)
    if m:
        a, b, c, d = m.groups()
        return f"{a}.{b}/{c}-{d}", f"{a}{b}{c}{d}"
    m_dig = _NUP_DIGITOS_RE.search(texto_ou_nome)
    if m_dig:
        a, b, c, d = m_dig.groups()
        return f"{a}.{b}/{c}-{d}", f"{a}{b}{c}{d}"
    return None


def _normalizar_rotulos(texto: str) -> str:
    resultado = texto
    for pattern, repl in _KERNING_FIXES:
        resultado = pattern.sub(repl, resultado)
    return resultado


def _limpar_linha(linha: str) -> str:
    return re.sub(r"[ \t]+", " ", _normalizar_rotulos(linha)).strip()


def _mapear_prioridade(valor: str) -> str:
    norm = valor.strip().lower()
    if "urg" in norm:
        return "URGENTE"
    if "alt" in norm or "priorit" in norm:
        return "ALTA"
    return "NORMAL"


def _mapear_nivel_acesso(valor: str) -> str:
    norm = valor.strip().lower()
    if "sigil" in norm:
        return "Sigiloso"
    if "restrit" in norm:
        return "Restrito"
    if "públic" in norm or "public" in norm:
        return "Público"
    return valor.strip() or "Normal"


def _subprocess_kwargs() -> dict[str, Any]:
    """Suprime janela de console ao chamar executáveis externos no Windows."""
    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)}
    return {}


def encontrar_tesseract() -> str | None:
    """Localiza o binário do Tesseract via TESSERACT_CMD, PATH ou instalação padrão no Windows."""
    cmd_env = os.getenv("TESSERACT_CMD", "").strip().strip('"')
    if cmd_env:
        candidato_env = Path(cmd_env)
        if candidato_env.is_file():
            return str(candidato_env)
        resolvido_env = shutil.which(cmd_env)
        if resolvido_env:
            return resolvido_env

    no_path = shutil.which("tesseract")
    if no_path:
        return no_path

    if sys.platform == "win32":
        candidatos = [
            Path(os.getenv("ProgramFiles", r"C:\Program Files")) / "Tesseract-OCR" / "tesseract.exe",
            Path(os.getenv("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Tesseract-OCR" / "tesseract.exe",
        ]
        local_app = os.getenv("LOCALAPPDATA")
        if local_app:
            candidatos.append(Path(local_app) / "Programs" / "Tesseract-OCR" / "tesseract.exe")
        for candidato in candidatos:
            if candidato.is_file():
                return str(candidato)

    return None


@lru_cache(maxsize=4)
def _idioma_tesseract_disponivel(tesseract_bin: str | None = None) -> str:
    binario = tesseract_bin or encontrar_tesseract()
    if not binario:
        return "eng"
    try:
        proc = subprocess.run(
            [binario, "--list-langs"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            **_subprocess_kwargs(),
        )
        langs = {line.strip().lower() for line in proc.stdout.splitlines() if line.strip()}
        if "por" in langs:
            return "por"
    except Exception:
        logger.debug("Falha ao consultar idiomas do tesseract; usando 'eng'.")
    return "eng"


def _executar_ocr_pagina(page: fitz.Page, tesseract_bin: str, lang: str) -> str:
    pix = page.get_pixmap(dpi=200)
    png_bytes = pix.tobytes("png")
    try:
        proc = subprocess.run(
            [tesseract_bin, "stdin", "stdout", "-l", lang],
            input=png_bytes,
            capture_output=True,
            timeout=30,
            check=False,
            **_subprocess_kwargs(),
        )
        if proc.returncode == 0:
            return proc.stdout.decode("utf-8", errors="replace")
    except Exception:
        logger.warning("Erro durante execução do Tesseract OCR em página PDF.", exc_info=True)
    return ""


def _extrair_colunas_pagina(page: fitz.Page) -> tuple[list[str], list[str], list[str]]:
    """Separa as linhas da página por posição X (geral, coluna esquerda, coluna direita)."""
    width = float(page.rect.width or 595.0)
    limiar_x = width * 0.55

    itens_esq: list[tuple[float, float, str]] = []
    itens_dir: list[tuple[float, float, str]] = []

    page_dict = page.get_text("dict")
    for block in page_dict.get("blocks", []):
        if block.get("type", 0) != 0:
            continue
        for line in block.get("lines", []):
            spans_esq: list[str] = []
            spans_dir: list[str] = []
            x0_esq: float | None = None
            x0_dir: float | None = None
            y0 = float(line.get("bbox", (0, 0, 0, 0))[1])

            for span in line.get("spans", []):
                txt = span.get("text", "")
                if not txt.strip():
                    continue
                sx0 = float(span.get("bbox", (0, 0, 0, 0))[0])
                if sx0 < limiar_x:
                    if x0_esq is None:
                        x0_esq = sx0
                    spans_esq.append(txt)
                else:
                    if x0_dir is None:
                        x0_dir = sx0
                    spans_dir.append(txt)

            if spans_esq:
                linha_esq = _limpar_linha(" ".join(spans_esq))
                if linha_esq:
                    itens_esq.append((round(y0, 1), x0_esq or 0.0, linha_esq))
            if spans_dir:
                linha_dir = _limpar_linha(" ".join(spans_dir))
                if linha_dir:
                    itens_dir.append((round(y0, 1), x0_dir or limiar_x, linha_dir))

    def _agrupar(itens: list[tuple[float, float, str]]) -> list[str]:
        if not itens:
            return []
        itens.sort(key=lambda item: (item[0], item[1]))
        linhas: list[str] = []
        y_atual = itens[0][0]
        buf: list[str] = [itens[0][2]]
        for y, _, txt in itens[1:]:
            if abs(y - y_atual) <= 3.5:
                buf.append(txt)
            else:
                linhas.append(_limpar_linha(" ".join(buf)))
                y_atual = y
                buf = [txt]
        if buf:
            linhas.append(_limpar_linha(" ".join(buf)))
        return [ln for ln in linhas if ln]

    esq = _agrupar(itens_esq)
    dir_ = _agrupar(itens_dir)
    todas = _agrupar(itens_esq + itens_dir)
    return todas, esq, dir_


def _extrair_por_rotulos_sequenciais(linhas: list[str], rotulos: set[str]) -> dict[str, str]:
    """Lê pares Rótulo (linha N) -> Valor (linhas seguintes até o próximo rótulo conhecido)."""
    capturados: dict[str, list[str]] = {}
    chave_atual: str | None = None

    for linha in linhas:
        limpa = _limpar_linha(linha)
        if not limpa:
            continue
        low = limpa.lower()

        matched: str | None = None
        for rot in rotulos:
            if low == rot or low.startswith(rot + " em "):
                matched = rot
                break
        if matched is not None:
            chave_atual = matched
            capturados.setdefault(chave_atual, [])
            continue

        if low.startswith("acesse o processo") or low.startswith("https://suite"):
            chave_atual = None
            continue

        if chave_atual is not None:
            capturados[chave_atual].append(limpa)

    return {k: " ".join(v).strip() for k, v in capturados.items()}


def _eh_capa_suite(texto_pag1: str) -> bool:
    norm = _normalizar_rotulos(texto_pag1).lower()
    indicadores = (
        "sistema único integrado de tramitação eletrônica",
        "órgão/unidade de abertura",
        "nível de acesso",
        "nível de prioridade",
    )
    hits = sum(1 for ind in indicadores if ind in norm)
    return hits >= 2


def _parsear_data_br_iso(texto: str) -> str:
    if not texto:
        return ""
    m = _DATA_BR_RE.search(texto)
    if not m:
        return ""
    dd, mm, yyyy = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        return date(yyyy, mm, dd).isoformat()
    except ValueError:
        return ""


def _limitar_trecho(texto: str, max_chars: int = 220) -> str:
    limpo = re.sub(r"\s+", " ", texto).strip()
    if len(limpo) <= max_chars:
        return limpo
    corte = limpo[:max_chars].rsplit(" ", 1)[0].strip()
    return (corte or limpo[:max_chars]).rstrip(",.;:") + "..."


def _extrair_trecho_sugerido(textos_paginas: list[str], origem_layout: str) -> str:
    """Extrai um parágrafo/frase relevante inicial do documento para ajudar a triagem."""
    if not textos_paginas:
        return ""
    alvo_paginas = textos_paginas[1:5] if origem_layout == "CAPA_SUITE" and len(textos_paginas) > 1 else textos_paginas[:4]
    texto_alvo = "\n".join(alvo_paginas)

    # 1. Prioriza frases clássicas de despacho ('Trata-se de ...')
    m_trata = re.search(r"(Trata-se\s+de\s+[^\n]+(?:\n(?!\s*\n)[^\n]+){0,3})", texto_alvo, re.IGNORECASE)
    if m_trata:
        return _limitar_trecho(m_trata.group(1))

    # 2. Procura linhas indicativas de requerimento / objeto
    for linha in texto_alvo.splitlines():
        limpa = _limpar_linha(linha)
        low = limpa.lower()
        if any(low.startswith(p) for p in ("requerimento -", "objeto:", "solicitação:", "solicitacao:", "referência:")):
            return _limitar_trecho(limpa)

    # 3. Primeiro parágrafo substancial que não seja cabeçalho/rodapé padrão
    ignorar_prefixos = (
        "nup ",
        "p.",
        "folha de ",
        "termo de encaminhamento",
        "pcce - polícia",
        "polícia civil",
        "ceará",
        "governo do estado",
        "rua do rosário",
        "fone:",
        "documento assinado",
        "a autenticidade",
        "https://",
        "interessado:",
        "assunto:",
        "de:",
        "para:",
        "data:",
        "outlook",
    )
    blocos = re.split(r"\n\s*\n", texto_alvo)
    for bloco in blocos:
        limpo = re.sub(r"\s+", " ", bloco).strip()
        low = limpo.lower()
        if len(limpo) < 35:
            continue
        if any(low.startswith(pref) for pref in ignorar_prefixos):
            continue
        return _limitar_trecho(limpo)

    return ""


def _parsear_capa_suite(todas: list[str], esq: list[str], dir_: list[str]) -> DadosExtraidosPDF:
    rotulos_esq = {
        "assunto",
        "órgão/unidade de abertura",
        "interessado",
        "situação atual",
        "unidade atual",
    }
    rotulos_dir = {
        "nível de acesso",
        "referência legal",
        "nível de prioridade",
        "prazo",
    }

    mapa_esq = _extrair_por_rotulos_sequenciais(esq, rotulos_esq)
    mapa_dir = _extrair_por_rotulos_sequenciais(dir_, rotulos_dir)

    nup_fmt: str | None = None
    nup_dig = ""
    data_abertura = ""
    for linha in todas[:10]:
        if nup_fmt is None:
            res_nup = normalizar_nup(linha)
            if res_nup:
                nup_fmt, nup_dig = res_nup
        if not data_abertura:
            m_dt = _DATA_HORA_SUITE_RE.search(linha)
            if m_dt:
                data_abertura = m_dt.group(0).strip()

    assunto = mapa_esq.get("assunto", "")
    orgao_origem = mapa_esq.get("órgão/unidade de abertura", "")
    interessado = mapa_esq.get("interessado", "")
    situacao_suite = mapa_esq.get("situação atual", "")
    unidade_atual = mapa_esq.get("unidade atual", "")

    nivel_acesso = _mapear_nivel_acesso(mapa_dir.get("nível de acesso", "Normal"))
    prioridade = _mapear_prioridade(mapa_dir.get("nível de prioridade", "Normal"))
    prazo_sugerido = _parsear_data_br_iso(mapa_dir.get("prazo", ""))

    return DadosExtraidosPDF(
        nup=nup_fmt,
        nup_digitos=nup_dig,
        assunto=assunto,
        interessado=interessado,
        orgao_origem=orgao_origem,
        unidade_atual=unidade_atual,
        nivel_acesso=nivel_acesso,
        prioridade_sugerida=prioridade,
        prazo_sugerido=prazo_sugerido,
        situacao_suite=situacao_suite,
        data_abertura_suite=data_abertura,
        origem_layout="CAPA_SUITE",
    )


def _parsear_despacho_ou_texto(linhas: list[str], texto_completo: str) -> DadosExtraidosPDF:
    """Fallback para PDFs sem capa do Suite (Folha de Informação e Despacho / Termo / genérico)."""
    texto_norm = _normalizar_rotulos(texto_completo)
    linhas_norm = [_limpar_linha(l) for l in linhas if _limpar_linha(l)]

    def _buscar_campo(prefixos: tuple[str, ...]) -> str:
        for idx, ln in enumerate(linhas_norm):
            low = ln.lower()
            for pref in prefixos:
                if low.startswith(pref):
                    valor = ln[len(pref) :].strip(" :")
                    if valor:
                        return valor
                    if idx + 1 < len(linhas_norm):
                        return linhas_norm[idx + 1]
        return ""

    interessado = _buscar_campo(("interessado:", "requerente:"))
    assunto = _buscar_campo(("assunto:",))
    orgao_origem = _buscar_campo(("de:", "origem:"))
    unidade_atual = _buscar_campo(("para:", "destino:"))
    data_doc = _buscar_campo(("data:",))
    prazo_br = _buscar_campo(("prazo:",))
    prazo_sugerido = _parsear_data_br_iso(prazo_br)
    if not prazo_sugerido:
        m_pr = _PRAZO_TEXTO_RE.search(texto_norm)
        if m_pr:
            prazo_sugerido = _parsear_data_br_iso(m_pr.group(1))

    nup_encontrado: tuple[str, str] | None = None
    for ln in linhas_norm[:15]:
        if "nup" in ln.lower() or _NUP_FORMATADO_RE.search(ln):
            if "ref." in ln.lower():
                continue
            nup_encontrado = normalizar_nup(ln)
            if nup_encontrado:
                break
    if nup_encontrado is None:
        nup_encontrado = normalizar_nup(texto_norm)

    nup_fmt, nup_dig = nup_encontrado if nup_encontrado else (None, "")
    layout = (
        "DESPACHO_SUITE"
        if any(tag in texto_norm.upper() for tag in ("FOLHA DE INFORMAÇÃO", "TERMO DE ENCAMINHAMENTO"))
        else "GENERICO"
    )

    return DadosExtraidosPDF(
        nup=nup_fmt,
        nup_digitos=nup_dig,
        assunto=assunto,
        interessado=interessado,
        orgao_origem=orgao_origem,
        unidade_atual=unidade_atual,
        nivel_acesso="Normal",
        prioridade_sugerida="NORMAL",
        prazo_sugerido=prazo_sugerido,
        situacao_suite="",
        data_abertura_suite=data_doc,
        origem_layout=layout,
    )


def extrair_dados_pdf_suite(pdf_bytes: bytes, filename: str = "") -> DadosExtraidosPDF:
    """Extrai metadados estruturados e texto completo (com fallback OCR) de PDF do Suite."""
    if not pdf_bytes or not pdf_bytes.lstrip().startswith(b"%PDF-"):
        raise ValueError("Arquivo inválido: cabeçalho %PDF- não encontrado.")

    doc = fitz.open(stream=pdf_bytes, filetype="pdf")
    try:
        num_paginas = len(doc)
        if num_paginas == 0:
            raise ValueError("O arquivo PDF não possui páginas.")

        textos_paginas = [_normalizar_rotulos(page.get_text("text")) for page in doc]
        amostra_inicial = "".join(textos_paginas[:3])
        amostra_util = re.sub(r"\s+", "", amostra_inicial)

        usou_ocr = False
        if len(amostra_util) < 40:
            tesseract_bin = encontrar_tesseract()
            if tesseract_bin:
                lang = _idioma_tesseract_disponivel(tesseract_bin)
                ocr_pages: list[str] = []
                for idx in range(min(num_paginas, _MAX_OCR_PAGES)):
                    ocr_txt = _executar_ocr_pagina(doc[idx], tesseract_bin, lang)
                    if ocr_txt.strip():
                        ocr_pages.append(_normalizar_rotulos(ocr_txt))
                if ocr_pages:
                    usou_ocr = True
                    for idx, txt_ocr in enumerate(ocr_pages):
                        textos_paginas[idx] = txt_ocr

        texto_completo = "\n\n".join(t.strip() for t in textos_paginas if t.strip())
        pag1 = doc[0]
        texto_pag1 = textos_paginas[0]

        if not usou_ocr and _eh_capa_suite(texto_pag1):
            todas, esq, dir_ = _extrair_colunas_pagina(pag1)
            parcial = _parsear_capa_suite(todas, esq, dir_)
        elif usou_ocr and _eh_capa_suite(texto_pag1):
            linhas_ocr = [l for l in texto_pag1.splitlines() if l.strip()]
            parcial = _parsear_capa_suite(linhas_ocr, linhas_ocr, linhas_ocr)
        else:
            if not usou_ocr:
                todas, esq, dir_ = _extrair_colunas_pagina(pag1)
                linhas_base = esq + dir_
            else:
                linhas_base = [l for l in texto_pag1.splitlines() if l.strip()]
            parcial = _parsear_despacho_ou_texto(linhas_base, texto_completo)

        nup_fmt = parcial.nup
        nup_dig = parcial.nup_digitos

        # Se o NUP não estava na capa/página 1, busca no cabeçalho das páginas seguintes (ex: "NUP ... p.002")
        if nup_fmt is None:
            for pag_txt in textos_paginas[1:]:
                for linha in pag_txt.splitlines()[:4]:
                    if "ref." in linha.lower():
                        continue
                    res = normalizar_nup(linha)
                    if res:
                        nup_fmt, nup_dig = res
                        break
                if nup_fmt:
                    break

        # Último recurso: extrair dos 17 dígitos do nome do arquivo (padrão de download do Suite)
        if nup_fmt is None and filename:
            res_nome = normalizar_nup(filename)
            if res_nome:
                nup_fmt, nup_dig = res_nome

        prazo_sugerido = parcial.prazo_sugerido
        if not prazo_sugerido:
            m_prazo_txt = _PRAZO_TEXTO_RE.search(texto_completo[:4000])
            if m_prazo_txt:
                prazo_sugerido = _parsear_data_br_iso(m_prazo_txt.group(1))
        trecho_sugerido = _extrair_trecho_sugerido(textos_paginas, parcial.origem_layout)
        eh_hc = _detectar_habeas_corpus(parcial.assunto, texto_completo, filename)
        prioridade_sugerida = "URGENTE" if eh_hc else parcial.prioridade_sugerida

        return DadosExtraidosPDF(
            nup=nup_fmt,
            nup_digitos=nup_dig,
            assunto=parcial.assunto,
            interessado=parcial.interessado,
            orgao_origem=parcial.orgao_origem,
            unidade_atual=parcial.unidade_atual,
            nivel_acesso=parcial.nivel_acesso,
            prioridade_sugerida=prioridade_sugerida,
            prazo_sugerido=prazo_sugerido,
            trecho_sugerido=trecho_sugerido,
            situacao_suite=parcial.situacao_suite,
            data_abertura_suite=parcial.data_abertura_suite,
            texto_extraido=texto_completo,
            num_paginas=num_paginas,
            usou_ocr=usou_ocr,
            origem_layout=parcial.origem_layout,
            eh_hc=eh_hc,
        )
    finally:
        doc.close()
