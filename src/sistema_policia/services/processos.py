from __future__ import annotations

import hashlib
import html
import json
import re
import secrets
import shutil
import sqlite3
import unicodedata
from datetime import timedelta
from pathlib import Path

from sistema_policia.config import Settings
from sistema_policia.db import (
    agora_iso,
    agora_local,
    hoje_iso,
    parse_data_entrada,
    sanitize_fts_query,
    sync_processo_fts,
)
from sistema_policia.parser_suite import (
    _normalizar_sem_acento,
    extrair_dados_pdf_suite,
    normalizar_nup,
)
from sistema_policia.services.alertas import limpar_alertas_processo_concluido
from sistema_policia.services.despachos import (
    fechar_despachos_abertos_do_processo,
    listar_despachos_processo,
    obter_despacho_ativo_processo,
)
from sistema_policia.services.etiquetas import (
    definir_etiquetas_processo,
    mapa_etiquetas_por_processos,
    obter_etiquetas_processo,
)
from sistema_policia.services.notificacoes import NotificationBroker, criar_notificacao

PRIORIDADES = ("NORMAL", "ALTA", "URGENTE")
STATUS_LISTA = (
    "AGUARDANDO_DISTRIBUICAO",
    "NA_FILA",
    "EM_ANALISE",
    "AGUARDANDO_RETORNO",
    "CONCLUIDO",
)
STATUS_ANALISTA = ("NA_FILA", "EM_ANALISE", "AGUARDANDO_RETORNO", "CONCLUIDO")

STATUS_LABELS = {
    "AGUARDANDO_DISTRIBUICAO": "Aguardando Distribuição",
    "NA_FILA": "Na Fila",
    "EM_ANALISE": "Em Análise",
    "AGUARDANDO_RETORNO": "Aguardando Retorno",
    "CONCLUIDO": "Concluído",
}

PRIORIDADE_LABELS = {
    "NORMAL": "Normal",
    "ALTA": "Alta",
    "URGENTE": "Urgente",
}

ORIGEM_TIPOS = ("INTERNA", "EXTERNA")
ORIGEM_TIPO_LABELS = {
    "INTERNA": "Interna",
    "EXTERNA": "Externa",
}


def _normalizar_origem_tipo(valor: str | None) -> str:
    val = (valor or "").strip().upper()
    if not val:
        return ""
    if val not in ORIGEM_TIPOS:
        raise ValueError("Tipo de demanda inválido (use Interna ou Externa).")
    return val


def _parse_bool_flag(valor: object, default: bool = False) -> bool:
    if valor is None or valor == "":
        return default
    if isinstance(valor, bool):
        return valor
    txt = str(valor).strip().lower()
    if txt in ("1", "true", "sim", "on", "yes"):
        return True
    if txt in ("0", "false", "nao", "não", "off", "no"):
        return False
    return default


def _resolver_origem_setor(
    conn: sqlite3.Connection, setor_id_raw: object
) -> tuple[int | None, str]:
    if setor_id_raw in (None, "", 0, "0"):
        return None, ""
    try:
        setor_id = int(setor_id_raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("Setor de origem inválido.") from exc
    if setor_id <= 0:
        return None, ""
    row = conn.execute(
        "SELECT id, nome FROM setores_destino WHERE id = ?",
        (setor_id,),
    ).fetchone()
    if row is None:
        raise ValueError("Setor de origem não encontrado.")
    return int(row["id"]), str(row["nome"])


_SETOR_STOPWORDS = frozenset(
    {
        "setor",
        "policia",
        "civil",
        "ceara",
        "estado",
        "geral",
        "divisao",
        "nucleo",
        "coordenadoria",
        "departamento",
        "gabinete",
        "secretaria",
        "orgao",
        "unidade",
        "para",
        "pela",
        "pelo",
    }
)


def _contem_termo_limite(texto_norm: str, termo_norm: str) -> bool:
    if not texto_norm or not termo_norm:
        return False
    return bool(re.search(r"(?<![a-z0-9])" + re.escape(termo_norm) + r"(?![a-z0-9])", texto_norm))


def _tokens_distintivos(texto_norm: str, *, min_len: int = 4, stopwords: frozenset[str] = _SETOR_STOPWORDS) -> list[str]:
    return [t for t in re.findall(r"[a-z0-9]+", texto_norm) if len(t) >= min_len and t not in stopwords]


def sugerir_origem_setor(
    conn: sqlite3.Connection,
    *,
    orgao_origem: str = "",
    interessado: str = "",
    texto_extraido: str = "",
) -> int | None:
    """Sugere automaticamente o ID do setor cadastrado que melhor corresponde à origem do PDF."""
    setores = conn.execute(
        "SELECT id, nome, sigla FROM setores_destino WHERE ativo = 1 ORDER BY ordem ASC, nome ASC"
    ).fetchall()
    if not setores:
        return None

    orgao_norm = _normalizar_sem_acento(orgao_origem)
    inter_norm = _normalizar_sem_acento(interessado)
    amostra = texto_extraido[:2000] if texto_extraido else ""
    amostra_norm = _normalizar_sem_acento(amostra[:1500])

    trechos_de: list[str] = []
    for m_de in re.finditer(r"(?:^|\n)\s*De\s*:\s*([^\n]{2,120})", amostra, re.IGNORECASE):
        trechos_de.append(m_de.group(1))
    for m_ori in re.finditer(r"\boriund[oa]\s+d[aeo]\s+([^\n,.;]{2,80})", amostra, re.IGNORECASE):
        trechos_de.append(m_ori.group(1))
    trechos_de_norm = _normalizar_sem_acento(" ".join(trechos_de))

    melhor_id: int | None = None
    melhor_chave: tuple[int, int] = (0, 0)

    for s in setores:
        nome_norm = _normalizar_sem_acento(str(s["nome"] or ""))
        sigla_norm = _normalizar_sem_acento(str(s["sigla"] or ""))
        score = 0

        if len(nome_norm) >= 3 and _contem_termo_limite(orgao_norm, nome_norm):
            score += 100
        elif len(sigla_norm) >= 2 and _contem_termo_limite(orgao_norm, sigla_norm):
            score += 90

        if (len(nome_norm) >= 3 and (_contem_termo_limite(inter_norm, nome_norm) or _contem_termo_limite(trechos_de_norm, nome_norm))) or (
            len(sigla_norm) >= 2 and (_contem_termo_limite(inter_norm, sigla_norm) or _contem_termo_limite(trechos_de_norm, sigla_norm))
        ):
            score += 70

        tokens_nome = _tokens_distintivos(nome_norm, min_len=4, stopwords=_SETOR_STOPWORDS)
        if tokens_nome and orgao_norm and all(_contem_termo_limite(orgao_norm, tk) for tk in tokens_nome):
            score += 60

        if (len(nome_norm) >= 3 and _contem_termo_limite(amostra_norm, nome_norm)) or (
            len(sigla_norm) >= 2 and _contem_termo_limite(amostra_norm, sigla_norm)
        ):
            score += 45

        if score >= 45:
            chave = (score, len(nome_norm) + len(sigla_norm))
            if chave > melhor_chave:
                melhor_chave = chave
                melhor_id = int(s["id"])

    return melhor_id


_ETIQUETA_STOPWORDS = frozenset({"para", "com", "sem", "dos", "das", "por", "nao"})
_DOMINIO_ETIQUETAS: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (
        ("judicial", "mp"),
        ("judicial", "ministerio publico", "habeas corpus", "citacao", "intimacao", "vara", "juizado", "mandado", "tjce", "poder judiciario", "mpce"),
    ),
    (
        ("pessoal", "remocao", "designacao", "lotacao"),
        ("pessoal", "remocao", "designacao", "lotacao", "exoneracao", "nomeacao", "posse", "servidor", "movimentacao"),
    ),
    (
        ("readaptacao", "saude"),
        ("readaptacao", "saude", "laudo medico", "laudo pericial", "issec", "dipem", "pericia medica", "atestado", "junta medica"),
    ),
    (
        ("ferias", "licenca"),
        ("ferias", "licenca", "afastamento", "abono"),
    ),
    (
        ("contrato", "licitacao"),
        ("contrato", "licitacao", "pregao", "aditivo", "convenio", "gestao contratual", "dispensa de licitacao"),
    ),
    (
        ("corregedoria", "pad"),
        ("corregedoria", "pad", "sindicancia", "disciplinar", "cgd", "processo administrativo disciplinar"),
    ),
]


def sugerir_etiquetas_para_pdf(
    conn: sqlite3.Connection,
    *,
    assunto: str = "",
    interessado: str = "",
    trecho: str = "",
    texto_extraido: str = "",
    eh_hc: bool = False,
    origem_tipo: str = "",
) -> list[int]:
    """Sugere até 3 etiquetas personalizadas/padrão relevantes para o documento, sem incluir 'Outros'."""
    etiquetas = conn.execute(
        """
        SELECT id, nome
        FROM etiquetas
        WHERE ativo = 1 AND sistema = 0 AND lower(nome) != 'outros'
        ORDER BY ordem ASC, nome ASC
        """
    ).fetchall()
    if not etiquetas:
        return []

    assunto_norm = _normalizar_sem_acento(assunto)
    inter_trecho_norm = _normalizar_sem_acento(f"{interessado} {trecho}")
    corpo_norm = _normalizar_sem_acento(texto_extraido[:6000] if texto_extraido else "")

    pontuadas: list[tuple[int, int]] = []
    for idx, et in enumerate(etiquetas):
        et_id = int(et["id"])
        nome_norm = _normalizar_sem_acento(str(et["nome"] or ""))
        tokens = _tokens_distintivos(nome_norm, min_len=3, stopwords=_ETIQUETA_STOPWORDS)
        score = 0

        for texto_parte, peso in ((assunto_norm, 3), (inter_trecho_norm, 2), (corpo_norm, 1)):
            if not texto_parte:
                continue
            if nome_norm and _contem_termo_limite(texto_parte, nome_norm):
                score += 4 * peso
            for tk in tokens:
                if _contem_termo_limite(texto_parte, tk):
                    score += 2 * peso

        for gatilhos_nome, sinonimos in _DOMINIO_ETIQUETAS:
            if any(_contem_termo_limite(nome_norm, g) for g in gatilhos_nome):
                for texto_parte, peso in ((assunto_norm, 3), (inter_trecho_norm, 2), (corpo_norm, 1)):
                    if texto_parte and any(_contem_termo_limite(texto_parte, sin) for sin in sinonimos):
                        score += 2 * peso

        if eh_hc and (_contem_termo_limite(nome_norm, "judicial") or _contem_termo_limite(nome_norm, "mp")):
            score += 10

        if _contem_termo_limite(nome_norm, "oficio") and _contem_termo_limite(nome_norm, "externo"):
            if _contem_termo_limite(assunto_norm, "oficio externo") or _contem_termo_limite(inter_trecho_norm, "oficio externo") or (
                origem_tipo == "EXTERNA"
                and (_contem_termo_limite(assunto_norm, "oficio") or _contem_termo_limite(inter_trecho_norm, "oficio"))
            ):
                score += 6

        if score > 0:
            pontuadas.append((-score, idx, et_id))

    pontuadas.sort()
    return [item[2] for item in pontuadas[:3]]


