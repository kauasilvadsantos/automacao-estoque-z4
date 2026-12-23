"""Leitura do Tiny para a cópia local. Nada aqui escreve no ERP."""

from __future__ import annotations

import sqlite3
import time

from .ajustes import (
    ENDPOINT_ESTOQUE, ENDPOINT_PRODUTO, ENDPOINT_PRODUTOS, LIMITE_PAGINAS, _CAND_NOME,
    _CAND_RESERVADO, _CAND_SALDO, _CAND_SKU,
)
from .banco import set_pai, upsert_produto
from .regras import (
    _buscar_local_profundo, _campo, _num, eh_kit, extrair_pai_id, extrair_variacoes_ids,
)


def listar_produtos_api(client) -> tuple[list[dict], bool]:
    """Retorna (produtos, listagem_completa). O 2º valor indica se TODAS as
    páginas foram lidas — necessário para poder limpar do cache o que sumiu."""
    produtos: list[dict] = []
    limit, offset = 100, 0
    completo = False
    for _ in range(LIMITE_PAGINAS):
        resp = client.get(ENDPOINT_PRODUTOS, {"limit": limit, "offset": offset})
        if client.ultima_resposta_bruta is None:
            client.ultima_resposta_bruta = resp
        itens = resp.get("itens", resp if isinstance(resp, list) else [])
        if not itens:
            completo = True
            break
        produtos.extend(itens)
        pag = resp.get("paginacao", {})
        total = pag.get("total")
        offset += limit
        if (total is not None and offset >= total) or len(itens) < limit:
            completo = True
            break
    return produtos, completo


def obter_estoque_api(client, pid: str) -> dict:
    return client.get(ENDPOINT_ESTOQUE.format(id=pid))


def obter_produto_api(client, pid: str) -> dict:
    return client.get(ENDPOINT_PRODUTO.format(id=pid))


def sincronizar_lista(client, con: sqlite3.Connection) -> int:
    """Só-leitura: puxa a lista de produtos e atualiza o cache (ignora kits).
    Com listagem completa, também remove do cache produtos excluídos no Tiny
    (evita peça 'fantasma' que dá erro 404 ao ler o saldo)."""
    produtos, completo = listar_produtos_api(client)
    contados = 0
    vistos: set[str] = set()
    for p in produtos:
        pid = p.get("id")
        if pid is None:
            continue
        if eh_kit(p):
            # kits não entram no app; se já estavam no cache, remove
            con.execute("DELETE FROM produtos WHERE id=?", (str(pid),))
            continue
        vistos.add(str(pid))
        saldo = _campo(p, _CAND_SALDO)
        reservado = _campo(p, _CAND_RESERVADO)
        upsert_produto(con, pid,
                       _campo(p, _CAND_SKU) or "",
                       _campo(p, _CAND_NOME) or "",
                       _buscar_local_profundo(p),     # localização (se vier na lista)
                       _num(saldo) if saldo is not None else None,
                       _num(reservado) if reservado is not None else None)
        # vínculo pai/variação, se a listagem já trouxer (senão o cadastro preenche)
        pai = extrair_pai_id(p)
        if pai:
            set_pai(con, str(pid), pai)
        for filho in extrair_variacoes_ids(p):
            set_pai(con, filho, str(pid))
        contados += 1
    # limpeza: o que está no cache mas não veio mais na listagem foi excluído
    # no Tiny. Só apaga com a listagem COMPLETA, para nunca perder dados por
    # causa de uma leitura truncada.
    if completo and vistos:
        existentes = {r["id"] for r in con.execute("SELECT id FROM produtos")}
        for sumido in (existentes - vistos):
            con.execute("DELETE FROM produtos WHERE id=?", (sumido,))
    con.commit()
    return contados


# -----------------------------------------------------------------------------
# Saldos em massa (API 2.0) — preenche TODOS os saldos em poucas páginas,
# em vez de um produto por vez. Usado quando o Token API v2 está configurado.
# -----------------------------------------------------------------------------
def aplicar_pagina_saldos_v2(con: sqlite3.Connection, produtos: list) -> int:
    """Grava no cache uma página de saldos da API v2. Retorna quantos casaram."""
    n = 0
    for item in produtos or []:
        p = item.get("produto") if isinstance(item, dict) else None
        if not isinstance(p, dict):
            continue
        pid = str(p.get("id") or "").strip()
        sku = str(p.get("codigo") or "").strip()
        if not pid and not sku:
            continue
        saldo = _num(p.get("saldo"))
        tem_reservado = p.get("saldoReservado") is not None
        reservado = _num(p.get("saldoReservado")) if tem_reservado else None
        loc = str(p.get("localizacao") or "").strip()

        campos = ["saldo=?"]
        valores: list = [saldo]
        if tem_reservado:               # sem a extensão de reservado, preserva o valor atual
            campos.append("reservado=?")
            valores.append(reservado)
        if loc:                         # só sobrescreve localização se veio preenchida
            campos.append("localizacao=?")
            valores.append(loc)
        sql = f"UPDATE produtos SET {', '.join(campos)} WHERE "
        cur = None
        if pid:
            cur = con.execute(sql + "id=?", (*valores, pid))
        if (cur is None or cur.rowcount == 0) and sku:
            cur = con.execute(sql + "sku=?", (*valores, sku))
        if cur is not None and cur.rowcount:
            n += 1
    return n


def baixar_saldos_v2(con: sqlite3.Connection, listar_fn, data_alteracao: str) -> int:
    """
    Percorre todas as páginas de lista.atualizacoes.estoque a partir de
    'data_alteracao' e atualiza o cache. listar_fn(data, pagina) -> retorno.
    Retorna o total de produtos atualizados.
    """
    pagina, total = 1, 0
    while True:
        ret = listar_fn(data_alteracao, pagina)
        produtos = ret.get("produtos") or []
        total += aplicar_pagina_saldos_v2(con, produtos)
        num_paginas = int(ret.get("numero_paginas") or 0)
        if not produtos or pagina >= num_paginas:
            break
        pagina += 1
        time.sleep(0.7)     # respiro entre páginas (limite da API v2)
    con.commit()
    return total