def _registrar_historico_responsavel(
    conn: sqlite3.Connection,
    processo_id: int,
    *,
    responsavel_id: int | None,
    responsavel_nome: str,
    atribuido_por_id: int | None = None,
    motivo: str = "",
    criado_em: str | None = None,
) -> None:
    if responsavel_id is None or not responsavel_nome.strip():
        return
    ultimo = conn.execute(
        """
        SELECT responsavel_id
        FROM processo_responsaveis_historico
        WHERE processo_id = ?
        ORDER BY id DESC
        LIMIT 1
        """,
        (processo_id,),
    ).fetchone()
    if (
        ultimo is not None
        and ultimo["responsavel_id"] is not None
        and int(ultimo["responsavel_id"]) == int(responsavel_id)
    ):
        return

    ator_nome = ""
    if atribuido_por_id is not None:
        u_ator = conn.execute(
            "SELECT nome_completo FROM usuarios WHERE id = ?",
            (int(atribuido_por_id),),
        ).fetchone()
        if u_ator is not None:
            ator_nome = str(u_ator["nome_completo"] or "")

    conn.execute(
        """
        INSERT INTO processo_responsaveis_historico (
            processo_id, responsavel_id, responsavel_nome,
            atribuido_por_id, atribuido_por_nome, motivo, criado_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            processo_id,
            int(responsavel_id),
            responsavel_nome.strip(),
            int(atribuido_por_id) if atribuido_por_id is not None else None,
            ator_nome,
            (motivo or "").strip(),
            criado_em or agora_iso(),
        ),
    )


def _sanitizar_nome_arquivo(filename: str) -> str:
    base = Path(filename or "processo.pdf").name
    limpo = re.sub(r"[^A-Za-z0-9._-]+", "_", base).strip("._")
    if not limpo:
        limpo = "processo"
    if not limpo.lower().endswith(".pdf"):
        limpo += ".pdf"
    return limpo[:120]


def _validar_prazo(prazo: str | None) -> str | None:
    return parse_data_entrada(prazo)


def registrar_auditoria(
    conn: sqlite3.Connection,
    processo_id: int | None,
    usuario_id: int | None,
    acao: str,
    resumo: str,
    detalhes: dict | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO auditoria (processo_id, usuario_id, acao, resumo, detalhes_json, criado_em)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            processo_id,
            usuario_id,
            acao,
            resumo,
            json.dumps(detalhes or {}, ensure_ascii=False),
            agora_iso(),
        ),
    )


def _salvar_pdf_disco(
    settings: Settings, processo_id: int, versao: int, nome_original: str, pdf_bytes: bytes
) -> str:
    pasta = settings.pdfs_dir / f"proc_{processo_id}"
    pasta.mkdir(parents=True, exist_ok=True)
    nome_seguro = _sanitizar_nome_arquivo(nome_original)
    destino = pasta / f"v{versao:03d}_{nome_seguro}"
    destino.write_bytes(pdf_bytes)
    return destino.relative_to(settings.pdfs_dir).as_posix()


def _resolver_caminho_arquivo_salvo(settings: Settings, caminho_relativo: str) -> Path | None:
    rel_posix = Path(caminho_relativo).as_posix()
    if rel_posix.startswith("concluidos/"):
        base = settings.concluidos_dir.resolve()
        sub = rel_posix[len("concluidos/") :]
    else:
        base = settings.pdfs_dir.resolve()
        sub = caminho_relativo
    alvo = (base / sub).resolve()
    if not alvo.is_relative_to(base):
        return None
    return alvo


def _limpar_pdfs_antigos_disco(
    settings: Settings,
    processo_id: int,
    *,
    manter_caminho: Path | None = None,
) -> None:
    manter_res = manter_caminho.resolve() if manter_caminho is not None else None
    base_pdfs = settings.pdfs_dir.resolve()
    pasta_pdfs = (base_pdfs / f"proc_{processo_id}").resolve()
    if pasta_pdfs.is_relative_to(base_pdfs) and pasta_pdfs.exists():
        for arq in list(pasta_pdfs.iterdir()):
            if manter_res is not None and arq.resolve() == manter_res:
                continue
            if arq.is_dir():
                shutil.rmtree(arq, ignore_errors=True)
            else:
                arq.unlink(missing_ok=True)

    base_conc = settings.concluidos_dir.resolve()
    pasta_conc = (base_conc / f"proc_{processo_id}").resolve()
    if pasta_conc.is_relative_to(base_conc) and pasta_conc.exists():
        shutil.rmtree(pasta_conc, ignore_errors=True)


def _mover_pdfs_processo(
    conn: sqlite3.Connection,
    settings: Settings,
    processo_id: int,
    *,
    para_concluidos: bool,
) -> None:
    settings.ensure_dirs()
    origem_base = (settings.pdfs_dir if para_concluidos else settings.concluidos_dir).resolve()
    destino_base = (settings.concluidos_dir if para_concluidos else settings.pdfs_dir).resolve()
    pasta_origem = (origem_base / f"proc_{processo_id}").resolve()
    pasta_destino = (destino_base / f"proc_{processo_id}").resolve()

    if (
        pasta_origem.is_relative_to(origem_base)
        and pasta_destino.is_relative_to(destino_base)
        and pasta_origem.exists()
    ):
        if not pasta_destino.exists():
            shutil.move(str(pasta_origem), str(pasta_destino))
        else:
            for item in pasta_origem.iterdir():
                shutil.move(str(item), str(pasta_destino / item.name))
            pasta_origem.rmdir()

    arqs = conn.execute(
        "SELECT id, caminho_relativo FROM processo_arquivos WHERE processo_id = ?",
        (processo_id,),
    ).fetchall()
    for r in arqs:
        rel_posix = Path(str(r["caminho_relativo"])).as_posix().lstrip("/")
        if rel_posix.startswith("concluidos/"):
            rel_limpo = rel_posix[len("concluidos/") :]
        else:
            rel_limpo = rel_posix
        novo_rel = f"concluidos/{rel_limpo}" if para_concluidos else rel_limpo
        if novo_rel != r["caminho_relativo"]:
            conn.execute(
                "UPDATE processo_arquivos SET caminho_relativo = ? WHERE id = ?",
                (novo_rel, int(r["id"])),
            )


def _validar_analista_destino(conn: sqlite3.Connection, responsavel_id: int) -> dict:
    row = conn.execute(
        """
        SELECT id, username, nome_completo, email, papel, disponibilidade, ativo
        FROM usuarios WHERE id = ?
        """,
        (responsavel_id,),
    ).fetchone()
    if row is None or not row["ativo"]:
        raise ValueError("Responsável não encontrado ou inativo.")
    if row["papel"] not in ("ANALISTA", "ADMIN"):
        raise ValueError("Somente usuários Analista ou Administrador podem receber processos.")
    return dict(row)


def _aplicar_atualizacao_processo_existente(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    existente: sqlite3.Row,
    pdf_bytes: bytes,
    nome_arquivo: str,
    sha256_hex: str,
    usuario_id: int,
    dados_extraidos: dict,
    dados_manuais: dict,
    broker: NotificationBroker | None = None,
) -> dict:
    processo_id = int(existente["id"])
    nup = str(existente["nup"])
    assunto = str(existente["assunto"] or dados_extraidos.get("assunto") or "")
    resumo_manual = (dados_manuais.get("resumo_gabinete") or "").strip()
    resumo_efetivo = resumo_manual or (existente["resumo_gabinete"] or "").strip()

    resp_id_raw = dados_manuais.get("responsavel_id")
    responsavel_manual_id: int | None = (
        int(resp_id_raw) if resp_id_raw not in (None, "", 0, "0") else None
    )
    analista_manual = (
        _validar_analista_destino(conn, responsavel_manual_id)
        if responsavel_manual_id
        else None
    )
    if responsavel_manual_id and len(resumo_efetivo) < 3:
        raise ValueError(
            "É obrigatório preencher o Resumo / Descrição do Gabinete antes de distribuir o processo."
        )

    prioridade_raw = (
        dados_manuais.get("prioridade") or dados_extraidos.get("prioridade_sugerida") or "NORMAL"
    ).strip().upper()
    prioridade = prioridade_raw if prioridade_raw in PRIORIDADES else "NORMAL"

    if dados_manuais.get("atualizar_hc") == "1" and str(dados_manuais.get("eh_hc") or "").strip().lower() in ("0", "false"):
        novo_eh_hc = 0
    else:
        novo_eh_hc = (
            1
            if (
                int(existente["eh_hc"] or 0) == 1
                or bool(dados_extraidos.get("eh_hc"))
                or _parse_bool_flag(dados_manuais.get("eh_hc"), False)
            )
            else 0
        )
    if novo_eh_hc == 1:
        prioridade = "URGENTE"

    origem_manual = _normalizar_origem_tipo(dados_manuais.get("origem_tipo"))
    nova_origem_tipo = origem_manual or str(existente["origem_tipo"] or "")

    origem_setor_raw = dados_manuais.get("origem_setor_id")
    if origem_setor_raw not in (None, "", 0, "0"):
        novo_origem_setor_id, novo_origem_setor_nome = _resolver_origem_setor(conn, origem_setor_raw)
    else:
        novo_origem_setor_id = existente["origem_setor_id"]
        novo_origem_setor_nome = str(existente["origem_setor_nome"] or "")

    prazo_manual = _validar_prazo(dados_manuais.get("prazo"))
    prazo_final = prazo_manual or existente["prazo"] or (dados_extraidos.get("prazo_sugerido") or None)
    observacao = (dados_manuais.get("observacao") or "").strip()

    etiqueta_ids_raw = dados_manuais.get("etiqueta_ids")
    etiqueta_ids: list[int] | None = (
        [int(eid) for eid in etiqueta_ids_raw if str(eid).isdigit()]
        if isinstance(etiqueta_ids_raw, (list, tuple)) and len(etiqueta_ids_raw) > 0
        else None
    )
    etiqueta_outros_texto = (dados_manuais.get("etiqueta_outros_texto") or "").strip()

    agora = agora_iso()
    max_versao = int(
        conn.execute(
            "SELECT COALESCE(MAX(versao), 0) FROM processo_arquivos WHERE processo_id = ?",
            (processo_id,),
        ).fetchone()[0]
    )
    versao = max(max_versao, int(existente["qtd_entradas"] or 0)) + 1
    num_paginas = int(dados_extraidos.get("num_paginas") or 1)
    usou_ocr = bool(dados_extraidos.get("usou_ocr"))
    texto_ext = str(dados_extraidos.get("texto_extraido") or "")
    unidade_atual = str(dados_extraidos.get("unidade_atual") or "").strip()
    trecho_sug = str(dados_extraidos.get("trecho_sugerido") or "")

    caminho_rel = _salvar_pdf_disco(settings, processo_id, versao, nome_arquivo, pdf_bytes)
    conn.execute("DELETE FROM processo_arquivos WHERE processo_id = ?", (processo_id,))
    conn.execute(
        """
        INSERT INTO processo_arquivos (
            processo_id, versao, nome_original, caminho_relativo, sha256,
            tamanho_bytes, num_paginas, usou_ocr, enviado_por_id, criado_em
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            processo_id,
            versao,
            Path(nome_arquivo or "processo.pdf").name,
            caminho_rel,
            sha256_hex,
            len(pdf_bytes),
            num_paginas,
            1 if usou_ocr else 0,
            usuario_id,
            agora,
        ),
    )

    novo_texto = (
        texto_ext
        if len(texto_ext) >= len(existente["texto_extraido"]) * 0.5
        else f"{existente['texto_extraido']}\n\n--- Atualização v{versao} ---\n{texto_ext}".strip()
    )
    nova_qtd = int(existente["qtd_entradas"]) + 1
    novo_trecho = trecho_sug or existente["trecho_sugerido"]

    # Decide destino inteligente:
    # - se houve escolha manual de responsável -> vai para a fila desse analista;
    # - se já está aberto com algum analista -> mantém com ele e apenas notifica;
    # - se estava concluído ou aguardando distribuição -> vai para triagem como retorno.
    em_andamento_com_analista = (
        existente["status"] in ("NA_FILA", "EM_ANALISE", "AGUARDANDO_RETORNO")
        and existente["responsavel_id"] is not None
    )
    retornando_despacho = existente["status"] == "AGUARDANDO_RETORNO"

    if responsavel_manual_id and analista_manual:
        fechar_despachos_abertos_do_processo(
            conn,
            processo_id,
            usuario_id,
            "Retorno registrado com PDF atualizado e redistribuição",
        )
        novo_resp: int | None = responsavel_manual_id
        novo_status = "NA_FILA"
        novo_ultimo = responsavel_manual_id
        foi_retorno_flag = 1
        acao_aud = "RETORNO_NUP"
        resumo_aud = f"Retorno do NUP {nup} ({nova_qtd}ª entrada, PDF v{versao}) direcionado para {analista_manual['nome_completo']}."
        notif_tipo = "PROCESSO_RETORNO"
        notif_titulo = f"Retorno de processo: {nup}"
        notif_msg = f"O processo {nup} ({resumo_efetivo or assunto}) retornou ao gabinete e foi direcionado à sua fila."
        notif_dest: int | None = novo_resp
    elif em_andamento_com_analista:
        novo_resp = int(existente["responsavel_id"])
        novo_ultimo = existente["ultimo_responsavel_id"] or novo_resp
        if retornando_despacho:
            fechar_despachos_abertos_do_processo(
                conn,
                processo_id,
                usuario_id,
                f"Retorno automático ao anexar PDF atualizado (v{versao})",
            )
            novo_status = "EM_ANALISE"
            foi_retorno_flag = 1
            acao_aud = "RETORNO_DESPACHO_PDF"
            resumo_aud = (
                f"Retorno do despacho com PDF atualizado para v{versao} ({num_paginas} pág.); "
                "processo reaberto em análise mantendo o mesmo responsável."
            )
            notif_tipo = "RETORNO_DESPACHO"
            notif_titulo = f"Retorno de processo despachado: {nup}"
            notif_msg = (
                f"Nova versão (v{versao}) anexada ao processo {nup} ({resumo_efetivo or assunto}); "
                "status alterado para Em Análise."
            )
            notif_dest = novo_resp
        else:
            novo_status = str(existente["status"])
            foi_retorno_flag = int(existente["foi_retorno"])
            acao_aud = "ATUALIZACAO_PDF"
            resumo_aud = f"PDF atualizado para v{versao} ({num_paginas} pág.) mantendo com o responsável atual."
            notif_tipo = "PDF_ATUALIZADO"
            notif_titulo = f"PDF atualizado: {nup}"
            notif_msg = f"Nova versão (v{versao}) anexada ao processo {nup} ({resumo_efetivo or assunto})."
            notif_dest = novo_resp
    else:
        fechar_despachos_abertos_do_processo(
            conn,
            processo_id,
            usuario_id,
            f"Retorno automático com PDF atualizado (v{versao})",
        )
        novo_resp = None
        novo_status = "AGUARDANDO_DISTRIBUICAO"
        novo_ultimo = existente["responsavel_id"] or existente["ultimo_responsavel_id"]
        foi_retorno_flag = 1
        acao_aud = "RETORNO_NUP"
        resumo_aud = f"Retorno do NUP {nup} ({nova_qtd}ª entrada, PDF v{versao})."
        notif_tipo = ""
        notif_titulo = ""
        notif_msg = ""
        notif_dest = None

    if observacao:
        resumo_aud += f" Obs.: {observacao}"

    conn.execute(
        """
        UPDATE processos SET
            resumo_gabinete = ?,
            trecho_sugerido = ?,
            unidade_atual = COALESCE(NULLIF(?, ''), unidade_atual),
            prioridade = CASE WHEN ? = 1 THEN 'URGENTE' WHEN ? != 'NORMAL' THEN ? ELSE prioridade END,
            eh_hc = ?,
            origem_tipo = ?,
            origem_setor_id = ?,
            origem_setor_nome = ?,
            prazo = ?,
            observacao_atual = CASE WHEN ? != '' THEN ? ELSE observacao_atual END,
            status = ?,
            responsavel_id = ?,
            ultimo_responsavel_id = ?,
            qtd_entradas = ?,
            foi_retorno = ?,
            texto_extraido = ?,
            usou_ocr = MAX(usou_ocr, ?),
            atualizado_em = ?,
            distribuido_em = CASE WHEN ? IS NOT NULL THEN COALESCE(distribuido_em, ?) ELSE distribuido_em END,
            concluido_em = NULL
        WHERE id = ?
        """,
        (
            resumo_efetivo,
            novo_trecho,
            unidade_atual,
            novo_eh_hc,
            prioridade,
            prioridade,
            novo_eh_hc,
            nova_origem_tipo,
            novo_origem_setor_id,
            novo_origem_setor_nome,
            prazo_final,
            observacao,
            observacao,
            novo_status,
            novo_resp,
            novo_ultimo,
            nova_qtd,
            foi_retorno_flag,
            novo_texto,
            1 if usou_ocr else 0,
            agora,
            novo_resp,
            agora,
            processo_id,
        ),
    )
    if etiqueta_ids is not None:
        definir_etiquetas_processo(conn, processo_id, etiqueta_ids, etiqueta_outros_texto)

    if novo_resp is not None and analista_manual is not None:
        _registrar_historico_responsavel(
            conn,
            processo_id,
            responsavel_id=novo_resp,
            responsavel_nome=str(analista_manual["nome_completo"]),
            atribuido_por_id=usuario_id,
            motivo=f"Retorno / Atualização v{versao}",
            criado_em=agora,
        )

    registrar_auditoria(
        conn,
        processo_id,
        usuario_id,
        acao_aud,
        resumo_aud,
        {
            "versao": versao,
            "qtd_entradas": nova_qtd,
            "responsavel_id": novo_resp,
            "ultimo_responsavel_id": novo_ultimo,
        },
    )
    sync_processo_fts(conn, processo_id)

    if notif_dest is not None:
        criar_notificacao(
            conn,
            settings,
            usuario_id=notif_dest,
            processo_id=processo_id,
            tipo=notif_tipo,
            titulo=notif_titulo,
            mensagem=notif_msg,
            broker=broker,
            enviar_email=True,
            prioridade=prioridade if novo_status == "NA_FILA" else str(existente["prioridade"]),
        )

    conn.commit()
    _limpar_pdfs_antigos_disco(
        settings,
        processo_id,
        manter_caminho=settings.pdfs_dir / caminho_rel,
    )
    return {
        "arquivo": nome_arquivo,
        "processo_id": processo_id,
        "nup": nup,
        "versao": versao,
        "foi_retorno": bool(foi_retorno_flag),
        "mantido_com_analista": em_andamento_com_analista and not responsavel_manual_id,
        "qtd_entradas": nova_qtd,
        "status": novo_status,
        "prioridade": "URGENTE" if novo_eh_hc == 1 else str(existente["prioridade"] if prioridade == "NORMAL" else prioridade),
        "eh_hc": bool(novo_eh_hc),
        "origem_tipo": nova_origem_tipo,
        "usou_ocr": usou_ocr,
        "pendente_confirmacao": False,
    }


def receber_pdfs(
    conn: sqlite3.Connection,
    settings: Settings,
    arquivos: list[tuple[str, bytes]],
    usuario_id: int,
    *,
    dados_manuais: dict | None = None,
    broker: NotificationBroker | None = None,
    confirmar_atualizacao: bool = False,
) -> list[dict]:
    """Processa 1 ou mais PDFs vindos do Suite, cataloga novos NUPs e retém existentes sem confirmação."""
    if not arquivos:
        raise ValueError("Nenhum arquivo PDF enviado.")
    if dados_manuais and len(arquivos) > 1:
        # Em lote, apenas campos comuns opcionais (prazo/prioridade/observação) são aplicados, nunca NUP único.
        dados_comuns = {k: v for k, v in dados_manuais.items() if k not in {"nup", "assunto", "interessado"}}
    else:
        dados_comuns = dados_manuais or {}

    resultados: list[dict] = []
    settings.ensure_dirs()

    for nome_arquivo, pdf_bytes in arquivos:
        if not pdf_bytes:
            resultados.append({"arquivo": nome_arquivo, "erro": "Arquivo vazio."})
            continue
        if len(pdf_bytes) > settings.max_upload_bytes:
            resultados.append(
                {
                    "arquivo": nome_arquivo,
                    "erro": f"Arquivo excede o limite de {settings.max_upload_mb} MB.",
                }
            )
            continue

        try:
            extraido = extrair_dados_pdf_suite(pdf_bytes, filename=nome_arquivo)
        except ValueError as exc:
            resultados.append({"arquivo": nome_arquivo, "erro": str(exc)})
            continue

        nup_manual = (dados_comuns.get("nup") or "").strip()
        if nup_manual:
            norm = normalizar_nup(nup_manual)
            nup, nup_digitos = norm if norm else (nup_manual, re.sub(r"\D", "", nup_manual))
        elif extraido.nup:
            nup, nup_digitos = extraido.nup, extraido.nup_digitos
        else:
            token = secrets.token_hex(2).upper()
            nup = f"SEM-NUP-{agora_local().strftime('%Y%m%d')}-{token}"
            nup_digitos = ""

        assunto = (dados_comuns.get("assunto") or extraido.assunto or "Assunto não identificado").strip()
        resumo_gabinete = (dados_comuns.get("resumo_gabinete") or "").strip()
        categoria_interna = (dados_comuns.get("categoria_interna") or "").strip()
        interessado = (dados_comuns.get("interessado") or extraido.interessado or "").strip()
        orgao_origem = (dados_comuns.get("orgao_origem") or extraido.orgao_origem or "").strip()
        unidade_atual = (extraido.unidade_atual or "").strip()
        nivel_acesso = (dados_comuns.get("nivel_acesso") or extraido.nivel_acesso or "Normal").strip()

        prioridade_raw = (dados_comuns.get("prioridade") or extraido.prioridade_sugerida or "NORMAL").strip().upper()
        prioridade = prioridade_raw if prioridade_raw in PRIORIDADES else "NORMAL"
        if dados_comuns.get("atualizar_hc") == "1" and str(dados_comuns.get("eh_hc") or "").strip().lower() in ("0", "false"):
            eh_hc = False
        else:
            eh_hc = _parse_bool_flag(dados_comuns.get("eh_hc"), default=extraido.eh_hc)
        if eh_hc:
            prioridade = "URGENTE"
        origem_tipo_manual = _normalizar_origem_tipo(dados_comuns.get("origem_tipo"))
        origem_tipo = origem_tipo_manual or extraido.origem_tipo_sugerido
        if dados_comuns.get("origem_setor_id") not in (None, "", 0, "0"):
            origem_setor_id, origem_setor_nome = _resolver_origem_setor(
                conn, dados_comuns.get("origem_setor_id")
            )
        else:
            sug_setor_id = sugerir_origem_setor(
                conn,
                orgao_origem=orgao_origem,
                interessado=interessado,
                texto_extraido=extraido.texto_extraido,
            )
            origem_setor_id, origem_setor_nome = _resolver_origem_setor(conn, sug_setor_id)

        prazo_informado = _validar_prazo(dados_comuns.get("prazo"))
        prazo = prazo_informado if prazo_informado else (extraido.prazo_sugerido or None)
        observacao = (dados_comuns.get("observacao") or "").strip()

        etiqueta_ids_raw = dados_comuns.get("etiqueta_ids")
        if isinstance(etiqueta_ids_raw, (list, tuple)):
            etiqueta_ids: list[int] | None = [
                int(eid) for eid in etiqueta_ids_raw if str(eid).isdigit()
            ]
        else:
            etiqueta_ids = sugerir_etiquetas_para_pdf(
                conn,
                assunto=assunto,
                interessado=interessado,
                trecho=extraido.trecho_sugerido,
                texto_extraido=extraido.texto_extraido,
                eh_hc=eh_hc,
                origem_tipo=origem_tipo,
            )
        etiqueta_outros_texto = (dados_comuns.get("etiqueta_outros_texto") or "").strip()

        resp_id_raw = dados_comuns.get("responsavel_id")
        responsavel_id: int | None = int(resp_id_raw) if resp_id_raw not in (None, "", 0, "0") else None
        analista_destino = _validar_analista_destino(conn, responsavel_id) if responsavel_id else None

        sha256_hex = hashlib.sha256(pdf_bytes).hexdigest()
        agora = agora_iso()

        existente = conn.execute(
            "SELECT * FROM processos WHERE nup = ?",
            (nup,),
        ).fetchone()

        if existente is not None:
            dados_ext_dict = {
                "assunto": extraido.assunto,
                "unidade_atual": extraido.unidade_atual,
                "prioridade_sugerida": extraido.prioridade_sugerida,
                "prazo_sugerido": extraido.prazo_sugerido,
                "trecho_sugerido": extraido.trecho_sugerido,
                "eh_hc": extraido.eh_hc,
                "texto_extraido": extraido.texto_extraido,
                "num_paginas": extraido.num_paginas,
                "usou_ocr": extraido.usou_ocr,
            }
            if not confirmar_atualizacao:
                nome_temp = f"pend_{secrets.token_hex(8)}.pdf"
                (settings.pendentes_dir / nome_temp).write_bytes(pdf_bytes)
                cur_pend = conn.execute(
                    """
                    INSERT INTO atualizacoes_pendentes (
                        processo_id, usuario_id, nome_original, caminho_temp, sha256,
                        tamanho_bytes, num_paginas, usou_ocr, dados_extraidos_json,
                        dados_manuais_json, criado_em
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        int(existente["id"]),
                        usuario_id,
                        Path(nome_arquivo or "processo.pdf").name,
                        nome_temp,
                        sha256_hex,
                        len(pdf_bytes),
                        extraido.num_paginas,
                        1 if extraido.usou_ocr else 0,
                        json.dumps(dados_ext_dict, ensure_ascii=False),
                        json.dumps(dados_comuns, ensure_ascii=False),
                        agora,
                    ),
                )
                pend_id = int(cur_pend.lastrowid)
                conn.commit()
                resultados.append(
                    {
                        "arquivo": nome_arquivo,
                        "processo_id": int(existente["id"]),
                        "nup": nup,
                        "pendente_confirmacao": True,
                        "pendente_id": pend_id,
                    }
                )
                continue

            resultados.append(
                _aplicar_atualizacao_processo_existente(
                    conn,
                    settings,
                    existente=existente,
                    pdf_bytes=pdf_bytes,
                    nome_arquivo=nome_arquivo,
                    sha256_hex=sha256_hex,
                    usuario_id=usuario_id,
                    dados_extraidos=dados_ext_dict,
                    dados_manuais=dados_comuns,
                    broker=broker,
                )
            )
            continue

        # Novo processo
        if responsavel_id and len(resumo_gabinete) < 3:
            raise ValueError(
                "É obrigatório preencher o Resumo / Descrição do Gabinete antes de distribuir o processo."
            )

        status_inicial = "NA_FILA" if responsavel_id else "AGUARDANDO_DISTRIBUICAO"
        cur = conn.execute(
            """
            INSERT INTO processos (
                nup, nup_digitos, assunto, resumo_gabinete, etiqueta_outros_texto,
                trecho_sugerido, categoria_interna, interessado, orgao_origem,
                unidade_atual, nivel_acesso, prioridade, eh_hc, origem_tipo,
                origem_setor_id, origem_setor_nome, status, prazo,
                responsavel_id, ultimo_responsavel_id, criado_por_id,
                qtd_entradas, foi_retorno, data_abertura_suite, texto_extraido,
                usou_ocr, observacao_atual, criado_em, atualizado_em, distribuido_em
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 0, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                nup,
                nup_digitos,
                assunto,
                resumo_gabinete,
                "",
                extraido.trecho_sugerido,
                categoria_interna,
                interessado,
                orgao_origem,
                unidade_atual,
                nivel_acesso,
                prioridade,
                1 if eh_hc else 0,
                origem_tipo,
                origem_setor_id,
                origem_setor_nome,
                status_inicial,
                prazo,
                responsavel_id,
                responsavel_id,
                usuario_id,
                extraido.data_abertura_suite,
                extraido.texto_extraido,
                1 if extraido.usou_ocr else 0,
                observacao,
                agora,
                agora,
                agora if responsavel_id else None,
            ),
        )
        processo_id = int(cur.lastrowid)
        if etiqueta_ids:
            definir_etiquetas_processo(conn, processo_id, etiqueta_ids, etiqueta_outros_texto)

        rel_ids_raw = dados_comuns.get("relacionado_ids") or []
        for rel_id_raw in rel_ids_raw:
            if str(rel_id_raw).isdigit():
                _vincular_par_sem_commit(conn, processo_id, int(rel_id_raw), usuario_id)

        caminho_rel = _salvar_pdf_disco(settings, processo_id, 1, nome_arquivo, pdf_bytes)
        conn.execute(
            """
            INSERT INTO processo_arquivos (
                processo_id, versao, nome_original, caminho_relativo, sha256,
                tamanho_bytes, num_paginas, usou_ocr, enviado_por_id, criado_em
            ) VALUES (?, 1, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                processo_id,
                Path(nome_arquivo or "processo.pdf").name,
                caminho_rel,
                sha256_hex,
                len(pdf_bytes),
                extraido.num_paginas,
                1 if extraido.usou_ocr else 0,
                usuario_id,
                agora,
            ),
        )

        resumo_up = f"Processo {nup} catalogado ({extraido.num_paginas} pág.)."
        if observacao:
            resumo_up += f" Obs.: {observacao}"
        registrar_auditoria(
            conn,
            processo_id,
            usuario_id,
            "UPLOAD_PROCESSO",
            resumo_up,
            {"origem_layout": extraido.origem_layout, "usou_ocr": extraido.usou_ocr},
        )
        if responsavel_id and analista_destino:
            desc_notif = resumo_gabinete or assunto
            _registrar_historico_responsavel(
                conn,
                processo_id,
                responsavel_id=responsavel_id,
                responsavel_nome=str(analista_destino["nome_completo"]),
                atribuido_por_id=usuario_id,
                motivo=observacao or "Distribuição inicial",
                criado_em=agora,
            )
            registrar_auditoria(
                conn,
                processo_id,
                usuario_id,
                "DISTRIBUICAO",
                f"Distribuído na entrada para {analista_destino['nome_completo']}",
                {"responsavel_id": responsavel_id, "prioridade": prioridade, "prazo": prazo},
            )
            criar_notificacao(
                conn,
                settings,
                usuario_id=responsavel_id,
                processo_id=processo_id,
                tipo="NOVA_DISTRIBUICAO",
                titulo=f"Novo processo atribuído: {nup}",
                mensagem=f"{desc_notif} — Prioridade: {PRIORIDADE_LABELS.get(prioridade, prioridade)}",
                broker=broker,
                enviar_email=True,
                prioridade=prioridade,
            )

        sync_processo_fts(conn, processo_id)
        conn.commit()
        resultados.append(
            {
                "arquivo": nome_arquivo,
                "processo_id": processo_id,
                "nup": nup,
                "foi_retorno": False,
                "qtd_entradas": 1,
                "status": status_inicial,
                "prioridade": prioridade,
                "usou_ocr": extraido.usou_ocr,
            }
        )

    return resultados


def listar_carga_analistas(conn: sqlite3.Connection) -> list[dict]:
    """Retorna analistas e ADMs ativos com sua carga atual de processos."""
    hoje = hoje_iso()
    rows = conn.execute(
        """
        SELECT
            u.id,
            u.username,
            u.nome_completo,
            u.papel,
            u.disponibilidade,
            SUM(CASE WHEN p.status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO') THEN 1 ELSE 0 END) AS total_abertos,
            SUM(CASE WHEN p.status = 'NA_FILA' THEN 1 ELSE 0 END) AS total_na_fila,
            SUM(CASE WHEN p.status = 'EM_ANALISE' THEN 1 ELSE 0 END) AS total_em_analise,
            SUM(CASE WHEN p.status = 'AGUARDANDO_RETORNO' THEN 1 ELSE 0 END) AS total_aguardando_retorno,
            SUM(CASE WHEN p.status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO') AND p.prioridade = 'URGENTE' THEN 1 ELSE 0 END) AS total_urgentes,
            SUM(CASE WHEN p.status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO') AND p.prazo IS NOT NULL AND p.prazo != '' AND p.prazo < ? THEN 1 ELSE 0 END) AS total_atrasados,
            SUM(CASE WHEN p.status = 'CONCLUIDO' AND substr(COALESCE(p.concluido_em, ''), 1, 10) = ? THEN 1 ELSE 0 END) AS concluidos_hoje,
            MAX(p.distribuido_em) AS ultima_distribuicao_em
        FROM usuarios u
        LEFT JOIN processos p ON p.responsavel_id = u.id
        WHERE u.papel IN ('ANALISTA', 'ADMIN') AND u.ativo = 1
        GROUP BY u.id
        ORDER BY CASE u.papel WHEN 'ANALISTA' THEN 0 ELSE 1 END, u.nome_completo ASC
        """,
        (hoje, hoje),
    ).fetchall()
    return [dict(r) for r in rows]


def sugerir_analista_menor_carga(carga_analistas: list[dict]) -> int | None:
    """Sugere o analista ATIVO (nunca ADMs/Chefia) com menor carga ponderada."""
    disponiveis = [
        a
        for a in carga_analistas
        if a["disponibilidade"] == "ATIVO" and a.get("papel", "ANALISTA") == "ANALISTA"
    ]
    if not disponiveis:
        return None
    disponiveis.sort(
        key=lambda a: (
            int(a["total_abertos"]) + int(a["total_urgentes"]),
            int(a["total_atrasados"]),
            a["ultima_distribuicao_em"] or "",
            int(a["id"]),
        )
    )
    return int(disponiveis[0]["id"])


def distribuir_ou_reatribuir_processo(
    conn: sqlite3.Connection,
    settings: Settings,
    *,
    processo_id: int,
    responsavel_id: int,
    ator_id: int,
    resumo_gabinete: str | None = None,
    etiqueta_ids: list[int] | None = None,
    etiqueta_outros_texto: str | None = None,
    prioridade: str | None = None,
    eh_hc: bool | None = None,
    origem_tipo: str | None = None,
    origem_setor_id: int | None = None,
    prazo: str | None = None,
    assunto: str | None = None,
    categoria_interna: str | None = None,
    interessado: str | None = None,
    orgao_origem: str | None = None,
    nivel_acesso: str | None = None,
    observacao: str | None = None,
    relacionado_ids: list[int] | None = None,
    broker: NotificationBroker | None = None,
) -> dict:
    proc = conn.execute("SELECT * FROM processos WHERE id = ?", (processo_id,)).fetchone()
    if proc is None:
        raise ValueError("Processo não encontrado.")

    resumo_final = (
        resumo_gabinete.strip()
        if resumo_gabinete is not None
        else (proc["resumo_gabinete"] or "").strip()
    )
    if len(resumo_final) < 3:
        raise ValueError(
            "É obrigatório preencher o Resumo / Descrição do Gabinete antes de distribuir o processo."
        )

    analista = _validar_analista_destino(conn, responsavel_id)
    agora = agora_iso()

    nova_prioridade = proc["prioridade"]
    if prioridade:
        p_up = prioridade.strip().upper()
        if p_up not in PRIORIDADES:
            raise ValueError(f"Prioridade inválida: {prioridade}")
        nova_prioridade = p_up

    novo_eh_hc = (1 if eh_hc else 0) if eh_hc is not None else int(proc["eh_hc"] or 0)
    if novo_eh_hc == 1:
        nova_prioridade = "URGENTE"

    origem_informada = _normalizar_origem_tipo(origem_tipo) if origem_tipo is not None else ""
    nova_origem_tipo = origem_informada if origem_informada else str(proc["origem_tipo"] or "")

    if origem_setor_id is not None:
        novo_origem_setor_id, novo_origem_setor_nome = _resolver_origem_setor(conn, origem_setor_id)
    else:
        novo_origem_setor_id = proc["origem_setor_id"]
        novo_origem_setor_nome = str(proc["origem_setor_nome"] or "")

    novo_prazo = proc["prazo"]
    if prazo is not None:
        novo_prazo = _validar_prazo(prazo)

    novo_assunto = assunto.strip() if assunto is not None and assunto.strip() else proc["assunto"]
    nova_cat = categoria_interna.strip() if categoria_interna is not None else proc["categoria_interna"]
    novo_inter = interessado.strip() if interessado is not None else proc["interessado"]
    novo_orgao = orgao_origem.strip() if orgao_origem is not None else proc["orgao_origem"]
    novo_nivel = nivel_acesso.strip() if nivel_acesso is not None and nivel_acesso.strip() else proc["nivel_acesso"]
    obs_limpa = observacao.strip() if observacao is not None else ""
    nova_obs = obs_limpa if obs_limpa else proc["observacao_atual"]

    anterior_id = proc["responsavel_id"]
    novo_status = "NA_FILA" if proc["status"] in ("AGUARDANDO_DISTRIBUICAO", "CONCLUIDO") else proc["status"]
    foi_reatribuicao = anterior_id is not None and int(anterior_id) != int(responsavel_id)

    conn.execute(
        """
        UPDATE processos SET
            assunto = ?,
            resumo_gabinete = ?,
            categoria_interna = ?,
            interessado = ?,
            orgao_origem = ?,
            nivel_acesso = ?,
            prioridade = ?,
            eh_hc = ?,
            origem_tipo = ?,
            origem_setor_id = ?,
            origem_setor_nome = ?,
            prazo = ?,
            observacao_atual = ?,
            responsavel_id = ?,
            ultimo_responsavel_id = ?,
            status = ?,
            atualizado_em = ?,
            distribuido_em = COALESCE(distribuido_em, ?),
            concluido_em = CASE WHEN ? = 'CONCLUIDO' THEN concluido_em ELSE NULL END
        WHERE id = ?
        """,
        (
            novo_assunto,
            resumo_final,
            nova_cat,
            novo_inter,
            novo_orgao,
            novo_nivel,
            nova_prioridade,
            novo_eh_hc,
            nova_origem_tipo,
            novo_origem_setor_id,
            novo_origem_setor_nome,
            novo_prazo,
            nova_obs,
            responsavel_id,
            responsavel_id,
            novo_status,
            agora,
            agora,
            novo_status,
            processo_id,
        ),
    )

    if etiqueta_ids is not None:
        definir_etiquetas_processo(
            conn,
            processo_id,
            etiqueta_ids,
            etiqueta_outros_texto if etiqueta_outros_texto is not None else proc["etiqueta_outros_texto"],
        )

    if relacionado_ids:
        for rel_id in relacionado_ids:
            if str(rel_id).isdigit():
                _vincular_par_sem_commit(conn, processo_id, int(rel_id), ator_id)

    acao = "REATRIBUICAO" if foi_reatribuicao else "DISTRIBUICAO"
    resumo = (
        f"Reatribuído para {analista['nome_completo']}"
        if foi_reatribuicao
        else f"Distribuído para {analista['nome_completo']}"
    )
    if novo_eh_hc == 1:
        resumo += " [HC]"
    elif nova_prioridade == "URGENTE":
        resumo += " [URGENTE]"
    if novo_prazo:
        resumo += f" (Prazo: {novo_prazo})"
    if obs_limpa:
        resumo += f" — Obs.: {obs_limpa}"

    _registrar_historico_responsavel(
        conn,
        processo_id,
        responsavel_id=responsavel_id,
        responsavel_nome=str(analista["nome_completo"]),
        atribuido_por_id=ator_id,
        motivo=obs_limpa or ("Reatribuição" if foi_reatribuicao else "Distribuição"),
        criado_em=agora,
    )

    registrar_auditoria(
        conn,
        processo_id,
        ator_id,
        acao,
        resumo,
        {
            "responsavel_id": responsavel_id,
            "responsavel_anterior_id": anterior_id,
            "prioridade": nova_prioridade,
            "prazo": novo_prazo,
        },
    )
    sync_processo_fts(conn, processo_id)

    if anterior_id is None or int(anterior_id) != int(responsavel_id):
        tipo = "PROCESSO_RETORNO" if proc["foi_retorno"] else ("REATRIBUICAO" if foi_reatribuicao else "NOVA_DISTRIBUICAO")
        desc_notif = resumo_final or novo_assunto
        criar_notificacao(
            conn,
            settings,
            usuario_id=responsavel_id,
            processo_id=processo_id,
            tipo=tipo,
            titulo=f"{'Processo reatribuído' if foi_reatribuicao else 'Processo na sua fila'}: {proc['nup']}",
            mensagem=f"{desc_notif} — Prioridade: {PRIORIDADE_LABELS.get(nova_prioridade, nova_prioridade)}",
            broker=broker,
            enviar_email=True,
            prioridade=nova_prioridade,
        )
        if foi_reatribuicao and anterior_id is not None:
            criar_notificacao(
                conn,
                settings,
                usuario_id=int(anterior_id),
                processo_id=processo_id,
                tipo="REATRIBUICAO_SAIDA",
                titulo=f"Processo movido: {proc['nup']}",
                mensagem=f"O processo {proc['nup']} foi reatribuído para {analista['nome_completo']}.",
                broker=broker,
                enviar_email=False,
                prioridade="NORMAL",
            )

    if proc["status"] == "CONCLUIDO" and novo_status != "CONCLUIDO":
        _mover_pdfs_processo(conn, settings, processo_id, para_concluidos=False)

    conn.commit()
    return obter_processo_detalhe(conn, processo_id) or {}


def usuario_pode_acessar_processo(conn: sqlite3.Connection, usuario: dict, processo_id: int) -> bool:
    return bool(usuario and usuario.get("ativo", 1))


def atualizar_andamento_analista(
    conn: sqlite3.Connection,
    *,
    processo_id: int,
    ator: dict,
    novo_status: str | None = None,
    observacao: str | None = None,
    settings: Settings | None = None,
) -> None:
    if not usuario_pode_acessar_processo(conn, ator, processo_id):
        raise PermissionError("Sem permissão para alterar este processo.")

    proc = conn.execute("SELECT * FROM processos WHERE id = ?", (processo_id,)).fetchone()
    if proc is None:
        raise ValueError("Processo não encontrado.")

    agora = agora_iso()
    status_final = proc["status"]
    if novo_status:
        st = novo_status.strip().upper()
        if st not in STATUS_ANALISTA:
            raise ValueError(f"Status inválido para andamento: {novo_status}")
        status_final = st

    obs_limpa = observacao.strip() if observacao else ""
    obs_final = obs_limpa if obs_limpa else proc["observacao_atual"]
    concluido_em = agora if status_final == "CONCLUIDO" else None

    conn.execute(
        """
        UPDATE processos SET
            status = ?,
            observacao_atual = ?,
            atualizado_em = ?,
            concluido_em = ?
        WHERE id = ?
        """,
        (status_final, obs_final, agora, concluido_em, processo_id),
    )

    if novo_status and status_final != proc["status"]:
        if settings is not None:
            if status_final == "CONCLUIDO":
                _mover_pdfs_processo(conn, settings, processo_id, para_concluidos=True)
            elif proc["status"] == "CONCLUIDO":
                _mover_pdfs_processo(conn, settings, processo_id, para_concluidos=False)
        resumo_st = f"Status alterado para {STATUS_LABELS.get(status_final, status_final)}"
        if obs_limpa:
            resumo_st += f" — {obs_limpa}"
        registrar_auditoria(
            conn,
            processo_id,
            int(ator["id"]),
            "STATUS",
            resumo_st,
            {"status_anterior": proc["status"], "status_novo": status_final},
        )
    elif obs_limpa:
        registrar_auditoria(
            conn,
            processo_id,
            int(ator["id"]),
            "OBSERVACAO",
            obs_limpa,
            {},
        )

    if status_final == "CONCLUIDO":
        fechar_despachos_abertos_do_processo(
            conn,
            processo_id,
            int(ator["id"]),
            "Encerrado automaticamente ao concluir o processo",
        )
        limpar_alertas_processo_concluido(conn, processo_id)

    sync_processo_fts(conn, processo_id)
    conn.commit()


def _remover_acentos(texto: str) -> str:
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", texto or "") if not unicodedata.combining(ch)
    ).lower()


def _formatar_snippet_seguro(raw: str) -> str:
    escapado = html.escape(raw or "", quote=True)
    return escapado.replace("[[H]]", "<mark>").replace("[[/H]]", "</mark>")


def _identificar_campo_match(proc_row: dict, etiquetas_nomes: str, tokens_norm: list[str]) -> str:
    if not tokens_norm:
        return ""
    campos = (
        ("NUP", f"{proc_row.get('nup', '')} {proc_row.get('nup_digitos', '')}"),
        ("Resumo", proc_row.get("resumo_gabinete", "")),
        ("Etiquetas", f"{etiquetas_nomes} {proc_row.get('etiqueta_outros_texto', '')}"),
        ("Interessado", proc_row.get("interessado", "")),
        ("Assunto (Suite)", proc_row.get("assunto", "")),
        ("Observações", proc_row.get("observacao_atual", "")),
        ("Texto do PDF", proc_row.get("texto_extraido", "")),
    )
    for nome_campo, valor in campos:
        val_norm = _remover_acentos(str(valor or ""))
        if any(tok in val_norm for tok in tokens_norm):
            return nome_campo
    return "Auditoria / PDF"


def buscar_processos(
    conn: sqlite3.Connection,
    usuario: dict,
    *,
    q: str = "",
    status: str = "",
    prioridade: str = "",
    responsavel_id: int | None = None,
    etiqueta_id: int | None = None,
    periodo: str = "",
    data_inicio: str = "",
    data_fim: str = "",
    prazo_filtro: str = "",
    ordem: str = "",
    apenas_abertos: bool = False,
    excluir_concluidos: bool = False,
    apenas_atrasados: bool = False,
    apenas_retornos: bool = False,
    apenas_urgentes: bool = False,
    apenas_hc: bool = False,
    origem_tipo: str = "",
    origem_setor_id: int | None = None,
    limite: int = 150,
) -> list[dict]:
    where: list[str] = ["1=1"]
    params: list[object] = []
    hoje_dt = agora_local().date()
    hoje = hoje_dt.isoformat()
    deve_excluir_conc = bool(
        excluir_concluidos
        and not (status and status in STATUS_LISTA)
        and not apenas_abertos
    )

    q_limpa = q.strip()
    match_info: dict[int, tuple[float, str, str]] = {}
    tokens_norm: list[str] = []

    if q_limpa:
        tokens_brutos = re.findall(r"\w+", q_limpa, flags=re.UNICODE)
        tokens_norm = [_remover_acentos(t) for t in tokens_brutos if t]
        fts_q = sanitize_fts_query(q_limpa)
        digitos = re.sub(r"\D", "", q_limpa)

        if fts_q:
            fts_filtro_conc = " AND p.status != 'CONCLUIDO'" if deve_excluir_conc else ""
            fts_rows = conn.execute(
                f"""
                SELECT
                    f.rowid AS id,
                    bm25(processos_fts, 20.0, 20.0, 12.0, 8.0, 6.0, 4.0, 4.0, 3.0, 2.0, 1.0) AS score,
                    snippet(processos_fts, -1, '[[H]]', '[[/H]]', '…', 16) AS snip
                FROM processos_fts f
                JOIN processos p ON p.id = f.rowid
                WHERE processos_fts MATCH ?{fts_filtro_conc}
                ORDER BY score ASC
                LIMIT 300
                """,
                (fts_q,),
            ).fetchall()
            for r in fts_rows:
                match_info[int(r["id"])] = (
                    float(r["score"]),
                    _formatar_snippet_seguro(str(r["snip"] or "")),
                    "",
                )

        if len(digitos) >= 3:
            dig_filtro_conc = " AND status != 'CONCLUIDO'" if deve_excluir_conc else ""
            dig_rows = conn.execute(
                f"SELECT id, nup FROM processos WHERE nup_digitos LIKE ?{dig_filtro_conc} LIMIT 100",
                (f"%{digitos}%",),
            ).fetchall()
            for r in dig_rows:
                pid = int(r["id"])
                snip_nup = f"NUP: <mark>{html.escape(str(r['nup']))}</mark>"
                match_info[pid] = (-999.0, snip_nup, "NUP")

        if not match_info and len(q_limpa) >= 3:
            like_arg = f"%{q_limpa}%"
            fb_filtro_conc = " AND status != 'CONCLUIDO'" if deve_excluir_conc else ""
            fb_rows = conn.execute(
                f"""
                SELECT id, resumo_gabinete, interessado, assunto
                FROM processos
                WHERE (resumo_gabinete LIKE ?
                   OR interessado LIKE ?
                   OR assunto LIKE ?
                   OR etiqueta_outros_texto LIKE ?){fb_filtro_conc}
                LIMIT 100
                """,
                (like_arg, like_arg, like_arg, like_arg),
            ).fetchall()
            for r in fb_rows:
                trecho = str(r["resumo_gabinete"] or r["assunto"] or r["interessado"] or "")[:160]
                match_info[int(r["id"])] = (-1.0, html.escape(trecho), "Resumo")

        if not match_info:
            return []

        placeholders = ",".join("?" for _ in match_info)
        where.append(f"p.id IN ({placeholders})")
        params.extend(match_info.keys())

    if status and status in STATUS_LISTA:
        where.append("p.status = ?")
        params.append(status)
    elif apenas_abertos:
        where.append("p.status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO')")
    elif deve_excluir_conc:
        where.append("p.status != 'CONCLUIDO'")

    if prioridade and prioridade in PRIORIDADES:
        where.append("p.prioridade = ?")
        params.append(prioridade)

    if responsavel_id is not None:
        where.append("p.responsavel_id = ?")
        params.append(int(responsavel_id))

    if etiqueta_id is not None:
        where.append(
            "EXISTS (SELECT 1 FROM processo_etiquetas pe WHERE pe.processo_id = p.id AND pe.etiqueta_id = ?)"
        )
        params.append(int(etiqueta_id))

    if periodo == "hoje":
        where.append("substr(p.criado_em, 1, 10) = ?")
        params.append(hoje)
    elif periodo == "7d":
        where.append("substr(p.criado_em, 1, 10) >= ?")
        params.append((hoje_dt - timedelta(days=6)).isoformat())
    elif periodo == "30d":
        where.append("substr(p.criado_em, 1, 10) >= ?")
        params.append((hoje_dt - timedelta(days=29)).isoformat())
    elif periodo == "mes":
        where.append("substr(p.criado_em, 1, 7) = ?")
        params.append(hoje[:7])

    dt_ini = _validar_prazo(data_inicio) if data_inicio else None
    dt_fim = _validar_prazo(data_fim) if data_fim else None
    if dt_ini:
        where.append("substr(p.criado_em, 1, 10) >= ?")
        params.append(dt_ini)
    if dt_fim:
        where.append("substr(p.criado_em, 1, 10) <= ?")
        params.append(dt_fim)

    if apenas_atrasados or prazo_filtro == "vencidos":
        where.append("p.status != 'CONCLUIDO' AND p.prazo IS NOT NULL AND p.prazo != '' AND p.prazo < ?")
        params.append(hoje)
    elif prazo_filtro == "hoje":
        where.append("p.status != 'CONCLUIDO' AND p.prazo = ?")
        params.append(hoje)
    elif prazo_filtro == "3d":
        where.append(
            "p.status != 'CONCLUIDO' AND p.prazo IS NOT NULL AND p.prazo != '' AND p.prazo >= ? AND p.prazo <= ?"
        )
        params.extend([hoje, (hoje_dt + timedelta(days=3)).isoformat()])
    elif prazo_filtro == "sem_prazo":
        where.append("(p.prazo IS NULL OR p.prazo = '')")

    if apenas_retornos:
        where.append("p.foi_retorno = 1")

    if apenas_urgentes:
        where.append("p.prioridade = 'URGENTE'")

    if apenas_hc:
        where.append("p.eh_hc = 1")

    origem_norm = _normalizar_origem_tipo(origem_tipo)
    if origem_norm:
        where.append("p.origem_tipo = ?")
        params.append(origem_norm)

    if origem_setor_id is not None:
        where.append("p.origem_setor_id = ?")
        params.append(int(origem_setor_id))

    ordem_efetiva = (ordem or ("relevancia" if q_limpa else "prioridade")).strip().lower()
    if ordem_efetiva == "recentes":
        order_sql = "p.criado_em DESC, p.id DESC"
    elif ordem_efetiva == "prazo":
        order_sql = """
            p.eh_hc DESC,
            CASE WHEN p.prazo IS NULL OR p.prazo = '' THEN 1 ELSE 0 END ASC,
            p.prazo ASC,
            CASE p.prioridade WHEN 'URGENTE' THEN 0 WHEN 'ALTA' THEN 1 ELSE 2 END ASC,
            p.atualizado_em DESC
        """
    else:
        order_sql = """
            p.eh_hc DESC,
            CASE p.prioridade WHEN 'URGENTE' THEN 0 WHEN 'ALTA' THEN 1 ELSE 2 END ASC,
            CASE WHEN p.prazo IS NULL OR p.prazo = '' THEN 1 ELSE 0 END ASC,
            p.prazo ASC,
            p.atualizado_em DESC
        """

    sql_limit = max(limite * 3, 250) if (q_limpa and ordem_efetiva == "relevancia") else limite
    sql = f"""
        SELECT
            p.id, p.nup, p.nup_digitos, p.assunto, p.resumo_gabinete,
            p.etiqueta_outros_texto, p.trecho_sugerido, p.categoria_interna, p.interessado,
            p.orgao_origem, p.origem_setor_id, p.origem_setor_nome,
            p.unidade_atual, p.nivel_acesso, p.prioridade, p.eh_hc, p.origem_tipo, p.status,
            p.prazo, p.responsavel_id, p.ultimo_responsavel_id, p.qtd_entradas,
            p.foi_retorno, p.data_abertura_suite, p.usou_ocr, p.observacao_atual,
            p.texto_extraido, p.criado_em, p.atualizado_em, p.distribuido_em, p.concluido_em,
            r.nome_completo AS responsavel_nome,
            ur.nome_completo AS ultimo_responsavel_nome,
            CASE
                WHEN p.status != 'CONCLUIDO' AND p.prazo IS NOT NULL AND p.prazo != '' AND p.prazo < ? THEN 1
                ELSE 0
            END AS esta_atrasado
        FROM processos p
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        LEFT JOIN usuarios ur ON ur.id = p.ultimo_responsavel_id
        WHERE {' AND '.join(where)}
        ORDER BY {order_sql}
        LIMIT ?
    """
    rows = conn.execute(sql, [hoje, *params, sql_limit]).fetchall()
    itens = [dict(r) for r in rows]
    mapa_etiq = mapa_etiquetas_por_processos(conn, [int(it["id"]) for it in itens])

    prio_rank = {"URGENTE": 0, "ALTA": 1, "NORMAL": 2}
    for it in itens:
        pid = int(it["id"])
        etiqs = mapa_etiq.get(pid, [])
        it["etiquetas"] = etiqs
        if pid in match_info:
            score, snip_html, campo_pre = match_info[pid]
            etiq_nomes = " ".join(e["nome"] for e in etiqs)
            it["score_relevancia"] = score
            it["snippet_html"] = snip_html
            it["match_campo"] = campo_pre or _identificar_campo_match(it, etiq_nomes, tokens_norm)
        else:
            it["score_relevancia"] = 0.0
            it["snippet_html"] = ""
            it["match_campo"] = ""
        it.pop("texto_extraido", None)

    if q_limpa and ordem_efetiva == "relevancia":
        itens.sort(
            key=lambda it: (
                float(it["score_relevancia"]),
                0 if it.get("eh_hc") else 1,
                prio_rank.get(str(it["prioridade"]), 2),
                0 if it["prazo"] else 1,
                str(it["prazo"] or ""),
            )
        )
        itens = itens[:limite]

    return itens


def _vincular_par_sem_commit(
    conn: sqlite3.Connection,
    processo_id: int,
    alvo_id: int,
    ator_id: int | None,
) -> bool:
    if processo_id == alvo_id:
        return False
    a, b = (min(processo_id, alvo_id), max(processo_id, alvo_id))
    existe_a = conn.execute("SELECT id, nup FROM processos WHERE id = ?", (a,)).fetchone()
    existe_b = conn.execute("SELECT id, nup FROM processos WHERE id = ?", (b,)).fetchone()
    if existe_a is None or existe_b is None:
        return False
    agora = agora_iso()
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO processo_relacionados (processo_id_a, processo_id_b, criado_por_id, criado_em)
        VALUES (?, ?, ?, ?)
        """,
        (a, b, ator_id, agora),
    )
    if cur.rowcount and cur.rowcount > 0:
        registrar_auditoria(
            conn,
            int(existe_a["id"]),
            ator_id,
            "VINCULAR_PROCESSO",
            f"Vinculado ao processo relacionado {existe_b['nup']}",
            {"relacionado_id": int(existe_b["id"]), "relacionado_nup": existe_b["nup"]},
        )
        registrar_auditoria(
            conn,
            int(existe_b["id"]),
            ator_id,
            "VINCULAR_PROCESSO",
            f"Vinculado ao processo relacionado {existe_a['nup']}",
            {"relacionado_id": int(existe_a["id"]), "relacionado_nup": existe_a["nup"]},
        )
        return True
    return False


def vincular_processos_relacionados(
    conn: sqlite3.Connection,
    processo_id: int,
    alvo_id: int,
    ator_id: int | None,
) -> bool:
    if processo_id == alvo_id:
        raise ValueError("Um processo não pode ser vinculado a ele mesmo.")
    proc_a = conn.execute("SELECT id FROM processos WHERE id = ?", (processo_id,)).fetchone()
    proc_b = conn.execute("SELECT id FROM processos WHERE id = ?", (alvo_id,)).fetchone()
    if proc_a is None or proc_b is None:
        raise ValueError("Processo para vínculo não encontrado.")
    criado = _vincular_par_sem_commit(conn, processo_id, alvo_id, ator_id)
    conn.commit()
    return criado


def vincular_por_nup(
    conn: sqlite3.Connection,
    processo_id: int,
    nup_alvo: str,
    ator_id: int | None,
) -> dict:
    bruto = (nup_alvo or "").strip()
    if not bruto:
        raise ValueError("Informe o NUP do processo relacionado.")
    norm = normalizar_nup(bruto)
    nup_busca = norm[0] if norm else bruto
    digitos = re.sub(r"\D", "", bruto)
    alvo = conn.execute(
        "SELECT id, nup FROM processos WHERE nup = ? OR (? != '' AND nup_digitos = ?) LIMIT 1",
        (nup_busca, digitos, digitos),
    ).fetchone()
    if alvo is None:
        raise ValueError(f"Nenhum processo catalogado encontrado com o NUP '{bruto}'.")
    if int(alvo["id"]) == processo_id:
        raise ValueError("Um processo não pode ser vinculado a ele mesmo.")
    _vincular_par_sem_commit(conn, processo_id, int(alvo["id"]), ator_id)
    conn.commit()
    return dict(alvo)


def desvincular_processos_relacionados(
    conn: sqlite3.Connection,
    processo_id: int,
    alvo_id: int,
    ator_id: int | None,
) -> bool:
    a, b = (min(processo_id, alvo_id), max(processo_id, alvo_id))
    proc_b = conn.execute("SELECT nup FROM processos WHERE id = ?", (alvo_id,)).fetchone()
    cur = conn.execute(
        "DELETE FROM processo_relacionados WHERE processo_id_a = ? AND processo_id_b = ?",
        (a, b),
    )
    if cur.rowcount and cur.rowcount > 0:
        nup_txt = proc_b["nup"] if proc_b else f"#{alvo_id}"
        registrar_auditoria(
            conn,
            processo_id,
            ator_id,
            "DESVINCULAR_PROCESSO",
            f"Vínculo removido com o processo {nup_txt}",
            {"desvinculado_id": alvo_id},
        )
        conn.commit()
        return True
    return False


def listar_processos_relacionados(conn: sqlite3.Connection, processo_id: int) -> list[dict]:
    rows = conn.execute(
        """
        SELECT
            p.id, p.nup, p.resumo_gabinete, p.assunto, p.status, p.prioridade, p.prazo,
            p.responsavel_id,
            COALESCE(r.nome_completo, '') AS responsavel_nome
        FROM processo_relacionados pr
        JOIN processos p ON p.id = CASE
            WHEN pr.processo_id_a = ? THEN pr.processo_id_b
            ELSE pr.processo_id_a
        END
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        WHERE pr.processo_id_a = ? OR pr.processo_id_b = ?
        ORDER BY p.atualizado_em DESC, p.id DESC
        """,
        (processo_id, processo_id, processo_id),
    ).fetchall()
    itens = [dict(r) for r in rows]
    for it in itens:
        it["status_label"] = STATUS_LABELS.get(str(it["status"]), str(it["status"]))
    return itens


_STOPWORDS_SEMELHANTES = {
    "para", "como", "pelo", "pela", "pelos", "pelas", "entre", "sobre", "apos", "ante",
    "contra", "desde", "onde", "quando", "qual", "quais", "este", "esta", "estes", "estas",
    "esse", "essa", "esses", "essas", "isso", "isto", "aquele", "aquela", "outro", "outra",
    "outros", "outras", "mesmo", "mesma", "todos", "todas", "todo", "toda", "mais", "menos",
    "muito", "pouco", "cada", "processo", "processos", "administrativo", "administrativa",
    "policia", "civil", "estado", "ceara", "pcce", "gabdg", "gabinete", "delegado", "geral",
    "delegacia", "secretaria", "seguranca", "publica", "defesa", "social", "folha", "folhas",
    "informacao", "informacoes", "despacho", "assunto", "interessado", "orgao", "unidade",
    "abertura", "atual", "nivel", "acesso", "restrito", "normal", "urgente", "sigiloso",
    "publico", "governo", "sistema", "suite", "documento", "documentos", "pagina", "paginas",
    "protocolo", "data", "numero", "senhor", "senhora", "servidor", "servidora", "diversos",
    "requerimento", "solicitacao", "solicita", "oficio", "trata", "referente", "conhecimento",
    "providencias", "manifestacao", "encaminhe", "expediente", "anexo", "junto",
}


def _extrair_termos_relevantes(*textos: str, limite: int = 12) -> list[str]:
    vistos: set[str] = set()
    termos: list[str] = []
    for txt in textos:
        if not txt:
            continue
        for raw in re.findall(r"\w+", txt, flags=re.UNICODE):
            norm = _remover_acentos(raw)
            if len(norm) < 4:
                continue
            if norm.isdigit():
                continue
            if norm in _STOPWORDS_SEMELHANTES:
                continue
            if norm not in vistos:
                vistos.add(norm)
                termos.append(norm)
                if len(termos) >= limite:
                    return termos
    return termos


def buscar_processos_semelhantes(
    conn: sqlite3.Connection,
    *,
    texto_busca: str = "",
    assunto: str = "",
    interessado: str = "",
    trecho: str = "",
    excluir_processo_id: int | None = None,
    excluir_nup: str = "",
    limite: int = 5,
) -> list[dict]:
    """Localiza processos já catalogados com assunto, interessado ou tema semelhantes via FTS5."""
    termos = _extrair_termos_relevantes(texto_busca, interessado, assunto, trecho, limite=12)
    if not termos:
        return []

    fts_or = " OR ".join(f'"{t}"*' for t in termos)
    try:
        fts_rows = conn.execute(
            """
            SELECT
                rowid AS id,
                bm25(processos_fts, 20.0, 20.0, 14.0, 8.0, 8.0, 4.0, 4.0, 3.0, 2.0, 1.0) AS score
            FROM processos_fts
            WHERE processos_fts MATCH ?
            ORDER BY score ASC
            LIMIT 40
            """,
            (fts_or,),
        ).fetchall()
    except sqlite3.OperationalError:
        return []

    if not fts_rows:
        return []

    scores_bm25 = {int(r["id"]): float(r["score"]) for r in fts_rows}
    candidato_ids = [
        pid for pid in scores_bm25.keys()
        if excluir_processo_id is None or pid != int(excluir_processo_id)
    ]
    if not candidato_ids:
        return []

    placeholders = ",".join("?" for _ in candidato_ids)
    rows = conn.execute(
        f"""
        SELECT
            p.id, p.nup, p.resumo_gabinete, p.assunto, p.interessado, p.trecho_sugerido,
            p.categoria_interna, p.status, p.prioridade, p.eh_hc, p.origem_tipo, p.prazo, p.responsavel_id,
            COALESCE(r.nome_completo, '') AS responsavel_nome
        FROM processos p
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        WHERE p.id IN ({placeholders})
        """,
        candidato_ids,
    ).fetchall()

    nup_norm_excluir = excluir_nup.strip()
    mapa_etiq = mapa_etiquetas_por_processos(conn, [int(r["id"]) for r in rows])
    termos_set = set(termos)

    ranqueados: list[tuple[tuple[int, float, int], dict]] = []
    for r in rows:
        pid = int(r["id"])
        if nup_norm_excluir and str(r["nup"]) == nup_norm_excluir:
            continue

        nucleo_txt = " ".join(
            [
                str(r["resumo_gabinete"] or ""),
                str(r["interessado"] or ""),
                str(r["assunto"] or ""),
                str(r["categoria_interna"] or ""),
            ]
        )
        resumo_int_txt = _remover_acentos(
            f"{r['resumo_gabinete'] or ''} {r['interessado'] or ''}"
        )
        tokens_cand = set(
            tok
            for tok in re.findall(r"\w+", _remover_acentos(f"{nucleo_txt} {r['trecho_sugerido'] or ''}"), flags=re.UNICODE)
            if len(tok) >= 4
        )

        # Verifica correspondência exata ou por prefixo >= 4
        comuns = [
            t for t in termos
            if t in tokens_cand or any(tc.startswith(t) for tc in tokens_cand)
        ]
        fortes = [t for t in comuns if len(t) >= 6 and t in resumo_int_txt]

        if len(termos_set) >= 2:
            if len(comuns) < 2 and not fortes:
                continue
        else:
            if not comuns:
                continue

        bm25_score = scores_bm25.get(pid, 0.0)
        peso_rank = (len(comuns) * 10) + (len(fortes) * 5)
        item = {
            "id": pid,
            "nup": str(r["nup"]),
            "titulo": str(r["resumo_gabinete"] or r["assunto"]),
            "resumo_gabinete": str(r["resumo_gabinete"] or ""),
            "assunto": str(r["assunto"] or ""),
            "interessado": str(r["interessado"] or ""),
            "status": str(r["status"]),
            "status_label": STATUS_LABELS.get(str(r["status"]), str(r["status"])),
            "prioridade": str(r["prioridade"]),
            "eh_hc": bool(r["eh_hc"]),
            "origem_tipo": str(r["origem_tipo"] or ""),
            "prazo": r["prazo"],
            "responsavel_id": int(r["responsavel_id"]) if r["responsavel_id"] is not None else None,
            "responsavel_nome": str(r["responsavel_nome"] or ""),
            "etiquetas": [{"nome": e["nome"], "cor": e["cor"]} for e in mapa_etiq.get(pid, [])],
            "termos_comuns": comuns[:5],
        }
        ranqueados.append(((-peso_rank, bm25_score, -pid), item))

    ranqueados.sort(key=lambda pair: pair[0])
    return [pair[1] for pair in ranqueados[:limite]]


def contar_distribuidos_hoje(conn: sqlite3.Connection) -> int:
    hoje = hoje_iso()
    row = conn.execute(
        "SELECT COUNT(*) FROM processos WHERE substr(COALESCE(distribuido_em, ''), 1, 10) = ?",
        (hoje,),
    ).fetchone()
    return int(row[0]) if row else 0


def obter_processo_detalhe(conn: sqlite3.Connection, processo_id: int) -> dict | None:
    hoje = hoje_iso()
    row = conn.execute(
        """
        SELECT
            p.*,
            r.nome_completo AS responsavel_nome,
            ur.nome_completo AS ultimo_responsavel_nome,
            c.nome_completo AS criado_por_nome,
            CASE
                WHEN p.status != 'CONCLUIDO' AND p.prazo IS NOT NULL AND p.prazo != '' AND p.prazo < ? THEN 1
                ELSE 0
            END AS esta_atrasado
        FROM processos p
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        LEFT JOIN usuarios ur ON ur.id = p.ultimo_responsavel_id
        LEFT JOIN usuarios c ON c.id = p.criado_por_id
        WHERE p.id = ?
        """,
        (hoje, processo_id),
    ).fetchone()
    if row is None:
        return None

    proc = dict(row)
    arquivos = conn.execute(
        """
        SELECT pa.*, u.nome_completo AS enviado_por_nome
        FROM processo_arquivos pa
        LEFT JOIN usuarios u ON u.id = pa.enviado_por_id
        WHERE pa.processo_id = ?
        ORDER BY pa.versao DESC
        """,
        (processo_id,),
    ).fetchall()
    historico = conn.execute(
        """
        SELECT a.*, u.nome_completo AS usuario_nome
        FROM auditoria a
        LEFT JOIN usuarios u ON u.id = a.usuario_id
        WHERE a.processo_id = ?
        ORDER BY a.id DESC
        """,
        (processo_id,),
    ).fetchall()

    resp_hist = conn.execute(
        """
        SELECT h.*, u.nome_completo AS usuario_atual_nome
        FROM processo_responsaveis_historico h
        LEFT JOIN usuarios u ON u.id = h.responsavel_id
        WHERE h.processo_id = ?
        ORDER BY h.id ASC
        """,
        (processo_id,),
    ).fetchall()

    proc["arquivos"] = [dict(a) for a in arquivos]
    proc["historico"] = [dict(h) for h in historico]
    proc["historico_responsaveis"] = [dict(r) for r in resp_hist]
    proc["etiquetas"] = obter_etiquetas_processo(conn, processo_id)
    proc["relacionados"] = listar_processos_relacionados(conn, processo_id)
    proc["despacho_ativo"] = obter_despacho_ativo_processo(conn, processo_id)
    proc["despachos"] = listar_despachos_processo(conn, processo_id)
    return proc


def obter_arquivo_processo(
    conn: sqlite3.Connection, settings: Settings, processo_id: int, arquivo_id: int | None = None
) -> tuple[dict, Path] | None:
    if arquivo_id is not None:
        row = conn.execute(
            "SELECT * FROM processo_arquivos WHERE id = ? AND processo_id = ?",
            (arquivo_id, processo_id),
        ).fetchone()
    else:
        row = conn.execute(
            "SELECT * FROM processo_arquivos WHERE processo_id = ? ORDER BY versao DESC LIMIT 1",
            (processo_id,),
        ).fetchone()
    if row is None:
        return None

    alvo = _resolver_caminho_arquivo_salvo(settings, str(row["caminho_relativo"]))
    if alvo is None or not alvo.exists():
        return None
    return dict(row), alvo


def obter_resumo_painel(conn: sqlite3.Connection) -> dict:
    hoje_dt = agora_local().date()
    hoje = hoje_dt.isoformat()
    mes_atual = hoje[:7]
    em_48h = (hoje_dt + timedelta(days=2)).isoformat()
    row = conn.execute(
        """
        SELECT
            COUNT(*) AS total_processos,
            SUM(CASE WHEN status != 'CONCLUIDO' THEN 1 ELSE 0 END) AS total_abertos,
            SUM(CASE WHEN status = 'CONCLUIDO' THEN 1 ELSE 0 END) AS total_concluidos,
            SUM(CASE WHEN status = 'AGUARDANDO_DISTRIBUICAO' THEN 1 ELSE 0 END) AS aguardando_distribuicao,
            SUM(CASE WHEN status IN ('NA_FILA', 'EM_ANALISE', 'AGUARDANDO_RETORNO') THEN 1 ELSE 0 END) AS em_andamento,
            SUM(CASE WHEN status != 'CONCLUIDO' AND prioridade = 'URGENTE' THEN 1 ELSE 0 END) AS urgentes_abertos,
            SUM(CASE WHEN status != 'CONCLUIDO' AND eh_hc = 1 THEN 1 ELSE 0 END) AS hc_abertos,
            SUM(CASE WHEN status != 'CONCLUIDO' AND prazo IS NOT NULL AND prazo != '' AND prazo < ? THEN 1 ELSE 0 END) AS atrasados,
            SUM(CASE WHEN status != 'CONCLUIDO' AND prazo IS NOT NULL AND prazo != '' AND prazo >= ? AND prazo <= ? THEN 1 ELSE 0 END) AS vencendo_48h,
            SUM(CASE WHEN substr(criado_em, 1, 10) = ? THEN 1 ELSE 0 END) AS entradas_hoje,
            SUM(CASE WHEN status = 'CONCLUIDO' AND substr(COALESCE(concluido_em, ''), 1, 10) = ? THEN 1 ELSE 0 END) AS concluidos_hoje,
            SUM(CASE WHEN substr(criado_em, 1, 7) = ? THEN 1 ELSE 0 END) AS entradas_mes,
            SUM(CASE WHEN status = 'CONCLUIDO' AND substr(COALESCE(concluido_em, ''), 1, 7) = ? THEN 1 ELSE 0 END) AS concluidos_mes,
            SUM(CASE WHEN substr(criado_em, 1, 7) = ? AND origem_tipo = 'INTERNA' THEN 1 ELSE 0 END) AS internas_mes,
            SUM(CASE WHEN substr(criado_em, 1, 7) = ? AND origem_tipo = 'EXTERNA' THEN 1 ELSE 0 END) AS externas_mes,
            SUM(CASE WHEN status != 'CONCLUIDO' AND foi_retorno = 1 THEN 1 ELSE 0 END) AS retornos_abertos
        FROM processos
        """,
        (hoje, hoje, em_48h, hoje, hoje, mes_atual, mes_atual, mes_atual, mes_atual),
    ).fetchone()
    resumo = {k: int(row[k] or 0) for k in row.keys()} if row else {}
    desp_row = conn.execute(
        """
        SELECT
            SUM(CASE WHEN status = 'EM_TRANSITO' THEN 1 ELSE 0 END) AS despachos_em_transito,
            SUM(CASE WHEN status = 'EM_TRANSITO' AND prazo_retorno IS NOT NULL AND prazo_retorno != '' AND prazo_retorno < ? THEN 1 ELSE 0 END) AS despachos_atrasados
        FROM despachos_externos
        """,
        (hoje,),
    ).fetchone()
    resumo["despachos_em_transito"] = int(desp_row["despachos_em_transito"] or 0) if desp_row else 0
    resumo["despachos_atrasados"] = int(desp_row["despachos_atrasados"] or 0) if desp_row else 0
    return resumo


def listar_auditoria_recente(conn: sqlite3.Connection, limite: int = 120) -> list[dict]:
    rows = conn.execute(
        """
        SELECT a.*, u.nome_completo AS usuario_nome, p.nup AS processo_nup
        FROM auditoria a
        LEFT JOIN usuarios u ON u.id = a.usuario_id
        LEFT JOIN processos p ON p.id = a.processo_id
        ORDER BY a.id DESC
        LIMIT ?
        """,
        (limite,),
    ).fetchall()
    return [dict(r) for r in rows]


def listar_atualizacoes_pendentes(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        """
        SELECT
            ap.id,
            ap.processo_id,
            ap.nome_original,
            ap.num_paginas,
            ap.usou_ocr,
            ap.criado_em,
            p.nup,
            p.resumo_gabinete,
            p.assunto,
            p.status,
            COALESCE(r.nome_completo, '') AS responsavel_nome,
            COALESCE((SELECT MAX(pa.versao) FROM processo_arquivos pa WHERE pa.processo_id = p.id), 1) AS versao_atual
        FROM atualizacoes_pendentes ap
        JOIN processos p ON p.id = ap.processo_id
        LEFT JOIN usuarios r ON r.id = p.responsavel_id
        ORDER BY ap.id DESC
        """
    ).fetchall()
    return [dict(r) for r in rows]


def _resolver_caminho_pendente(settings: Settings, caminho_temp: str) -> Path:
    base = settings.pendentes_dir.resolve()
    alvo = (base / caminho_temp).resolve()
    if not alvo.is_relative_to(base):
        raise ValueError("Caminho de arquivo temporário inválido.")
    return alvo


def confirmar_atualizacao_pendente(
    conn: sqlite3.Connection,
    settings: Settings,
    pendente_id: int,
    ator_id: int,
    *,
    broker: NotificationBroker | None = None,
) -> dict:
    pend = conn.execute(
        "SELECT * FROM atualizacoes_pendentes WHERE id = ?",
        (pendente_id,),
    ).fetchone()
    if pend is None:
        raise ValueError("Solicitação de atualização não encontrada ou já processada.")

    existente = conn.execute(
        "SELECT * FROM processos WHERE id = ?",
        (int(pend["processo_id"]),),
    ).fetchone()
    if existente is None:
        raise ValueError("Processo original não encontrado.")

    caminho = _resolver_caminho_pendente(settings, str(pend["caminho_temp"]))
    if not caminho.is_file():
        raise ValueError("Arquivo temporário da atualização não está mais disponível.")
    pdf_bytes = caminho.read_bytes()

    dados_ext = json.loads(pend["dados_extraidos_json"] or "{}")
    dados_man = json.loads(pend["dados_manuais_json"] or "{}")

    resultado = _aplicar_atualizacao_processo_existente(
        conn,
        settings,
        existente=existente,
        pdf_bytes=pdf_bytes,
        nome_arquivo=str(pend["nome_original"]),
        sha256_hex=str(pend["sha256"]),
        usuario_id=ator_id,
        dados_extraidos=dados_ext,
        dados_manuais=dados_man,
        broker=broker,
    )

    conn.execute("DELETE FROM atualizacoes_pendentes WHERE id = ?", (pendente_id,))
    conn.commit()
    try:
        caminho.unlink(missing_ok=True)
    except OSError:
        pass
    return resultado


def cancelar_atualizacao_pendente(
    conn: sqlite3.Connection,
    settings: Settings,
    pendente_id: int,
) -> bool:
    pend = conn.execute(
        "SELECT id, caminho_temp FROM atualizacoes_pendentes WHERE id = ?",
        (pendente_id,),
    ).fetchone()
    if pend is None:
        return False
    try:
        caminho = _resolver_caminho_pendente(settings, str(pend["caminho_temp"]))
        caminho.unlink(missing_ok=True)
    except (ValueError, OSError):
        pass
    conn.execute("DELETE FROM atualizacoes_pendentes WHERE id = ?", (pendente_id,))
    conn.commit()
    return True


def excluir_processo(
    conn: sqlite3.Connection,
    settings: Settings,
    processo_id: int,
    ator_id: int,
    *,
    apenas_triagem_nova: bool = False,
) -> str:
    """Exclui um processo, seus vínculos FTS5 e PDFs em disco."""
    proc = conn.execute(
        "SELECT id, nup, assunto, resumo_gabinete, status, qtd_entradas FROM processos WHERE id = ?",
        (processo_id,),
    ).fetchone()
    if proc is None:
        raise ValueError("Processo não encontrado.")

    if apenas_triagem_nova and (
        str(proc["status"]) != "AGUARDANDO_DISTRIBUICAO" or int(proc["qtd_entradas"] or 1) > 1
    ):
        raise ValueError(
            "Apenas PDFs recém-enviados na fila de triagem podem ser descartados aqui. "
            "Para excluir processos já tramitados, solicite a um Administrador."
        )

    pendentes_temp = [
        str(r["caminho_temp"])
        for r in conn.execute(
            "SELECT caminho_temp FROM atualizacoes_pendentes WHERE processo_id = ?",
            (processo_id,),
        ).fetchall()
    ]
    pasta_pdf = (settings.pdfs_dir.resolve() / f"proc_{processo_id}").resolve()
    pasta_conc = (settings.concluidos_dir.resolve() / f"proc_{processo_id}").resolve()
    nup = str(proc["nup"])

    conn.execute("DELETE FROM processos_fts WHERE rowid = ?", (processo_id,))
    conn.execute("DELETE FROM processos WHERE id = ?", (processo_id,))
    acao = "DESCARTAR_TRIAGEM" if apenas_triagem_nova else "EXCLUIR_PROCESSO"
    desc = str(proc["resumo_gabinete"] or proc["assunto"] or "")
    registrar_auditoria(
        conn,
        None,
        ator_id,
        acao,
        f"Processo {nup} {'descartado da triagem' if apenas_triagem_nova else 'excluído do sistema'} ({desc})",
        {"processo_id_excluido": processo_id, "nup": nup},
    )
    conn.commit()

    if pasta_pdf.is_relative_to(settings.pdfs_dir.resolve()) and pasta_pdf.exists():
        shutil.rmtree(pasta_pdf, ignore_errors=True)
    if pasta_conc.is_relative_to(settings.concluidos_dir.resolve()) and pasta_conc.exists():
        shutil.rmtree(pasta_conc, ignore_errors=True)
    for nome_temp in pendentes_temp:
        try:
            caminho_temp = _resolver_caminho_pendente(settings, nome_temp)
            caminho_temp.unlink(missing_ok=True)
        except (ValueError, OSError):
            pass

    return nup
