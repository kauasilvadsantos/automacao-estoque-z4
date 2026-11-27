"""
estoque_z4.py
-------------
Controle de estoque da Z4 sobre o Tiny (API V3).

O QUE FAZ
  • Mostra os produtos (SKU, nome, localização, saldo) a partir de um cache LOCAL
    (SQLite), para achar a peça e lançar estoque com facilidade.
  • Movimenta estoque: Entrada (E), Saída (S) e Balanço (B), com observação.
  • Troca a localização do produto.
  • Sincroniza com o Tiny a cada 5 minutos — SOMENTE LEITURA.
  • A localização vem do CADASTRO do produto (não do estoque); o programa busca
    do cadastro e guarda no cache (uma vez), em segundo plano.

SEGURANÇA (regra de NUNCA ZERAR)
  • A sincronização automática só LÊ do Tiny. Nunca escreve.
  • Movimentações só com confirmação, mostrando o efeito e o JSON antes de enviar.
  • Balanço para 0 é BLOQUEADO. Saída que chegaria a 0 ou negativo é BLOQUEADA.

Arquivos: estoque_z4.py (este), tiny_api.py (cliente), estoque_z4.bat (atalho).
Criados ao usar: config_estoque_z4.json (login) e estoque_z4.db (cache).
"""

from __future__ import annotations

import os
import sys
import copy
import json
import time
import sqlite3
import threading
from datetime import datetime, timedelta
from typing import Any, Optional


# =============================================================================
# >>>>>>>>>>>>>>>>>  AJUSTES (confira no 'Ver JSON bruto')  <<<<<<<<<<<<<<<<<<<<
# =============================================================================
ENDPOINT_PRODUTOS = "/produtos"          # GET lista de produtos (paginada)
ENDPOINT_PRODUTO  = "/produtos/{id}"     # GET (cadastro completo) e PUT (localização)
ENDPOINT_ESTOQUE  = "/estoque/{id}"      # GET (ler saldo) e POST (lançar movimento)

_CAND_SKU       = ["sku", "codigo", "code"]
_CAND_NOME      = ["descricao", "nome", "name", "descricaoComplementar"]
_CAND_SALDO     = ["saldo", "saldoFisico", "estoqueAtual", "quantidade"]
_CAND_RESERVADO = ["saldoReservado", "reservado", "quantidadeReservada"]
_CAND_DISPONIVEL = ["disponivel", "saldoDisponivel", "quantidadeDisponivel"]
_CAND_LOCAL     = ["localizacao", "localizaçao", "localização", "local"]

INTERVALO_SYNC_MS = 5 * 60 * 1000        # 5 minutos
LIMITE_PAGINAS = 100
WORKERS_LOCAL = 2                        # buscas em paralelo ao preencher localizações
DICA_CELULA = "clique aqui"              # texto-guia nas células que a pessoa preenche


def _base_dir() -> str:
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


DB_PATH = os.path.join(_base_dir(), "estoque_z4.db")


# -----------------------------------------------------------------------------
# Lógica pura (sem rede, sem tela)
# -----------------------------------------------------------------------------
def _num(x: Any) -> float:
    if x is None or x == "":
        return 0.0
    if isinstance(x, (int, float)):
        return float(x)
    try:
        return float(str(x).replace(",", "."))
    except ValueError:
        return 0.0


def _campo(d: Any, candidatos: list[str]) -> Any:
    if not isinstance(d, dict):
        return None
    for c in candidatos:
        if c in d and d[c] not in (None, "", []):
            return d[c]
    return None


def _buscar_local_profundo(obj: Any, _prof: int = 0) -> Optional[str]:
    """Procura 'localizacao' em qualquer nível do JSON (cadastro pode ser aninhado)."""
    if _prof > 6 or obj is None:
        return None
    if isinstance(obj, dict):
        for c in _CAND_LOCAL:
            v = obj.get(c)
            if isinstance(v, str) and v.strip():
                return v.strip()
        for v in obj.values():
            r = _buscar_local_profundo(v, _prof + 1)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _buscar_local_profundo(v, _prof + 1)
            if r:
                return r
    return None


def _encontrar_caminho(obj: Any, chaves: list[str], _p: int = 0) -> Optional[list]:
    """Acha o caminho (lista de chaves) até o campo de localização no cadastro."""
    if _p > 6 or not isinstance(obj, dict):
        return None
    for c in chaves:
        if c in obj and isinstance(obj[c], str):
            return [c]
    for k, v in obj.items():
        if isinstance(v, dict):
            sub = _encontrar_caminho(v, chaves, _p + 1)
            if sub:
                return [k] + sub
    return None


def montar_corpo_no_caminho(caminho: list, valor: Any) -> dict:
    """Monta um JSON aninhado seguindo o caminho. Ex: ['a','b'] -> {'a': {'b': valor}}."""
    corpo: dict = {}
    cur = corpo
    for k in caminho[:-1]:
        cur[k] = {}
        cur = cur[k]
    cur[caminho[-1]] = valor
    return corpo


def montar_put_localizacao(detalhe: dict, caminho: list, novo: str) -> dict:
    """
    Recebe o CADASTRO COMPLETO (do GET), troca só a localização no caminho indicado
    e devolve o objeto inteiro para o PUT — assim os campos obrigatórios vão junto.
    Por segurança (regra de nunca zerar), remove campos de saldo para não mexer no estoque.
    """
    corpo = copy.deepcopy(detalhe) if isinstance(detalhe, dict) else {}
    cur = corpo
    for k in caminho[:-1]:
        if not isinstance(cur.get(k), dict):
            cur[k] = {}
        cur = cur[k]
    cur[caminho[-1]] = novo
    est = corpo.get("estoque")
    if isinstance(est, dict):
        for campo_saldo in ("quantidade", "saldo", "saldoReservado", "reservado", "depositos"):
            est.pop(campo_saldo, None)
    return corpo


def extrair_estoque(estoque: dict) -> tuple[float, float, float]:
    """
    Retorna (físico, reservado, disponível) de uma resposta de estoque do Tiny.
    Pega os campos no nível raiz e, se vierem só por depósito, soma os depósitos.
    Se 'disponível' não vier, calcula físico - reservado.
    """
    if not isinstance(estoque, dict):
        return 0.0, 0.0, 0.0
    fisico = _campo(estoque, _CAND_SALDO)
    reservado = _campo(estoque, _CAND_RESERVADO)
    disponivel = _campo(estoque, _CAND_DISPONIVEL)

    if isinstance(estoque.get("depositos"), list) and (
            fisico is None or reservado is None or disponivel is None):
        sf = sr = sd = 0.0
        tem_f = tem_r = tem_d = False
        for item in estoque["depositos"]:
            dep = item.get("deposito", item) if isinstance(item, dict) else {}
            if not isinstance(dep, dict):
                continue
            if str(dep.get("desconsiderar", "N")).upper() == "S":
                continue
            vf, vr, vd = (_campo(dep, _CAND_SALDO), _campo(dep, _CAND_RESERVADO),
                          _campo(dep, _CAND_DISPONIVEL))
            if vf is not None:
                sf += _num(vf); tem_f = True
            if vr is not None:
                sr += _num(vr); tem_r = True
            if vd is not None:
                sd += _num(vd); tem_d = True
        if fisico is None and tem_f:
            fisico = sf
        if reservado is None and tem_r:
            reservado = sr
        if disponivel is None and tem_d:
            disponivel = sd

    fisico = _num(fisico)
    reservado = _num(reservado)
    disponivel = (fisico - reservado) if disponivel is None else _num(disponivel)
    return fisico, reservado, disponivel


def extrair_saldos(estoque: dict) -> tuple[float, float]:
    """Compatibilidade: retorna (físico, reservado)."""
    fisico, reservado, _disp = extrair_estoque(estoque)
    return fisico, reservado


def extrair_saldo_cadastro(cadastro: dict) -> Optional[float]:
    """
    Lê o saldo (quantidade física) de dentro do CADASTRO do produto (GET /produtos/{id}),
    onde fica em estoque.quantidade. Retorna None se não encontrar.
    Serve para preencher a coluna 'Saldo' da lista reaproveitando a busca do cadastro.
    """
    if not isinstance(cadastro, dict):
        return None
    est = cadastro.get("estoque")
    if isinstance(est, dict):
        v = _campo(est, _CAND_SALDO)
        if v is not None:
            return _num(v)
    v = _campo(cadastro, _CAND_SALDO)
    return _num(v) if v is not None else None


def extrair_depositos(estoque: dict) -> list[dict]:
    saida = []
    if isinstance(estoque, dict) and isinstance(estoque.get("depositos"), list):
        for item in estoque["depositos"]:
            dep = item.get("deposito", item) if isinstance(item, dict) else {}
            if not isinstance(dep, dict):
                continue
            saida.append({
                "nome": dep.get("nome") or dep.get("descricao") or "Depósito",
                "id": dep.get("id") or dep.get("idDeposito"),
                "saldo": _num(_campo(dep, _CAND_SALDO)),
            })
    return saida


# Campos de custo no cadastro (ajuste aqui se a sua conta usar outro nome)
_CAND_CUSTO = ["precoCusto"]


def extrair_custo(cadastro: dict) -> float:
    """
    Lê o valor unitário (preço de custo) cadastrado do produto.
    Retorna 0 se o produto não tiver custo cadastrado.
    Procura em precos.precoCusto e, se não houver, no nível raiz.
    """
    if not isinstance(cadastro, dict):
        return 0.0
    precos = cadastro.get("precos")
    fontes = [precos, cadastro]
    for fonte in fontes:
        if isinstance(fonte, dict):
            v = _campo(fonte, _CAND_CUSTO)
            if v not in (None, ""):
                return _num(v)
    return 0.0


def validar_movimento(tipo: str, quantidade: Optional[float],
                      saldo_atual: Optional[float]) -> tuple[bool, str, Optional[float]]:
    """Trava de segurança (NUNCA ZERAR). Retorna (ok, mensagem, novo_saldo)."""
    if quantidade is None:
        return False, "Informe a quantidade.", None
    if quantidade < 0:
        return False, "Quantidade não pode ser negativa.", None

    if tipo == "B":
        if quantidade == 0:
            return (False, "Balanço para 0 é BLOQUEADO por segurança (nunca zerar a peça). "
                           "Se precisa baixar unidades específicas, use Saída.", None)
        return True, "", float(quantidade)

    if quantidade == 0:
        return False, "Quantidade deve ser maior que zero.", None
    if tipo == "E":
        return True, "", _num(saldo_atual) + float(quantidade)
    if tipo == "S":
        if saldo_atual is None:
            return (False, "Não sei o saldo atual desta peça — clique nela para ler o saldo "
                           "antes de dar saída.", None)
        novo = _num(saldo_atual) - float(quantidade)
        if novo < 0:
            return (False, f"Saída ({quantidade:g}) é maior que o saldo atual ({_num(saldo_atual):g}). "
                           "BLOQUEADO para não deixar estoque negativo.", None)
        if novo == 0:
            return (False, "Essa saída ZERARIA o estoque desta peça. BLOQUEADO pela regra "
                           "de nunca zerar.", None)
        return True, "", novo
    return False, "Tipo de movimento inválido.", None


def montar_corpo_movimento(tipo: str, quantidade: float, deposito_id: Any,
                           observacao: str, preco: Optional[float] = None) -> dict:
    corpo: dict = {
        "tipo": tipo,
        "quantidade": float(quantidade),
        "data": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "precoUnitario": float(preco) if preco not in (None, "") else 0.0,
        "observacoes": observacao or "",
    }
    if deposito_id:
        corpo["deposito"] = {"id": str(deposito_id)}
    return corpo


def compor_observacao(observacao: str, operador: str) -> str:
    """
    Anexa o nome do operador na observação.
    Ex.: ('Entrada de nota 2888', 'AMAURI') -> 'Entrada de nota 2888 - AMAURI'.
    Se a observação estiver vazia, usa só o nome. Não duplica se já terminar com o nome.
    """
    obs = (observacao or "").strip()
    nome = (operador or "").strip()
    if not nome:
        return obs
    if not obs:
        return nome
    if obs.upper().endswith(nome.upper()):
        return obs
    return f"{obs} - {nome}"


# -----------------------------------------------------------------------------
# Cache local (SQLite)
# -----------------------------------------------------------------------------
def conectar_db() -> sqlite3.Connection:
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    # WAL: leitura e escrita simultâneas de várias threads sem "database is locked"
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA busy_timeout=10000")
    except sqlite3.Error:
        pass
    con.execute("""CREATE TABLE IF NOT EXISTS produtos (
        id TEXT PRIMARY KEY, sku TEXT, nome TEXT, localizacao TEXT,
        saldo REAL, reservado REAL, atualizado_em TEXT, pai_id TEXT)""")
    # migração: caches antigos não têm a coluna pai_id
    cols = {r["name"] for r in con.execute("PRAGMA table_info(produtos)")}
    if "pai_id" not in cols:
        con.execute("ALTER TABLE produtos ADD COLUMN pai_id TEXT")
    con.execute("""CREATE TABLE IF NOT EXISTS movimentos (
        id INTEGER PRIMARY KEY AUTOINCREMENT, quando TEXT, produto_id TEXT, sku TEXT,
        tipo TEXT, quantidade REAL, deposito TEXT, observacao TEXT, status TEXT, detalhe TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS lotes_concluidos (
        id INTEGER PRIMARY KEY AUTOINCREMENT, quando TEXT, tipo TEXT, descricao TEXT,
        operador TEXT, total INTEGER, ok INTEGER, resumo TEXT)""")
    con.execute("""CREATE TABLE IF NOT EXISTS lotes_rascunho (
        tipo TEXT PRIMARY KEY, dados TEXT, atualizado_em TEXT)""")
    con.commit()
    return con


# -----------------------------------------------------------------------------
# Histórico e rascunhos de lotes
# -----------------------------------------------------------------------------
def salvar_rascunho_db(con, tipo: str, dados: Optional[dict]) -> None:
    """Guarda (ou apaga, se vazio) o rascunho de um lote em andamento."""
    if dados:
        con.execute(
            "INSERT INTO lotes_rascunho (tipo, dados, atualizado_em) VALUES (?,?,?) "
            "ON CONFLICT(tipo) DO UPDATE SET dados=excluded.dados, "
            "atualizado_em=excluded.atualizado_em",
            (tipo, json.dumps(dados, ensure_ascii=False),
             datetime.now().isoformat(timespec="seconds")))
    else:
        con.execute("DELETE FROM lotes_rascunho WHERE tipo=?", (tipo,))
    con.commit()


def carregar_rascunho_db(con, tipo: str) -> Optional[dict]:
    r = con.execute("SELECT dados FROM lotes_rascunho WHERE tipo=?", (tipo,)).fetchone()
    if r and r["dados"]:
        try:
            return json.loads(r["dados"])
        except Exception:
            return None
    return None


def registrar_lote_db(con, tipo: str, descricao: str, operador: str,
                      total: int, ok: int, resumo: list) -> None:
    con.execute(
        "INSERT INTO lotes_concluidos (quando, tipo, descricao, operador, total, ok, resumo) "
        "VALUES (?,?,?,?,?,?,?)",
        (datetime.now().isoformat(timespec="seconds"), tipo, descricao, operador or "",
         total, ok, json.dumps(resumo, ensure_ascii=False)))
    con.commit()


def listar_lotes_db(con, limite: int = 200) -> list:
    return con.execute("SELECT * FROM lotes_concluidos ORDER BY id DESC LIMIT ?",
                       (limite,)).fetchall()


def upsert_produto(con: sqlite3.Connection, pid: str, sku: str, nome: str,
                   localizacao: Optional[str], saldo: Optional[float],
                   reservado: Optional[float]) -> None:
    atual = con.execute("SELECT localizacao, saldo, reservado FROM produtos WHERE id=?",
                        (pid,)).fetchone()
    if atual:
        if localizacao is None:
            localizacao = atual["localizacao"]
        if saldo is None:
            saldo = atual["saldo"]
        if reservado is None:
            reservado = atual["reservado"]
    con.execute("""INSERT INTO produtos (id, sku, nome, localizacao, saldo, reservado, atualizado_em)
        VALUES (?,?,?,?,?,?,?)
        ON CONFLICT(id) DO UPDATE SET sku=excluded.sku, nome=excluded.nome,
            localizacao=excluded.localizacao, saldo=excluded.saldo,
            reservado=excluded.reservado, atualizado_em=excluded.atualizado_em""",
        (str(pid), sku or "", nome or "", localizacao, saldo, reservado,
         datetime.now().isoformat(timespec="seconds")))


def buscar_produtos(con: sqlite3.Connection, filtro: str = "", limite: int = 5000) -> list:
    filtro = (filtro or "").strip()
    if filtro:
        like = f"%{filtro}%"
        return con.execute("SELECT * FROM produtos WHERE (sku LIKE ? OR nome LIKE ? OR "
                          "localizacao LIKE ?) AND sku NOT LIKE '% + %' "
                          "ORDER BY nome LIMIT ?",
                          (like, like, like, limite)).fetchall()
    return con.execute("SELECT * FROM produtos WHERE sku NOT LIKE '% + %' "
                       "ORDER BY nome LIMIT ?", (limite,)).fetchall()


# Identificação de KIT (combinação de outras peças): o app ignora kits, pois não
# precisam de estoque/localização próprios. Sinais: campo de classe = "K", ou lista
# de componentes, ou o SKU juntando peças com " + " (padrão do Olist/Tiny).
_CAND_CLASSE = ["tipo", "classe_produto", "classeProduto", "tipoItem", "classe"]
_VALORES_KIT = {"K", "KIT"}


def eh_kit(produto: dict) -> bool:
    """True se o produto for um kit (não deve aparecer no app)."""
    if not isinstance(produto, dict):
        return False
    for k in _CAND_CLASSE:
        v = produto.get(k)
        if isinstance(v, str) and v.strip().upper() in _VALORES_KIT:
            return True
    for k in ("kit", "kits", "composicao", "itensKit"):
        v = produto.get(k)
        if isinstance(v, list) and len(v) > 0:
            return True
    if " + " in str(produto.get("sku") or ""):
        return True
    return False


# Vínculo pai<->variação (Tiny V3): a variação tem "produtoPai" apontando para o
# id do pai; o pai tem um array "variacoes" com os filhos (cada um com id/sku).
_CAND_PAI = ["produtoPai", "idProdutoPai", "produto_pai", "paiId", "idPai"]


def extrair_pai_id(produto: dict) -> Optional[str]:
    """Id do produto pai (quando o item é uma variação); senão None."""
    if not isinstance(produto, dict):
        return None
    for k in _CAND_PAI:
        v = produto.get(k)
        if not v:
            continue
        if isinstance(v, dict):
            if v.get("id"):
                return str(v["id"])
        elif isinstance(v, (int, str)):
            return str(v)
    return None


def extrair_variacoes_ids(produto: dict) -> list:
    """Ids das variações listadas no cadastro do pai (array 'variacoes')."""
    out = []
    if not isinstance(produto, dict):
        return out
    vs = produto.get("variacoes") or produto.get("variations") or []
    if isinstance(vs, list):
        for it in vs:
            if isinstance(it, dict) and it.get("id"):
                out.append(str(it["id"]))
    return out


def set_pai(con: sqlite3.Connection, filho_id: str, pai_id: Optional[str]) -> None:
    """Grava o id do pai de uma variação no cache (se o filho existir lá)."""
    if not filho_id:
        return
    con.execute("UPDATE produtos SET pai_id=? WHERE id=?", (pai_id, str(filho_id)))


def registrar_movimento(con, produto_id, sku, tipo, quantidade, deposito, observacao,
                        status, detalhe) -> None:
    con.execute("""INSERT INTO movimentos
        (quando, produto_id, sku, tipo, quantidade, deposito, observacao, status, detalhe)
        VALUES (?,?,?,?,?,?,?,?,?)""",
        (datetime.now().isoformat(timespec="seconds"), str(produto_id), sku, tipo,
         float(quantidade), deposito or "", observacao or "", status, detalhe or ""))
    con.commit()


# -----------------------------------------------------------------------------
# Acesso à API (leitura)
# -----------------------------------------------------------------------------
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


# -----------------------------------------------------------------------------
# Estilo da interface (temas claro e escuro)
# -----------------------------------------------------------------------------
PALETA_CLARA = {
    "BG": "#f1f4f9", "CARD": "#ffffff", "PRIMARY": "#2563eb", "PRIMARY_D": "#1d4ed8",
    "TEXT": "#0f172a", "MUTED": "#64748b", "BORDER": "#dbe2ea", "SUCCESS": "#059669",
    "DANGER": "#dc2626", "ROW_ALT": "#f6f8fc", "ZERO": "#fde8e8", "HEAD": "#e6ebf2",
    "BTN": "#e2e8f0", "BTN_ACTIVE": "#cbd5e1", "TAB_BG": "#e6ebf2", "HEAD_ACTIVE": "#d3dbe6",
    "ACCENT_FG": "#ffffff", "ACCENT_DIS_BG": "#9db4f0", "ACCENT_DIS_FG": "#eef1f5",
    "SEL_FG": "#ffffff", "TREE_OK": "#d9f5e5", "STATUS_BG": "#e6ebf2",
}

PALETA_ESCURA = {
    "BG": "#171a21", "CARD": "#21242d", "PRIMARY": "#3b82f6", "PRIMARY_D": "#2563eb",
    "TEXT": "#e6e8eb", "MUTED": "#9aa1ac", "BORDER": "#343947", "SUCCESS": "#34d399",
    "DANGER": "#f87171", "ROW_ALT": "#262a34", "ZERO": "#4a2326", "HEAD": "#2a2e39",
    "BTN": "#33363f", "BTN_ACTIVE": "#3f424c", "TAB_BG": "#1c1f27", "HEAD_ACTIVE": "#3a3d46",
    "ACCENT_FG": "#ffffff", "ACCENT_DIS_BG": "#37425e", "ACCENT_DIS_FG": "#9aa1ac",
    "SEL_FG": "#ffffff", "TREE_OK": "#1f3a2a", "STATUS_BG": "#1c1f27",
}


def paleta_do_modo(modo: str) -> dict:
    return dict(PALETA_ESCURA if str(modo).lower() == "escuro" else PALETA_CLARA)


# fonte com fallback: Segoe UI no Windows; em outros sistemas usa a melhor disponível
_FONTE_UI = None
_FONTE_MONO = None


def fonte_ui(root=None) -> str:
    global _FONTE_UI
    if _FONTE_UI is None:
        import tkinter.font as tkfont
        fams = set(tkfont.families(root))
        _FONTE_UI = next((f for f in ("Segoe UI", "Noto Sans", "DejaVu Sans")
                          if f in fams), "TkDefaultFont")
    return _FONTE_UI


def fonte_mono(root=None) -> str:
    global _FONTE_MONO
    if _FONTE_MONO is None:
        import tkinter.font as tkfont
        fams = set(tkfont.families(root))
        _FONTE_MONO = next((f for f in ("Consolas", "Cascadia Mono", "DejaVu Sans Mono",
                                        "Courier New") if f in fams), "TkFixedFont")
    return _FONTE_MONO


def configurar_estilo(root, C: dict):
    """Aplica (ou re-aplica) os estilos ttk usando a paleta C."""
    from tkinter import ttk
    st = ttk.Style(root)
    try:
        st.theme_use("clam")
    except Exception:
        pass
    root.configure(bg=C["BG"])
    fam = fonte_ui(root)
    base = (fam, 10)
    st.configure(".", background=C["BG"], foreground=C["TEXT"], font=base)
    st.configure("TFrame", background=C["BG"])
    st.configure("Card.TFrame", background=C["CARD"])
    st.configure("TLabel", background=C["BG"], foreground=C["TEXT"], font=base)
    st.configure("Muted.TLabel", background=C["BG"], foreground=C["MUTED"])
    st.configure("Title.TLabel", background=C["BG"], foreground=C["TEXT"], font=(fam, 11, "bold"))
    st.configure("OK.TLabel", background=C["BG"], foreground=C["SUCCESS"], font=(fam, 10, "bold"))
    st.configure("TLabelframe", background=C["BG"], bordercolor=C["BORDER"],
                 relief="solid", borderwidth=1)
    st.configure("TLabelframe.Label", background=C["BG"], foreground=C["MUTED"],
                 font=(fam, 10, "bold"))
    st.configure("TEntry", fieldbackground=C["CARD"], foreground=C["TEXT"],
                 insertcolor=C["TEXT"], bordercolor=C["BORDER"], padding=5,
                 lightcolor=C["BORDER"], darkcolor=C["BORDER"])
    # campo desabilitado (ex.: preço já cadastrado) com cor coerente nos 2 temas
    st.map("TEntry", fieldbackground=[("disabled", C["BTN"])],
           foreground=[("disabled", C["MUTED"])])
    st.configure("TCombobox", fieldbackground=C["CARD"], foreground=C["TEXT"], padding=5,
                 arrowcolor=C["TEXT"], bordercolor=C["BORDER"],
                 lightcolor=C["BORDER"], darkcolor=C["BORDER"])
    # combobox "readonly" (a usada nos depósitos) com as cores certas nos 2 temas
    st.map("TCombobox",
           fieldbackground=[("readonly", C["CARD"]), ("disabled", C["BTN"])],
           foreground=[("readonly", C["TEXT"]), ("disabled", C["MUTED"])])
    st.configure("TRadiobutton", background=C["BG"], foreground=C["TEXT"], font=base)
    st.map("TRadiobutton", background=[("active", C["BG"])])
    # botões
    st.configure("TButton", background=C["BTN"], foreground=C["TEXT"], font=base,
                 padding=(13, 8), borderwidth=0, focuscolor=C["BG"])
    st.map("TButton", background=[("active", C["BTN_ACTIVE"])])
    st.configure("Accent.TButton", background=C["PRIMARY"], foreground=C["ACCENT_FG"],
                 padding=(15, 9), font=(fam, 10, "bold"))
    st.map("Accent.TButton",
           background=[("active", C["PRIMARY_D"]), ("disabled", C["ACCENT_DIS_BG"])],
           foreground=[("disabled", C["ACCENT_DIS_FG"])])
    # botão de ação destrutiva (Limpar/Descartar): texto vermelho, discreto
    st.configure("Danger.TButton", background=C["BTN"], foreground=C["DANGER"],
                 padding=(13, 8), borderwidth=0, focuscolor=C["BG"])
    st.map("Danger.TButton", background=[("active", C["BTN_ACTIVE"])])
    # notebook
    st.configure("TNotebook", background=C["BG"], borderwidth=0, tabmargins=(8, 8, 8, 0),
                 bordercolor=C["BORDER"], lightcolor=C["BG"], darkcolor=C["BG"])
    st.configure("TNotebook.Tab", background=C["TAB_BG"], foreground=C["MUTED"],
                 padding=(8, 9), font=(fam, 10, "bold"), borderwidth=0)
    st.map("TNotebook.Tab", background=[("selected", C["CARD"])],
           foreground=[("selected", C["PRIMARY"])],
           lightcolor=[("selected", C["CARD"])], darkcolor=[("selected", C["CARD"])])
    # treeview
    st.configure("Treeview", background=C["CARD"], fieldbackground=C["CARD"],
                 foreground=C["TEXT"], rowheight=32, font=base, borderwidth=0,
                 lightcolor=C["BORDER"], darkcolor=C["BORDER"], bordercolor=C["BORDER"])
    st.configure("Treeview.Heading", background=C["HEAD"], foreground=C["TEXT"],
                 font=(fam, 10, "bold"), padding=8, relief="flat")
    st.map("Treeview.Heading", background=[("active", C["HEAD_ACTIVE"])])
    st.map("Treeview", background=[("selected", C["PRIMARY"])],
           foreground=[("selected", C["SEL_FG"])])
    # popup interno da combobox (Listbox) segue o tema
    # barras de rolagem acompanham o tema (o clam usa o estilo base TScrollbar)
    st.configure("TScrollbar", background=C["BTN"], troughcolor=C["BG"],
                 bordercolor=C["BG"], arrowcolor=C["MUTED"],
                 lightcolor=C["BTN"], darkcolor=C["BTN"], relief="flat")
    st.map("TScrollbar",
           background=[("active", C["BTN_ACTIVE"]), ("pressed", C["BTN_ACTIVE"])])
    root.option_add("*TCombobox*Listbox.background", C["CARD"])
    root.option_add("*TCombobox*Listbox.foreground", C["TEXT"])
    root.option_add("*TCombobox*Listbox.selectBackground", C["PRIMARY"])
    root.option_add("*TCombobox*Listbox.selectForeground", C["SEL_FG"])
    return st


# -----------------------------------------------------------------------------
# Interface
# -----------------------------------------------------------------------------
def main() -> None:
    import tiny_api as ta
    import tkinter as tk
    from tkinter import ttk, messagebox, simpledialog
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import json

    config = ta.Config.carregar()
    client = ta.TinyClient(config)
    client.log_path = os.path.join(_base_dir(), "log_estoque_z4.txt")
    con = conectar_db()

    root = tk.Tk()
    root.title("Estoque Z4 — Tiny")
    root.geometry("1100x730")
    root.minsize(980, 640)
    C = paleta_do_modo(config.tema)
    configurar_estilo(root, C)

    status_var = tk.StringVar(value="Pronto.")
    sync_var = tk.StringVar(value="sincronização: nunca")
    operador_var = tk.StringVar()
    estado = {"produto_sel": None, "depositos": [], "saldo_live": None,
              "sincronizando": False, "backfill": False,
              "sel_gen": 0, "busca_gen": 0, "busca_timer": None}

    def set_status(m):
        status_var.set(m)

    def visor_texto(win, conteudo, wrap="none", ver_fim=False):
        """Área de texto somente-leitura com rolagem vertical E horizontal,
        seguindo o tema. Retorna o widget de texto."""
        quadro = ttk.Frame(win)
        quadro.pack(fill="both", expand=True, padx=10, pady=(10, 6))
        t = tk.Text(quadro, wrap=wrap, font=(fonte_mono(), 9), bg=C["CARD"], fg=C["TEXT"],
                    insertbackground=C["TEXT"], borderwidth=1, relief="solid")
        vs = ttk.Scrollbar(quadro, orient="vertical", command=t.yview)
        t.configure(yscrollcommand=vs.set)
        if wrap == "none":
            hs = ttk.Scrollbar(quadro, orient="horizontal", command=t.xview)
            t.configure(xscrollcommand=hs.set)
            hs.pack(side="bottom", fill="x")
        vs.pack(side="right", fill="y")
        t.pack(side="left", fill="both", expand=True)
        t.insert("1.0", conteudo)
        t.config(state="disabled")     # evita edição acidental
        if ver_fim:
            t.see("end")
        return t

    def atualizar_operador():
        nome = (config.operador or "").strip()
        operador_var.set(f"Operador: {nome}" if nome else "Operador: (defina seu nome em Configurações)")

    atualizar_operador()

    # ---------- Header ----------
    header = tk.Frame(root, bg=C["PRIMARY"])
    header.pack(fill="x", side="top")
    lbl_titulo = tk.Label(header, text="📦  Estoque Z4", bg=C["PRIMARY"], fg="#ffffff",
                          font=(fonte_ui(), 15, "bold"))
    lbl_titulo.pack(side="left", padx=(16, 8), pady=12)
    lbl_sub = tk.Label(header, text="Controle de estoque · Tiny", bg=C["PRIMARY"], fg="#cfe0ff",
                       font=(fonte_ui(), 9))
    lbl_sub.pack(side="left", pady=12)
    lbl_sync = tk.Label(header, textvariable=sync_var, bg=C["PRIMARY"], fg="#dbe7ff",
                        font=(fonte_ui(), 9))
    lbl_sync.pack(side="right", padx=16)
    lbl_oper = tk.Label(header, textvariable=operador_var, bg=C["PRIMARY"], fg="#cfe0ff",
                        font=(fonte_ui(), 9, "bold"))
    lbl_oper.pack(side="right", padx=(16, 0))
    cabecalho_labels = [lbl_titulo, lbl_sub, lbl_sync, lbl_oper]

    # ---------- Barra de status (fixada embaixo ANTES do notebook que estica) ----------
    barra = tk.Frame(root, bg=C["STATUS_BG"])
    barra.pack(fill="x", side="bottom")
    lbl_credito = tk.Label(barra, text="Desenvolvedor da Automação: Kauã Da Silva Santos",
                           bg=C["STATUS_BG"], fg=C["MUTED"], font=(fonte_ui(), 8))
    lbl_credito.pack(side="right", padx=12, pady=6)
    lbl_status = tk.Label(barra, textvariable=status_var, bg=C["STATUS_BG"], fg=C["TEXT"],
                          anchor="w", font=(fonte_ui(), 9))
    lbl_status.pack(side="left", fill="x", expand=True, padx=12, pady=6)

    notebook = ttk.Notebook(root)
    notebook.pack(fill="both", expand=True, padx=10, pady=(8, 4))
    aba_mov = ttk.Frame(notebook)
    aba_movlote = ttk.Frame(notebook)
    aba_lote = ttk.Frame(notebook)
    aba_loc = ttk.Frame(notebook)
    aba_hist = ttk.Frame(notebook)
    aba_cfg = ttk.Frame(notebook)
    notebook.add(aba_mov, text=" 📦 Movimentar estoque ")
    notebook.add(aba_movlote, text=" 📚 Movimentar em lote ")
    notebook.add(aba_loc, text=" 📍 Localizações ")
    notebook.add(aba_lote, text=" 🗂 Localização em lote ")
    notebook.add(aba_hist, text=" 🕘 Histórico ")
    notebook.add(aba_cfg, text=" ⚙ Configurações ")

    # ---------- util de tabela ----------
    def montar_tabela(parent, on_select):
        wrap = ttk.Frame(parent)
        wrap.pack(fill="both", expand=True, padx=12, pady=(4, 8))
        cols = ("nome", "local", "fisico", "reservado", "disp")
        tv = ttk.Treeview(wrap, columns=cols, show="tree headings", height=11)
        tv.heading("#0", text="SKU")
        tv.column("#0", width=180, minwidth=140, stretch=False)
        for c, txt, w in [("nome", "Produto", 320),
                          ("local", "Localização", 140), ("fisico", "Físico", 70),
                          ("reservado", "Reservado", 85), ("disp", "Disponível", 85)]:
            tv.heading(c, text=txt)
            tv.column(c, width=w, anchor="w" if c in ("nome", "local") else "center")
        vs = ttk.Scrollbar(wrap, orient="vertical", command=tv.yview)
        tv.configure(yscrollcommand=vs.set)
        tv.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        tv.tag_configure("alt", background=C["ROW_ALT"])
        tv.tag_configure("zero", background=C["ZERO"])
        tv.bind("<<TreeviewSelect>>", on_select)
        return tv

    def _todos_itens(tv, parent=""):
        """Todos os ids do tree (pais e variações aninhadas)."""
        out = []
        for iid in tv.get_children(parent):
            out.append(iid)
            out.extend(_todos_itens(tv, iid))
        return out

    def gerenciar_caixas(tv, vsb, col_id, col_nome):
        """Mantém uma caixinha de digitar (Entry) sempre visível na coluna col_id de cada linha.
        O valor digitado é espelhado na própria célula, então o resto do código continua lendo
        a célula normalmente."""
        caixas = {}   # pid -> ttk.Entry

        def reposicionar(*_):
            for pid in list(caixas):
                if not tv.exists(pid):
                    caixas[pid].destroy(); del caixas[pid]
            for pid, ent in caixas.items():
                bb = tv.bbox(pid, col_id)
                if bb:
                    x, y, w, h = bb
                    ent.place(x=x + 1, y=y + 1, width=w - 2, height=h - 2)
                else:
                    ent.place_forget()

        def garantir(pid, valor=""):
            if pid not in caixas:
                ent = ttk.Entry(tv, justify="center")
                if valor:
                    ent.insert(0, valor)
                    tv.set(pid, col_nome, valor)
                ent.bind("<KeyRelease>",
                         lambda e, p=pid, en=ent: tv.set(p, col_nome, en.get().strip()))
                ent.bind("<FocusIn>", lambda e, p=pid: tv.selection_set(p))   # seleciona a linha
                caixas[pid] = ent
            tv.after_idle(reposicionar)

        def remover(pid):
            if pid in caixas:
                caixas[pid].destroy(); del caixas[pid]
            tv.after_idle(reposicionar)

        def limpar():
            for ent in caixas.values():
                ent.destroy()
            caixas.clear()

        def _yscroll(a, b):
            vsb.set(a, b)
            reposicionar()
        tv.configure(yscrollcommand=_yscroll)
        tv.bind("<Configure>", lambda e: reposicionar(), add="+")
        tv.bind("<Map>", lambda e: tv.after_idle(reposicionar), add="+")
        return {"garantir": garantir, "remover": remover, "limpar": limpar,
                "reposicionar": reposicionar, "caixas": caixas}

    def preencher_arvore_busca(tv, filtro, valores_fn):
        """Preenche uma lista de busca de lote agrupando variações sob o pai (igual às abas principais)."""
        tv.delete(*tv.get_children())
        rows = list(buscar_produtos(con, filtro))
        por_id = {str(r["id"]): r for r in rows}

        def pai_de(r):
            p = r["pai_id"]
            return str(p) if (p and str(p) in por_id and str(p) != str(r["id"])) else None

        def inserir(parent, r, idx):
            tv.insert(parent, "end", iid=r["id"], text=(r["sku"] or "").strip(),
                      values=valores_fn(r), tags=("alt" if idx % 2 else "",))

        idx = 0
        for r in rows:
            if pai_de(r) is None:
                inserir("", r, idx); idx += 1
        for r in rows:
            ps = pai_de(r)
            if not ps:
                continue
            pai_ok = tv.exists(ps)
            inserir(ps if pai_ok else "", r, idx); idx += 1
            if pai_ok:
                tv.item(ps, open=True)      # variações sempre visíveis

    def preencher_tabela(tv, filtro=""):
        # guarda a seleção e a posição da rolagem para restaurar depois do
        # recarregamento (as atualizações automáticas não "roubam" mais a tela)
        sel_antiga = list(tv.selection())
        topo = tv.yview()[0] if tv.get_children() else 0.0
        tv.delete(*tv.get_children())
        rows = list(buscar_produtos(con, filtro))
        por_id = {str(r["id"]): r for r in rows}

        def pai_de(r):
            # vínculo real do Tiny (pai_id no cache); só aninha se o pai está na lista
            p = r["pai_id"]
            if p and str(p) in por_id and str(p) != str(r["id"]):
                return str(p)
            return None

        def inserir(parent_iid, r, idx):
            sku = (r["sku"] or "").strip()
            fis = r["saldo"]
            if fis is None:
                vals = (r["nome"], r["localizacao"] or "—", "", "", "")
                tag = "alt" if idx % 2 else ""
            else:
                res = r["reservado"] or 0
                disp = fis - res
                vals = (r["nome"], r["localizacao"] or "—", f"{fis:g}", f"{res:g}", f"{disp:g}")
                tag = "zero" if fis <= 0 else ("alt" if idx % 2 else "")
            tv.insert(parent_iid, "end", iid=r["id"], text=sku, values=vals, tags=(tag,))

        idx = 0
        # 1) produtos normais e os "pais" primeiro (nível de cima)
        for r in rows:
            if pai_de(r) is None:
                inserir("", r, idx); idx += 1
        # 2) variações aninhadas sob o pai (ou soltas, se o pai não estiver na lista)
        for r in rows:
            ps = pai_de(r)
            if not ps:
                continue
            parent_iid = ps if tv.exists(ps) else ""
            inserir(parent_iid, r, idx); idx += 1
            if parent_iid:
                tv.item(parent_iid, open=True)   # variações sempre visíveis
        # restaura a seleção (sem reler o saldo no Tiny) e a rolagem
        restaurar = [iid for iid in sel_antiga if tv.exists(iid)]
        if restaurar:
            estado["restaurando_sel"] = True
            tv.selection_set(restaurar)
            tv.after_idle(lambda: estado.__setitem__("restaurando_sel", False))
        if topo:
            tv.yview_moveto(topo)

    # =========================================================
    # ABA MOVIMENTAR
    # =========================================================
    top_mov = ttk.Frame(aba_mov)
    top_mov.pack(fill="x", padx=12, pady=(12, 4))
    busca_mov = tk.StringVar()
    ttk.Label(top_mov, text="Buscar (SKU / nome):").pack(side="left")
    ent_busca = ttk.Entry(top_mov, textvariable=busca_mov, width=42)
    ent_busca.pack(side="left", padx=8)
    ent_busca.bind("<KeyRelease>",
                   lambda e: (preencher_tabela(tv_mov, busca_mov.get()), agendar_refresh_busca()))

    painel = ttk.LabelFrame(aba_mov, text="Lançar movimento")
    painel.pack(side="bottom", fill="x", padx=12, pady=(0, 10))

    tv_mov = montar_tabela(aba_mov, lambda e: ao_selecionar_mov())

    # --- atualizar saldos ao buscar: lê AO VIVO só os resultados que apareceram ---
    LIMITE_REFRESH_BUSCA = 20   # só atualiza saldo quando a busca devolve poucos itens
    LIMITE_LINK_BUSCA = 12      # e mapeia o vínculo pai/variação quando devolve bem poucos

    def refrescar_saldos_busca():
        estado["busca_timer"] = None
        if not config.access_token:
            return
        ids = _todos_itens(tv_mov)      # inclui as variações aninhadas
        if not ids or len(ids) > LIMITE_REFRESH_BUSCA:
            return
        estado["busca_gen"] = estado.get("busca_gen", 0) + 1
        gen = estado["busca_gen"]
        set_status(f"Atualizando saldos da busca… ({len(ids)})")
        linkar = len(ids) <= LIMITE_LINK_BUSCA   # mapeia variações só em buscas pequenas

        def _t():
            con_t = conectar_db()
            novo_vinculo = False
            for pid in ids:
                if gen != estado.get("busca_gen"):
                    break       # o usuário buscou de novo: aborta esta atualização
                try:
                    fis, res, disp = extrair_estoque(obter_estoque_api(client, pid))
                except ta.TinyError:
                    fis = None
                if fis is not None:
                    # a TELA é atualizada mesmo se a gravação no cache falhar
                    try:
                        con_t.execute("UPDATE produtos SET saldo=?, reservado=? WHERE id=?",
                                      (fis, res, pid))
                        con_t.commit()
                    except sqlite3.Error:
                        pass

                    def _upd(pid=pid, fis=fis, res=res, disp=disp, g=gen):
                        if g != estado.get("busca_gen") or not tv_mov.exists(pid):
                            return
                        tv_mov.set(pid, "fisico", f"{fis:g}")
                        tv_mov.set(pid, "reservado", f"{res:g}")
                        tv_mov.set(pid, "disp", f"{disp:g}")
                        if fis <= 0:
                            tv_mov.item(pid, tags=("zero",))
                        else:
                            # saldo voltou a ficar positivo: tira o vermelho
                            tv_mov.item(pid, tags=("alt",) if tv_mov.index(pid) % 2 else ())
                    root.after(0, _upd)

                # mapeia o vínculo pai/variação UMA vez por peça (quando ainda não se sabe)
                if linkar:
                    row = con_t.execute("SELECT pai_id FROM produtos WHERE id=?", (pid,)).fetchone()
                    if row is not None and row["pai_id"] is None:
                        try:
                            cad = obter_produto_api(client, pid)
                        except ta.TinyError:
                            cad = None
                        if cad is not None:
                            pai = extrair_pai_id(cad)
                            set_pai(con_t, str(pid), pai if pai else "")  # ""=conferido, sem pai
                            for filho in extrair_variacoes_ids(cad):
                                set_pai(con_t, filho, str(pid))
                            con_t.commit()
                            novo_vinculo = True
            con_t.close()
            if novo_vinculo and gen == estado.get("busca_gen"):
                root.after(0, lambda: preencher_tabela(tv_mov, busca_mov.get()))
            root.after(0, lambda g=gen: set_status("Saldos da busca atualizados.")
                       if g == estado.get("busca_gen") else None)
        threading.Thread(target=_t, daemon=True).start()

    def agendar_refresh_busca():
        # espera o usuário parar de digitar (evita ler a cada tecla)
        if estado.get("busca_timer"):
            try:
                root.after_cancel(estado["busca_timer"])
            except Exception:
                pass
        estado["busca_timer"] = root.after(600, refrescar_saldos_busca)

    info_prod = tk.StringVar(value="Selecione um produto na lista acima.")
    ttk.Label(painel, textvariable=info_prod, style="Title.TLabel").grid(
        row=0, column=0, columnspan=6, sticky="w", padx=10, pady=(10, 2))
    saldo_info = tk.StringVar(value="")
    ttk.Label(painel, textvariable=saldo_info, style="OK.TLabel").grid(
        row=1, column=0, columnspan=6, sticky="w", padx=10)

    ttk.Label(painel, text="Depósito").grid(row=2, column=0, sticky="e", padx=6, pady=8)
    dep_var = tk.StringVar()
    cb_dep = ttk.Combobox(painel, textvariable=dep_var, width=22, state="readonly")
    cb_dep.grid(row=2, column=1, sticky="w")

    ttk.Label(painel, text="Tipo").grid(row=2, column=2, sticky="e", padx=6)
    tipo_var = tk.StringVar(value="E")
    quadro_tipo = ttk.Frame(painel)
    quadro_tipo.grid(row=2, column=3, sticky="w")
    for txt, val in [("Entrada", "E"), ("Saída", "S"), ("Balanço", "B")]:
        ttk.Radiobutton(quadro_tipo, text=txt, value=val, variable=tipo_var).pack(
            side="left", padx=(0, 10))

    ttk.Label(painel, text="Quantidade").grid(row=3, column=0, sticky="e", padx=6, pady=8)
    qtd_var = tk.StringVar()
    ttk.Entry(painel, textvariable=qtd_var, width=12).grid(row=3, column=1, sticky="w")

    ttk.Label(painel, text="Preço unit.").grid(row=3, column=2, sticky="e", padx=6)
    preco_var = tk.StringVar()
    preco_entry = ttk.Entry(painel, textvariable=preco_var, width=12)
    preco_entry.grid(row=3, column=3, sticky="w")
    preco_hint_var = tk.StringVar(value="")
    ttk.Label(painel, textvariable=preco_hint_var, style="Muted.TLabel").grid(
        row=3, column=4, sticky="w", padx=6)

    ttk.Label(painel, text="Observação").grid(row=4, column=0, sticky="e", padx=6, pady=8)
    obs_var = tk.StringVar()
    ttk.Entry(painel, textvariable=obs_var, width=44).grid(
        row=4, column=1, columnspan=4, sticky="we", padx=(0, 10))

    btn_lancar = ttk.Button(painel, text="Lançar movimento", style="Accent.TButton",
                            command=lambda: lancar())
    btn_lancar.grid(row=5, column=1, sticky="w", pady=12)
    ttk.Label(painel, style="Muted.TLabel",
              text="Balanço 0 e saída que zera são bloqueados. • Preço unit. = custo da peça "
                   "(use em entradas; vazio = 0).").grid(row=5, column=2, columnspan=3, sticky="w")
    painel.columnconfigure(4, weight=1)

    def ao_selecionar_mov():
        if estado.get("restaurando_sel"):
            return      # seleção restaurada por um recarregamento — não reler saldo
        sel = tv_mov.selection()
        if not sel:
            return
        pid = sel[0]
        r = con.execute("SELECT * FROM produtos WHERE id=?", (pid,)).fetchone()
        if not r:
            return
        estado["produto_sel"] = dict(r)
        info_prod.set(f'{r["sku"]} — {r["nome"]}')
        saldo_info.set("Lendo saldo atual no Tiny…")
        estado["saldo_live"] = None
        # geração: se o usuário clicar em OUTRO produto antes desta leitura
        # terminar, a resposta atrasada é descartada (não sobrescreve o saldo
        # nem os depósitos do produto novo — a trava de segurança valida certo).
        estado["sel_gen"] += 1
        gen = estado["sel_gen"]
        cb_dep["values"] = []
        dep_var.set("")
        preco_entry.config(state="normal")
        preco_var.set("")
        preco_hint_var.set("lendo custo…")

        def _ler():
            try:
                est = obter_estoque_api(client, pid)
                fisico, reservado, disponivel = extrair_estoque(est)
                deps = extrair_depositos(est)
                # custo do cadastro: define se o campo de preço fica liberado ou bloqueado
                custo = 0.0
                try:
                    custo = extrair_custo(obter_produto_api(client, pid))
                except ta.TinyError:
                    custo = 0.0

                def aplicar():
                    if gen != estado["sel_gen"]:
                        return          # o usuário já selecionou outro produto
                    estado["saldo_live"] = fisico
                    estado["depositos"] = deps
                    estado["custo"] = custo
                    saldo_info.set(f"Físico: {fisico:g}        Reservado: {reservado:g}        "
                                   f"Disponível: {disponivel:g}")
                    cb_dep["values"] = [d["nome"] for d in deps] if deps else ["(padrão)"]
                    cb_dep.current(0)
                    if custo > 0:
                        preco_var.set(f"{custo:g}")
                        preco_entry.config(state="disabled")
                        preco_hint_var.set("já cadastrado (bloqueado)")
                    else:
                        preco_var.set("")
                        preco_entry.config(state="normal")
                        preco_hint_var.set("sem custo — preencha")
                    # atualiza a LINHA na tela primeiro (o visual nunca fica em branco)
                    for tabela in (tv_mov, tv_loc):
                        if tabela.exists(pid):
                            tabela.set(pid, "fisico", f"{fisico:g}")
                            tabela.set(pid, "reservado", f"{reservado:g}")
                            tabela.set(pid, "disp", f"{disponivel:g}")
                    # ... e depois guarda no cache (se falhar, a tela já está certa)
                    try:
                        con.execute("UPDATE produtos SET saldo=?, reservado=? WHERE id=?",
                                    (fisico, reservado, pid))
                        con.commit()
                    except sqlite3.Error:
                        pass
                root.after(0, aplicar)
            except ta.NaoAutenticado:
                root.after(0, lambda: (notebook.select(aba_cfg),
                    messagebox.showwarning("Conexão", "Conecte-se ao Tiny (aba Configurações).")))
            except ta.TinyError as e:
                # e=e: sem isso o lambda roda depois que o 'except' apaga a
                # variável e a mensagem de erro nunca aparecia (NameError).
                root.after(0, lambda e=e: (saldo_info.set(f"Não consegui ler o saldo: {e}"),
                                           preco_hint_var.set(""))
                           if gen == estado["sel_gen"] else None)
        threading.Thread(target=_ler, daemon=True).start()

    def lancar():
        prod = estado.get("produto_sel")
        if not prod:
            messagebox.showinfo("Movimento", "Selecione um produto primeiro.")
            return
        tipo = tipo_var.get()
        quantidade = _num(qtd_var.get()) if qtd_var.get().strip() != "" else None
        ok, msg, novo = validar_movimento(tipo, quantidade, estado.get("saldo_live"))
        if not ok:
            messagebox.showwarning("Bloqueado", msg)
            return

        deposito_id, deposito_nome = None, "(padrão)"
        deps = estado.get("depositos") or []
        if deps and cb_dep.current() >= 0:
            d = deps[cb_dep.current()]
            deposito_id, deposito_nome = d.get("id"), d.get("nome")

        preco_txt = preco_var.get().strip()
        preco = _num(preco_txt) if preco_txt else 0.0
        obs_final = compor_observacao(obs_var.get(), config.operador)
        corpo = montar_corpo_movimento(tipo, quantidade, deposito_id, obs_final, preco)
        url = ENDPOINT_ESTOQUE.format(id=prod["id"])
        nomes = {"E": "ENTRADA", "S": "SAÍDA", "B": "BALANÇO"}
        oper_txt = (config.operador or "").strip() or "(não definido — configure seu nome)"
        # saldo pode não ter sido lido (leitura em andamento ou com erro);
        # formatar None com :g dava TypeError e o botão "não respondia".
        saldo_atual = estado.get("saldo_live")
        saldo_txt = f"{saldo_atual:g}" if saldo_atual is not None else "(não lido)"
        if not _confirmar(root, C, json, "Confirmar lançamento",
                          [f'Produto: {prod["sku"]} — {prod["nome"]}',
                           f'Depósito: {deposito_nome}',
                           f'Operação: {nomes.get(tipo, tipo)}   |   Quantidade: {quantidade:g}',
                           f'Operador: {oper_txt}',
                           f'Observação: {obs_final or "—"}',
                           f'Saldo atual: {saldo_txt}   →   ficará: {novo:g}'],
                          f"POST {url}", corpo):
            return

        btn_lancar.config(state="disabled")
        set_status("Enviando lançamento ao Tiny…")
        saldo_ant = estado.get("saldo_live")
        obs = obs_final

        def _enviar():
            con_t = conectar_db()      # conexão própria desta thread (SQLite é por-thread)
            try:
                client._log(f"--- MOVIMENTO {nomes.get(tipo, tipo)} sku={prod['sku']} "
                            f"depósito={deposito_nome} saldo_antes={saldo_ant}")
                resp = client.post(url, corpo)
                registrar_movimento(con_t, prod["id"], prod["sku"], tipo, quantidade,
                                    deposito_nome, obs, "OK", json.dumps(resp)[:500])
                fisico2 = reservado2 = disponivel2 = None
                try:
                    fisico2, reservado2, disponivel2 = extrair_estoque(obter_estoque_api(client, prod["id"]))
                    saldo2 = fisico2
                    upsert_produto(con_t, prod["id"], prod["sku"], prod["nome"],
                                  prod.get("localizacao"), saldo2, reservado2)
                    con_t.commit()
                except ta.TinyError:
                    saldo2 = saldo_ant
                client._log(f"--- MOVIMENTO resultado: saldo_depois={saldo2} (esperado={novo})")

                mudou = (saldo_ant is None) or (abs((saldo2 or 0) - (saldo_ant or 0)) > 0.0001)

                def ok_ui():
                    estado["saldo_live"] = saldo2
                    if fisico2 is not None:
                        saldo_info.set(f"Físico: {fisico2:g}        Reservado: {reservado2:g}        "
                                       f"Disponível: {disponivel2:g}")
                    else:
                        saldo_info.set(f"Físico: {saldo2:g}")
                    preencher_tabela(tv_mov, busca_mov.get())
                    if mudou:
                        qtd_var.set(""); obs_var.set("")
                        set_status(f"Lançamento OK. Novo saldo: {saldo2:g}")
                        messagebox.showinfo("Pronto", "Movimento lançado com sucesso.")
                    else:
                        set_status(f"Enviado, mas o saldo NÃO mudou (continua {saldo2:g}, "
                                   f"era esperado {novo:g}).")
                        messagebox.showwarning("Não aplicou",
                            f"O lançamento foi enviado e o Tiny não recusou, mas ao reler o saldo "
                            f"ele continua {saldo2:g} (era esperado {novo:g}).\n\nIsso indica que o "
                            f"formato do lançamento precisa de ajuste. Abra 'Ver log' na aba "
                            f"Configurações e me mande o conteúdo — ali está o que foi enviado e o "
                            f"que o Tiny respondeu.")
                root.after(0, ok_ui)
            except ta.TinyError as e:
                registrar_movimento(con_t, prod["id"], prod["sku"], tipo, quantidade,
                                    deposito_nome, obs, "ERRO", str(e)[:500])
                root.after(0, lambda e=e: messagebox.showerror("Erro no lançamento",
                    f"O Tiny recusou o lançamento:\n\n{e}\n\nNada foi alterado por este erro. "
                    "Se for sobre um campo do JSON, me mande essa mensagem (ou o 'Ver log')."))
            except Exception as e:
                import traceback
                tb = traceback.format_exc()[-700:]
                client._log(f"--- MOVIMENTO erro inesperado: {tb}")
                root.after(0, lambda e=e, tb=tb: messagebox.showerror("Erro no lançamento",
                    f"Erro inesperado ao lançar:\n\n{e}\n\n{tb}"))
            finally:
                con_t.close()
                root.after(0, lambda: btn_lancar.config(state="normal"))
        threading.Thread(target=_enviar, daemon=True).start()

    # =========================================================
    # ABA EM LOTE (montar a lista de peças e trocar a localização de todas)
    # =========================================================
    ttk.Label(aba_lote, text="Siga os 2 passos abaixo — cada caixa mostra o que preencher.",
              style="Title.TLabel").pack(anchor="w", padx=12, pady=(12, 6))

    corpo_lote = ttk.Frame(aba_lote)
    corpo_lote.pack(fill="both", expand=True, padx=12, pady=(0, 8))

    # ---------- ESQUERDA: buscar a peça ----------
    esq = ttk.LabelFrame(corpo_lote, text="  Passo 1  ·  Busque a peça e clique em 'Adicionar à lista'  ")
    esq.pack(side="left", fill="both", expand=True)
    linha_busca = ttk.Frame(esq)
    linha_busca.pack(fill="x", padx=8, pady=8)
    ttk.Label(linha_busca, text="Digite o SKU ou nome:").pack(side="left")
    busca_lote = tk.StringVar()
    ent_busca_lote = ttk.Entry(linha_busca, textvariable=busca_lote)
    ent_busca_lote.pack(side="left", fill="x", expand=True, padx=6)

    wrap_busca = ttk.Frame(esq)
    wrap_busca.pack(fill="both", expand=True, padx=8, pady=(0, 4))
    tv_busca = ttk.Treeview(wrap_busca, columns=("produto", "local", "fisico"),
                            show="tree headings", height=11)
    tv_busca.heading("#0", text="SKU")
    tv_busca.column("#0", width=120, minwidth=100, stretch=False)
    for c, txt, w in [("produto", "Produto", 190), ("local", "Local atual", 100),
                      ("fisico", "Físico", 60)]:
        tv_busca.heading(c, text=txt)
        tv_busca.column(c, width=w, anchor="w" if c == "produto" else "center")
    tv_busca.tag_configure("alt", background=C["ROW_ALT"])
    vs_b = ttk.Scrollbar(wrap_busca, orient="vertical", command=tv_busca.yview)
    tv_busca.configure(yscrollcommand=vs_b.set)
    tv_busca.pack(side="left", fill="both", expand=True)
    vs_b.pack(side="right", fill="y")

    ttk.Button(esq, text="Adicionar à lista  →", style="Accent.TButton",
               command=lambda: adicionar_a_lista()).pack(anchor="w", padx=8, pady=(0, 8))

    def preencher_busca_lote(filtro=""):
        preencher_arvore_busca(tv_busca, filtro,
                               lambda r: (r["nome"], r["localizacao"] or "—",
                                          "" if r["saldo"] is None else f'{r["saldo"]:g}'))
    ent_busca_lote.bind("<KeyRelease>", lambda e: preencher_busca_lote(busca_lote.get()))

    # ---------- DIREITA: lista de peças a trocar ----------
    dirf = ttk.LabelFrame(corpo_lote, text="  Passo 2  ·  Digite a nova localização e clique em 'Trocar localizações'  ")
    dirf.pack(side="left", fill="both", expand=True, padx=(12, 0))
    ttk.Label(dirf,
              text="»  Na coluna \"Nova localização\" há uma caixinha em cada linha — digite o lugar ali.").pack(
        anchor="w", padx=8, pady=(6, 0))

    wrap_lista = ttk.Frame(dirf)
    wrap_lista.pack(fill="both", expand=True, padx=8, pady=4)
    tv_lista = ttk.Treeview(wrap_lista, columns=("sku", "produto", "atual", "nova", "status"),
                            show="headings", height=11)
    for c, txt, w in [("sku", "SKU", 85), ("produto", "Produto", 175), ("atual", "Atual", 85),
                      ("nova", "Nova localização", 140), ("status", "Status", 110)]:
        tv_lista.heading(c, text=txt)
        tv_lista.column(c, width=w, anchor="w" if c == "produto" else "center")
    tv_lista.tag_configure("ok", background=C["TREE_OK"], foreground=C["TEXT"])
    tv_lista.tag_configure("erro", background=C["ZERO"])
    vs_s = ttk.Scrollbar(wrap_lista, orient="vertical", command=tv_lista.yview)
    tv_lista.configure(yscrollcommand=vs_s.set)
    tv_lista.pack(side="left", fill="both", expand=True)
    vs_s.pack(side="right", fill="y")
    caixas_loc = gerenciar_caixas(tv_lista, vs_s, "#4", "nova")   # caixinha por linha

    botoes_lista = ttk.Frame(dirf)
    botoes_lista.pack(fill="x", padx=8, pady=(0, 8))
    btn_trocar = ttk.Button(botoes_lista, text="Trocar localizações", style="Accent.TButton",
                            command=lambda: processar_lista())
    btn_trocar.pack(side="left")
    ttk.Button(botoes_lista, text="Remover", command=lambda: remover_da_lista()).pack(side="left", padx=8)
    ttk.Button(botoes_lista, text="Limpar lista", style="Danger.TButton",
               command=lambda: limpar_lista()).pack(side="left")

    def adicionar_a_lista():
        sel = tv_busca.selection()
        if not sel:
            messagebox.showinfo("Lote", "Selecione uma peça na busca à esquerda.")
            return
        pid = sel[0]
        if pid in tv_lista.get_children():
            tv_lista.selection_set(pid); tv_lista.see(pid)
            set_status("Essa peça já está na lista.")
            return
        r = con.execute("SELECT * FROM produtos WHERE id=?", (pid,)).fetchone()
        if not r:
            return
        tv_lista.insert("", "end", iid=pid,
                        values=(r["sku"], r["nome"] or "", r["localizacao"] or "—", "", ""))
        caixas_loc["garantir"](pid)
        tv_lista.see(pid)

    def remover_da_lista():
        for iid in tv_lista.selection():
            caixas_loc["remover"](iid)
            tv_lista.delete(iid)

    def limpar_lista():
        caixas_loc["limpar"]()
        tv_lista.delete(*tv_lista.get_children())

    tv_busca.bind("<Double-1>", lambda e: adicionar_a_lista())

    def processar_lista():
        itens = []
        for iid in tv_lista.get_children():
            nova = tv_lista.set(iid, "nova").strip()
            sku = tv_lista.set(iid, "sku")
            if nova:
                itens.append((iid, sku, nova))
            else:
                tv_lista.set(iid, "status", "sem nova local.")
        if not itens:
            messagebox.showinfo("Lote", "Adicione peças e digite a nova localização "
                                        "(clique na coluna 'Nova localização' para digitar).")
            return
        if not config.access_token:
            notebook.select(aba_cfg)
            messagebox.showwarning("Conexão", "Conecte-se ao Tiny primeiro.")
            return
        validos = [(s, v) for (_iid, s, v) in itens]
        if not _confirmar_lote(root, C, validos, []):
            return

        btn_trocar.config(state="disabled")
        set_status("Trocando localizações…")

        def marcar(iid, status, tag, novo_atual=None):
            def _m():
                tv_lista.item(iid, tags=(tag,))
                tv_lista.set(iid, "status", status)
                if novo_atual is not None:
                    tv_lista.set(iid, "atual", novo_atual)
            root.after(0, _m)

        def _t():
            con_t = conectar_db()
            try:
                client._garantir_token()
            except ta.TinyError:
                root.after(0, lambda: (set_status("Sessão expirada — reconecte (Configurações)."),
                                       btn_trocar.config(state="normal")))
                con_t.close()
                return
            feitos = 0
            for iid, sku, nova in itens:
                detalhe, espera = None, 5
                for _ in range(3):
                    try:
                        detalhe = obter_produto_api(client, iid)
                        break
                    except ta.TinyError as e:
                        if "429" in str(e):
                            time.sleep(espera); espera = min(espera * 2, 40); continue
                        break
                if detalhe is None:
                    marcar(iid, "erro ao ler cadastro", "erro")
                    continue
                caminho = _encontrar_caminho(detalhe, _CAND_LOCAL) or ["localizacao"]
                corpo = montar_put_localizacao(detalhe, caminho, nova)

                enviado, erro_msg, espera = False, "", 5
                for _ in range(3):
                    try:
                        client.put(ENDPOINT_PRODUTO.format(id=iid), corpo)
                        enviado = True
                        break
                    except ta.TinyError as e:
                        if "429" in str(e):
                            time.sleep(espera); espera = min(espera * 2, 40); continue
                        erro_msg = str(e)
                        break
                if not enviado:
                    marcar(iid, "erro: " + erro_msg[:50], "erro")
                    continue

                try:
                    atual2 = _buscar_local_profundo(obter_produto_api(client, iid))
                except ta.TinyError:
                    atual2 = None
                if atual2 and atual2.strip() == nova:
                    con_t.execute("UPDATE produtos SET localizacao=? WHERE id=?", (nova, iid))
                    con_t.commit()
                    marcar(iid, "alterada ✅", "ok", novo_atual=nova)
                    feitos += 1
                else:
                    marcar(iid, "não alterou (ver cadastro)", "erro")
                time.sleep(0.3)

            con_t.close()

            def _fim():
                set_status(f"Lote concluído: {feitos} localização(ões) alterada(s).")
                btn_trocar.config(state="normal")
                preencher_tabela(tv_loc, busca_loc.get())
                preencher_tabela(tv_mov, busca_mov.get())
                resumo = []
                for iid in tv_lista.get_children():
                    st = tv_lista.set(iid, "status")
                    resumo.append({"sku": tv_lista.set(iid, "sku"),
                                   "nova": tv_lista.set(iid, "nova"), "status": st})
                proc = [x for x in resumo if x["status"] and "sem nova" not in x["status"]]
                if proc:
                    registrar_lote_db(con, "Localização em lote",
                                      f"{feitos}/{len(proc)} alteradas", config.operador,
                                      len(proc), feitos, proc)
                salvar_rascunhos()
                atualizar_historico()
            root.after(0, _fim)
        threading.Thread(target=_t, daemon=True).start()

    preencher_busca_lote()

    # =========================================================
    # ABA MOVIMENTAR EM LOTE (lançar entrada/saída/balanço em várias peças)
    # =========================================================
    ttk.Label(aba_movlote, text="Siga os 3 passos abaixo — cada caixa mostra o que preencher.",
              style="Title.TLabel").pack(anchor="w", padx=12, pady=(12, 6))

    opc_ml = ttk.LabelFrame(aba_movlote, text="  Passo 1  ·  Escolha o tipo, o depósito e a observação  ")
    opc_ml.pack(fill="x", padx=12, pady=(0, 6))
    linha_opc = ttk.Frame(opc_ml)
    linha_opc.pack(fill="x", padx=10, pady=10)
    ttk.Label(linha_opc, text="Tipo:").pack(side="left")
    tipo_lote_var = tk.StringVar(value="E")
    for _txt, _val in [("Entrada", "E"), ("Saída", "S"), ("Balanço", "B")]:
        ttk.Radiobutton(linha_opc, text=_txt, value=_val, variable=tipo_lote_var).pack(side="left", padx=3)
    ttk.Label(linha_opc, text="     Depósito:").pack(side="left")
    dep_lote_var = tk.StringVar()
    cb_dep_lote = ttk.Combobox(linha_opc, textvariable=dep_lote_var, state="readonly", width=20)
    cb_dep_lote.pack(side="left", padx=6)
    ttk.Label(linha_opc, text="     Observação (opcional):").pack(side="left")
    obs_lote_var = tk.StringVar()
    ttk.Entry(linha_opc, textvariable=obs_lote_var, width=26).pack(side="left", padx=6)

    corpo_ml = ttk.Frame(aba_movlote)
    corpo_ml.pack(fill="both", expand=True, padx=12, pady=(4, 8))

    # ---------- ESQUERDA: buscar a peça ----------
    esq_ml = ttk.LabelFrame(corpo_ml, text="  Passo 2  ·  Busque a peça e clique em 'Adicionar à lista'  ")
    esq_ml.pack(side="left", fill="both", expand=True)
    lb_ml = ttk.Frame(esq_ml)
    lb_ml.pack(fill="x", padx=8, pady=8)
    ttk.Label(lb_ml, text="Digite o SKU ou nome:").pack(side="left")
    busca_ml = tk.StringVar()
    ent_busca_ml = ttk.Entry(lb_ml, textvariable=busca_ml)
    ent_busca_ml.pack(side="left", fill="x", expand=True, padx=6)

    wrap_bml = ttk.Frame(esq_ml)
    wrap_bml.pack(fill="both", expand=True, padx=8, pady=(0, 4))
    tv_busca_ml = ttk.Treeview(wrap_bml, columns=("produto", "local", "fisico"),
                               show="tree headings", height=11)
    tv_busca_ml.heading("#0", text="SKU")
    tv_busca_ml.column("#0", width=120, minwidth=100, stretch=False)
    for _c, _t, _w in [("produto", "Produto", 190), ("local", "Localização", 100),
                       ("fisico", "Físico", 60)]:
        tv_busca_ml.heading(_c, text=_t)
        tv_busca_ml.column(_c, width=_w, anchor="w" if _c == "produto" else "center")
    tv_busca_ml.tag_configure("alt", background=C["ROW_ALT"])
    vsb_ml = ttk.Scrollbar(wrap_bml, orient="vertical", command=tv_busca_ml.yview)
    tv_busca_ml.configure(yscrollcommand=vsb_ml.set)
    tv_busca_ml.pack(side="left", fill="both", expand=True)
    vsb_ml.pack(side="right", fill="y")

    ttk.Button(esq_ml, text="Adicionar à lista  →", style="Accent.TButton",
               command=lambda: adicionar_ml()).pack(anchor="w", padx=8, pady=(0, 8))

    def preencher_busca_ml(filtro=""):
        preencher_arvore_busca(tv_busca_ml, filtro,
                               lambda r: (r["nome"], r["localizacao"] or "—",
                                          "" if r["saldo"] is None else f'{r["saldo"]:g}'))
    ent_busca_ml.bind("<KeyRelease>", lambda e: preencher_busca_ml(busca_ml.get()))

    # ---------- DIREITA: lista de peças a lançar ----------
    dir_ml = ttk.LabelFrame(corpo_ml, text="  Passo 3  ·  Digite a quantidade e clique em 'Lançar em lote'  ")
    dir_ml.pack(side="left", fill="both", expand=True, padx=(12, 0))
    ttk.Label(dir_ml, text="»  Na coluna \"Quantidade\" há uma caixinha em cada linha — digite o valor ali.").pack(
        anchor="w", padx=8, pady=(6, 0))

    wrap_lml = ttk.Frame(dir_ml)
    wrap_lml.pack(fill="both", expand=True, padx=8, pady=4)
    tv_lote_ml = ttk.Treeview(wrap_lml, columns=("sku", "produto", "fisico", "qtd", "status"),
                              show="headings", height=11)
    for _c, _t, _w in [("sku", "SKU", 85), ("produto", "Produto", 165), ("fisico", "Físico", 65),
                       ("qtd", "Quantidade", 95), ("status", "Status", 125)]:
        tv_lote_ml.heading(_c, text=_t)
        tv_lote_ml.column(_c, width=_w, anchor="w" if _c == "produto" else "center")
    tv_lote_ml.tag_configure("ok", background=C["TREE_OK"], foreground=C["TEXT"])
    tv_lote_ml.tag_configure("erro", background=C["ZERO"])
    vsl_ml = ttk.Scrollbar(wrap_lml, orient="vertical", command=tv_lote_ml.yview)
    tv_lote_ml.configure(yscrollcommand=vsl_ml.set)
    tv_lote_ml.pack(side="left", fill="both", expand=True)
    vsl_ml.pack(side="right", fill="y")
    caixas_ml = gerenciar_caixas(tv_lote_ml, vsl_ml, "#4", "qtd")   # caixinha por linha

    bt_ml = ttk.Frame(dir_ml)
    bt_ml.pack(fill="x", padx=8, pady=(0, 8))
    btn_lote_ml = ttk.Button(bt_ml, text="Lançar em lote", style="Accent.TButton",
                             command=lambda: processar_ml())
    btn_lote_ml.pack(side="left")

    def remover_ml():
        for i in tv_lote_ml.selection():
            caixas_ml["remover"](i)
            tv_lote_ml.delete(i)

    def limpar_ml():
        caixas_ml["limpar"]()
        tv_lote_ml.delete(*tv_lote_ml.get_children())

    ttk.Button(bt_ml, text="Remover", command=remover_ml).pack(side="left", padx=8)
    ttk.Button(bt_ml, text="Limpar lista", style="Danger.TButton", command=limpar_ml).pack(side="left")

    def adicionar_ml():
        sel = tv_busca_ml.selection()
        if not sel:
            messagebox.showinfo("Lote", "Selecione uma peça na busca à esquerda.")
            return
        pid = sel[0]
        if pid in tv_lote_ml.get_children():
            tv_lote_ml.selection_set(pid); tv_lote_ml.see(pid)
            set_status("Essa peça já está na lista.")
            return
        r = con.execute("SELECT * FROM produtos WHERE id=?", (pid,)).fetchone()
        if not r:
            return
        fis = "" if r["saldo"] is None else f'{r["saldo"]:g}'
        tv_lote_ml.insert("", "end", iid=pid,
                          values=(r["sku"], r["nome"] or "", fis, "", ""))
        caixas_ml["garantir"](pid)
        tv_lote_ml.see(pid)

    tv_busca_ml.bind("<Double-1>", lambda e: adicionar_ml())

    def carregar_depositos_ml():
        deps = estado.get("depositos") or []
        if deps:
            cb_dep_lote["values"] = [d["nome"] for d in deps]
            if cb_dep_lote.current() < 0:
                cb_dep_lote.current(0)
            return
        if not config.access_token:
            return
        row = con.execute("SELECT id FROM produtos LIMIT 1").fetchone()
        if not row:
            return
        pid = row["id"]

        def _t():
            try:
                deps2 = extrair_depositos(obter_estoque_api(client, pid))
            except ta.TinyError:
                deps2 = []
            def ap():
                if deps2:
                    estado["depositos"] = deps2
                cb_dep_lote["values"] = [d["nome"] for d in deps2] if deps2 else ["(padrão)"]
                cb_dep_lote.current(0)
            root.after(0, ap)
        threading.Thread(target=_t, daemon=True).start()

    def processar_ml():
        tipo = tipo_lote_var.get()
        itens = []
        for iid in tv_lote_ml.get_children():
            q = tv_lote_ml.set(iid, "qtd").strip().replace(",", ".")
            sku = tv_lote_ml.set(iid, "sku")
            if q == "":
                tv_lote_ml.set(iid, "status", "sem quantidade")
                continue
            try:
                qnum = float(q)
            except ValueError:
                tv_lote_ml.item(iid, tags=("erro",))
                tv_lote_ml.set(iid, "status", "quantidade inválida")
                continue
            itens.append((iid, sku, qnum))
        if not itens:
            messagebox.showinfo("Lote", "Adicione peças e digite a quantidade "
                                        "(clique na coluna 'Quantidade' para digitar).")
            return
        if not config.access_token:
            notebook.select(aba_cfg)
            messagebox.showwarning("Conexão", "Conecte-se ao Tiny primeiro.")
            return

        deps = estado.get("depositos") or []
        dep_id, dep_nome = None, "(padrão)"
        idx = cb_dep_lote.current()
        if deps and idx >= 0:
            dep_id, dep_nome = deps[idx].get("id"), deps[idx].get("nome")

        nomes = {"E": "ENTRADA", "S": "SAÍDA", "B": "BALANÇO"}
        oper_txt = (config.operador or "").strip() or "(não definido)"
        resumo = [f"Tipo: {nomes.get(tipo, tipo)}", f"Depósito: {dep_nome}",
                  f"Operador: {oper_txt}", f"{len(itens)} peça(s):"]
        resumo += [f"   {s}  →  {q:g}" for (_i, s, q) in itens[:15]]
        if len(itens) > 15:
            resumo.append(f"   … e mais {len(itens) - 15}")
        if not _confirmar(root, C, json, "Confirmar lançamento em lote", resumo,
                          "POST /estoque/{id} — uma por peça",
                          {"tipo": tipo, "deposito": dep_nome, "qtd_pecas": len(itens)}):
            return

        btn_lote_ml.config(state="disabled")
        set_status("Lançando em lote…")
        obs_base = obs_lote_var.get()

        def marcar(iid, status, tag=None, fis=None):
            def _m():
                if tag:
                    tv_lote_ml.item(iid, tags=(tag,))
                tv_lote_ml.set(iid, "status", status)
                if fis is not None:
                    tv_lote_ml.set(iid, "fisico", f"{fis:g}")
            root.after(0, _m)

        def _t():
            con_t = conectar_db()
            try:
                client._garantir_token()
            except ta.TinyError:
                root.after(0, lambda: (set_status("Sessão expirada — reconecte (Configurações)."),
                                       btn_lote_ml.config(state="normal")))
                con_t.close()
                return
            obs_final = compor_observacao(obs_base, config.operador)
            feitos = 0
            for iid, sku, qnum in itens:
                # 1) lê o físico atual (trava de nunca-zerar + base da conferência)
                try:
                    fis_antes, _r, _d = extrair_estoque(obter_estoque_api(client, iid))
                except ta.TinyError:
                    marcar(iid, "erro ao ler saldo", "erro")
                    continue
                ok, msg, novo = validar_movimento(tipo, qnum, fis_antes)
                if not ok:
                    marcar(iid, "bloqueado: " + msg[:38], "erro", fis=fis_antes)
                    continue
                # 2) custo do cadastro (precoUnitario é obrigatório)
                try:
                    preco = extrair_custo(obter_produto_api(client, iid))
                except ta.TinyError:
                    preco = 0.0
                corpo = montar_corpo_movimento(tipo, qnum, dep_id, obs_final, preco)
                # 3) envia
                try:
                    resp = client.post(ENDPOINT_ESTOQUE.format(id=iid), corpo)
                except ta.TinyError as e:
                    registrar_movimento(con_t, iid, sku, tipo, qnum, dep_nome, obs_final,
                                        "ERRO", str(e)[:300])
                    con_t.commit()
                    marcar(iid, "erro: " + str(e)[:42], "erro")
                    continue
                # 4) confere relendo o saldo
                try:
                    fis_dep, res2, _d2 = extrair_estoque(obter_estoque_api(client, iid))
                except ta.TinyError:
                    fis_dep, res2 = None, None
                aplicou = fis_dep is not None and abs(fis_dep - (novo or 0)) < 0.0001
                registrar_movimento(con_t, iid, sku, tipo, qnum, dep_nome, obs_final,
                                    "OK" if aplicou else "SEM_MUDANCA",
                                    json.dumps(resp)[:300])
                if fis_dep is not None:
                    con_t.execute("UPDATE produtos SET saldo=?, reservado=? WHERE id=?",
                                  (fis_dep, res2 if res2 is not None else 0, iid))
                con_t.commit()
                if aplicou:
                    marcar(iid, "lançado ✅", "ok", fis=fis_dep)
                    feitos += 1
                else:
                    marcar(iid, "enviado, sem mudança", "erro",
                           fis=fis_dep if fis_dep is not None else fis_antes)
                time.sleep(0.2)
            con_t.close()

            def _fim():
                set_status(f"Lote concluído: {feitos} lançamento(s).")
                btn_lote_ml.config(state="normal")
                preencher_tabela(tv_mov, busca_mov.get())
                preencher_tabela(tv_loc, busca_loc.get())
                resumo = []
                for iid in tv_lote_ml.get_children():
                    st = tv_lote_ml.set(iid, "status")
                    resumo.append({"sku": tv_lote_ml.set(iid, "sku"),
                                   "qtd": tv_lote_ml.set(iid, "qtd"), "status": st})
                proc = [x for x in resumo if x["status"] and "sem quantidade" not in x["status"]]
                if proc:
                    registrar_lote_db(con, "Movimentar em lote",
                                      f"{nomes.get(tipo, tipo)} · {feitos}/{len(proc)} ok · dep. {dep_nome}",
                                      config.operador, len(proc), feitos, proc)
                salvar_rascunhos()
                atualizar_historico()
            root.after(0, _fim)
        threading.Thread(target=_t, daemon=True).start()

    preencher_busca_ml()
    carregar_depositos_ml()

    def _ao_trocar_aba(event=None):
        try:
            aba = notebook.tab(notebook.select(), "text").strip()
            if "Movimentar em lote" in aba:
                carregar_depositos_ml()
            elif "Histórico" in aba:
                atualizar_historico()
        except Exception:
            pass
    notebook.bind("<<NotebookTabChanged>>", _ao_trocar_aba)

    # =========================================================
    # ABA LOCALIZAÇÕES
    # =========================================================
    top_loc = ttk.Frame(aba_loc)
    top_loc.pack(fill="x", padx=12, pady=(12, 4))
    busca_loc = tk.StringVar()
    ttk.Label(top_loc, text="Buscar (SKU / nome / local):").pack(side="left")
    ent_loc = ttk.Entry(top_loc, textvariable=busca_loc, width=42)
    ent_loc.pack(side="left", padx=8)
    ent_loc.bind("<KeyRelease>", lambda e: preencher_tabela(tv_loc, busca_loc.get()))
    ttk.Button(top_loc, text="Carregar localização e saldo",
               command=lambda: iniciar_backfill(forcar=True)).pack(side="right")

    painel_loc = ttk.LabelFrame(aba_loc, text="Alterar localização")
    painel_loc.pack(side="bottom", fill="x", padx=12, pady=(0, 10))

    tv_loc = montar_tabela(aba_loc, lambda e: None)
    ttk.Label(painel_loc, text="Nova localização").grid(row=0, column=0, padx=10, pady=10, sticky="e")
    nova_loc_var = tk.StringVar()
    ttk.Entry(painel_loc, textvariable=nova_loc_var, width=40).grid(row=0, column=1, sticky="w")
    ttk.Button(painel_loc, text="Salvar localização", style="Accent.TButton",
               command=lambda: alterar_localizacao()).grid(row=0, column=2, padx=12)
    ttk.Button(painel_loc, text="Ver cadastro (JSON)",
               command=lambda: ver_cadastro()).grid(row=0, column=3)

    def alterar_localizacao():
        sel = tv_loc.selection()
        if not sel:
            messagebox.showinfo("Localização", "Selecione um produto.")
            return
        pid = sel[0]
        r = con.execute("SELECT * FROM produtos WHERE id=?", (pid,)).fetchone()
        nova = nova_loc_var.get().strip()
        if not nova:
            messagebox.showinfo("Localização", "Digite a nova localização.")
            return
        url = ENDPOINT_PRODUTO.format(id=pid)
        sku, nome, atual = r["sku"], r["nome"], (r["localizacao"] or "—")
        set_status("Lendo cadastro do produto…")

        def _preparar():
            try:
                detalhe = obter_produto_api(client, pid)   # descobre onde fica a localização
            except ta.TinyError as e:
                root.after(0, lambda e=e: (set_status("Pronto."),
                    messagebox.showerror("Erro", f"Não consegui ler o cadastro:\n{e}")))
                return
            caminho = _encontrar_caminho(detalhe, _CAND_LOCAL) or ["localizacao"]
            corpo = montar_put_localizacao(detalhe, caminho, nova)

            def _confirmar_e_enviar():
                set_status("Pronto.")
                if not _confirmar(root, C, json, "Confirmar troca de localização",
                                  [f'Produto: {sku} — {nome}',
                                   f'Localização: {atual}   →   {nova}',
                                   f'Campo no cadastro: {".".join(map(str, caminho))}'],
                                  f"PUT {url}", corpo):
                    return
                set_status("Enviando ao Tiny…")

                def _enviar():
                    try:
                        client.put(url, corpo)
                        atual2 = _buscar_local_profundo(obter_produto_api(client, pid))  # confere
                        if atual2 and atual2.strip() == nova:
                            def ok():
                                con.execute("UPDATE produtos SET localizacao=? WHERE id=?", (nova, pid))
                                con.commit()
                                preencher_tabela(tv_loc, busca_loc.get())
                                preencher_tabela(tv_mov, busca_mov.get())
                                nova_loc_var.set("")
                                set_status("Localização atualizada e confirmada. ✅")
                                messagebox.showinfo("Pronto", "Localização alterada e confirmada no Tiny.")
                            root.after(0, ok)
                        else:
                            root.after(0, lambda: (set_status("O Tiny não alterou a localização."),
                                messagebox.showwarning("Não alterou",
                                    "Enviei a alteração, mas ao reler o cadastro a localização ficou "
                                    f"'{atual2 or '(vazia)'}'.\n\nProvavelmente o campo de localização na "
                                    "sua conta tem outro nome ou caminho. Clique em 'Ver cadastro (JSON)', "
                                    "procure onde está a localização e me mande — eu acerto o campo.")))
                    except ta.TinyError as e:
                        root.after(0, lambda e=e: (set_status("Falha ao alterar."),
                            messagebox.showerror("Erro", f"O Tiny recusou a alteração:\n{e}")))
                threading.Thread(target=_enviar, daemon=True).start()
            root.after(0, _confirmar_e_enviar)
        threading.Thread(target=_preparar, daemon=True).start()

    def ver_cadastro():
        sel = tv_loc.selection()
        if not sel:
            messagebox.showinfo("Cadastro", "Selecione um produto na lista.")
            return
        pid = sel[0]
        set_status("Lendo cadastro…")

        def _t():
            try:
                detalhe = obter_produto_api(client, pid)
            except ta.TinyError as e:
                root.after(0, lambda e=e: (set_status("Pronto."), messagebox.showerror("Erro", str(e))))
                return

            def mostrar():
                set_status("Pronto.")
                win = tk.Toplevel(root)
                win.title("Cadastro do produto (JSON) — procure a localização")
                win.geometry("720x560")
                win.configure(bg=C["BG"])
                visor_texto(win, json.dumps(detalhe, indent=2, ensure_ascii=False))
            root.after(0, mostrar)
        threading.Thread(target=_t, daemon=True).start()

    # =========================================================
    # ABA HISTÓRICO (lotes lançados e lotes em andamento)
    # =========================================================
    ttk.Label(aba_hist, text="Histórico de lotes", style="Title.TLabel").pack(
        anchor="w", padx=12, pady=(12, 4))

    lf_conc = ttk.LabelFrame(aba_hist, text="Lotes lançados")
    lf_conc.pack(fill="both", expand=True, padx=12, pady=(4, 6))
    wrap_h = ttk.Frame(lf_conc)
    wrap_h.pack(fill="both", expand=True, padx=8, pady=8)
    tv_hist = ttk.Treeview(wrap_h, columns=("quando", "tipo", "desc", "res"),
                           show="headings", height=10)
    for _c, _t, _w in [("quando", "Data/hora", 150), ("tipo", "Lote", 150),
                       ("desc", "Detalhe", 320), ("res", "Resultado", 90)]:
        tv_hist.heading(_c, text=_t)
        tv_hist.column(_c, width=_w, anchor="w" if _c in ("tipo", "desc") else "center")
    vsh = ttk.Scrollbar(wrap_h, orient="vertical", command=tv_hist.yview)
    tv_hist.configure(yscrollcommand=vsh.set)
    tv_hist.pack(side="left", fill="both", expand=True)
    vsh.pack(side="right", fill="y")
    ttk.Label(lf_conc, style="Muted.TLabel",
              text="Duplo-clique em um lote para ver os itens.").pack(anchor="w", padx=8, pady=(0, 6))

    lf_rasc = ttk.LabelFrame(aba_hist, text="Não concluídos (em andamento)")
    lf_rasc.pack(fill="x", padx=12, pady=(0, 10))
    rasc_loc_var = tk.StringVar()
    rasc_qtd_var = tk.StringVar()

    lin_rl = ttk.Frame(lf_rasc)
    lin_rl.pack(fill="x", padx=8, pady=(8, 2))
    ttk.Label(lin_rl, textvariable=rasc_loc_var).pack(side="left")
    ttk.Button(lin_rl, text="Descartar", style="Danger.TButton",
               command=lambda: (tv_lista.delete(*tv_lista.get_children()),
                                salvar_rascunhos(), atualizar_historico())).pack(side="right", padx=4)
    ttk.Button(lin_rl, text="Continuar",
               command=lambda: notebook.select(aba_lote)).pack(side="right")

    lin_rq = ttk.Frame(lf_rasc)
    lin_rq.pack(fill="x", padx=8, pady=(2, 8))
    ttk.Label(lin_rq, textvariable=rasc_qtd_var).pack(side="left")
    ttk.Button(lin_rq, text="Descartar", style="Danger.TButton",
               command=lambda: (tv_lote_ml.delete(*tv_lote_ml.get_children()),
                                salvar_rascunhos(), atualizar_historico())).pack(side="right", padx=4)
    ttk.Button(lin_rq, text="Continuar",
               command=lambda: notebook.select(aba_movlote)).pack(side="right")

    def ver_detalhe_lote(event=None):
        sel = tv_hist.selection()
        if not sel:
            return
        r = con.execute("SELECT * FROM lotes_concluidos WHERE id=?", (sel[0],)).fetchone()
        if not r:
            return
        try:
            itens = json.loads(r["resumo"]) if r["resumo"] else []
        except Exception:
            itens = []
        win = tk.Toplevel(root)
        win.title("Detalhe do lote")
        win.geometry("520x460")
        win.configure(bg=C["BG"])
        win.transient(root)
        ttk.Label(win, text=f'{r["tipo"]} — {r["quando"].replace("T", " ")}',
                  style="Title.TLabel").pack(anchor="w", padx=14, pady=(12, 2))
        ttk.Label(win, text=f'{r["descricao"] or ""}   •   operador: {r["operador"] or "—"}',
                  style="Muted.TLabel").pack(anchor="w", padx=14, pady=(0, 6))
        from tkinter import scrolledtext as _sct
        t = _sct.ScrolledText(win, font=(fonte_mono(), 9), bg=C["CARD"], fg=C["TEXT"],
                              insertbackground=C["TEXT"], borderwidth=1, relief="solid")
        t.pack(fill="both", expand=True, padx=14, pady=6)
        linhas = []
        for it in itens:
            extra = it.get("nova", it.get("qtd", ""))
            linhas.append(f'{it.get("sku", "")}    {extra}    →    {it.get("status", "")}')
        t.insert("1.0", "\n".join(linhas) or "(sem itens)")
        t.config(state="disabled")
        ttk.Button(win, text="Fechar", command=win.destroy).pack(pady=(0, 12))
    tv_hist.bind("<Double-1>", ver_detalhe_lote)

    def atualizar_historico():
        tv_hist.delete(*tv_hist.get_children())
        for r in listar_lotes_db(con):
            tv_hist.insert("", "end", iid=str(r["id"]),
                           values=(r["quando"].replace("T", " "), r["tipo"],
                                   r["descricao"] or "", f'{r["ok"]}/{r["total"]}'))
        n_loc = sum(1 for iid in tv_lista.get_children()
                    if not tv_lista.set(iid, "status").strip())
        n_qtd = sum(1 for iid in tv_lote_ml.get_children()
                    if not tv_lote_ml.set(iid, "status").strip())
        rasc_loc_var.set(f"Localização em lote: {n_loc} peça(s) em andamento" if n_loc
                         else "Localização em lote: nada em andamento")
        rasc_qtd_var.set(f"Movimentar em lote: {n_qtd} peça(s) em andamento" if n_qtd
                         else "Movimentar em lote: nada em andamento")

    # =========================================================
    # TEMA (claro / escuro) — troca ao vivo
    # =========================================================
    arvores_tema = [tv_mov, tv_loc, tv_busca, tv_lista, tv_busca_ml, tv_lote_ml, tv_hist]

    def aplicar_tema(modo, salvar=True):
        nova = paleta_do_modo(modo)
        C.clear(); C.update(nova)            # muda no lugar p/ todos os widgets enxergarem
        configurar_estilo(root, C)            # re-aplica os estilos ttk
        root.configure(bg=C["BG"])
        # widgets tk (cores fixas) atualizados na mão
        header.configure(bg=C["PRIMARY"])
        for lb in cabecalho_labels:
            lb.configure(bg=C["PRIMARY"])
        barra.configure(bg=C["STATUS_BG"])
        lbl_status.configure(bg=C["STATUS_BG"], fg=C["TEXT"])
        lbl_credito.configure(bg=C["STATUS_BG"], fg=C["MUTED"])
        # re-aplica as cores das tags em todas as tabelas
        for tv in arvores_tema:
            tv.tag_configure("alt", background=C["ROW_ALT"])
            tv.tag_configure("zero", background=C["ZERO"], foreground=C["TEXT"])
            tv.tag_configure("ok", background=C["TREE_OK"], foreground=C["TEXT"])
            tv.tag_configure("erro", background=C["ZERO"], foreground=C["TEXT"])
        if salvar:
            config.tema = "escuro" if str(modo).lower() == "escuro" else "claro"
            config.salvar()

    # =========================================================
    # ABA CONFIGURAÇÕES
    # =========================================================
    frm = ttk.Frame(aba_cfg)
    frm.pack(fill="x", padx=18, pady=18)
    campos = {}

    def linha(rotulo, chave, mostrar=None):
        r = ttk.Frame(frm)
        r.pack(fill="x", pady=5)
        ttk.Label(r, text=rotulo, width=21).pack(side="left")
        var = tk.StringVar(value=str(getattr(config, chave)))
        ttk.Entry(r, textvariable=var, width=54, show=mostrar).pack(side="left", fill="x", expand=True)
        campos[chave] = var

    linha("Client ID", "client_id")
    linha("Client Secret", "client_secret", mostrar="•")
    linha("Redirect URI", "redirect_uri")
    linha("Seu nome (operador)", "operador")
    linha("Token API v2 (saldos)", "token_v2", mostrar="•")
    ttk.Label(frm, style="Muted.TLabel", wraplength=860, justify="left",
              text=("💡 Token API v2 (opcional, recomendado): com ele o programa baixa o "
                    "saldo de TODOS os produtos de uma vez (segundos, 100 por página) e "
                    "mantém tudo atualizado a cada sincronização — sem precisar buscar "
                    "peça por peça. Gere no Tiny/Olist em: Configurações › API › "
                    "Todas as APIs › Gerar token (API 2.0). Depois cole aqui, clique em "
                    "Salvar e em Sincronizar agora.")).pack(fill="x", pady=(2, 6))

    # seletor de tema (troca na hora e fica salvo nesta máquina)
    rtema = ttk.Frame(frm)
    rtema.pack(fill="x", pady=(12, 4))
    ttk.Label(rtema, text="Tema", width=21).pack(side="left")
    tema_var = tk.StringVar(value=(config.tema or "claro"))
    ttk.Radiobutton(rtema, text="Claro", value="claro", variable=tema_var,
                    command=lambda: aplicar_tema(tema_var.get())).pack(side="left", padx=(0, 14))
    ttk.Radiobutton(rtema, text="Escuro", value="escuro", variable=tema_var,
                    command=lambda: aplicar_tema(tema_var.get())).pack(side="left")

    def salvar_cfg():
        config.client_id = campos["client_id"].get().strip()
        config.client_secret = campos["client_secret"].get().strip()
        config.redirect_uri = campos["redirect_uri"].get().strip()
        config.operador = campos["operador"].get().strip()
        novo_token_v2 = campos["token_v2"].get().strip()
        if novo_token_v2 != (config.token_v2 or ""):
            config.saldos_v2_ultima = ""    # token novo => próxima leitura baixa TUDO
        config.token_v2 = novo_token_v2
        config.salvar()
        atualizar_operador()
        set_status("Configurações salvas.")

    def conectar():
        salvar_cfg()
        if not config.client_id or not config.client_secret:
            messagebox.showwarning("Conectar", "Preencha Client ID e Client Secret.")
            return

        def _t():
            try:
                root.after(0, lambda: set_status("Abrindo navegador para login…"))
                ta.login_navegador(client)
                root.after(0, lambda: (set_status("Conectado ao Tiny. ✅"),
                    messagebox.showinfo("Conectar", "Conectado! Sincronizando a lista…"),
                    sincronizar(auto=False)))
            except ta.TinyError as e:
                root.after(0, lambda e=e: (set_status("Falha ao conectar."),
                                           messagebox.showerror("Conectar", str(e))))
            except Exception as e:      # qualquer outra falha: nunca morrer calado
                root.after(0, lambda e=e: (set_status("Falha ao conectar."),
                    messagebox.showerror("Conectar", f"Erro inesperado no login:\n{type(e).__name__}: {e}")))
        threading.Thread(target=_t, daemon=True).start()

    botoes = ttk.Frame(frm)
    botoes.pack(fill="x", pady=14)
    ttk.Button(botoes, text="🔗  Conectar ao Tiny", style="Accent.TButton",
               command=conectar).pack(side="left")
    ttk.Button(botoes, text="Salvar", command=salvar_cfg).pack(side="left", padx=8)
    ttk.Button(botoes, text="Sincronizar agora",
               command=lambda: sincronizar(auto=False)).pack(side="left", padx=8)
    ttk.Button(botoes, text="Ver JSON bruto", command=lambda: ver_json()).pack(side="left")
    ttk.Button(botoes, text="Cadastro por SKU (diag.)",
               command=lambda: ver_cadastro_sku()).pack(side="left", padx=8)
    ttk.Button(botoes, text="Ver log", command=lambda: ver_log()).pack(side="left", padx=8)

    ttk.Label(frm, style="Muted.TLabel", wraplength=860, justify="left",
              text=("A sincronização (manual e a automática de 5 em 5 min) é SOMENTE LEITURA: "
                    "só atualiza o cache local, nunca escreve no Tiny. A localização vem do "
                    "CADASTRO do produto — o programa a busca em segundo plano e guarda no cache. "
                    "Login em config_estoque_z4.json; cache em estoque_z4.db.")).pack(fill="x", pady=(6, 0))

    def ver_json():
        amostra = client.ultima_resposta_bruta
        if amostra is None:
            messagebox.showinfo("JSON bruto", "Sincronize a lista primeiro.")
            return
        win = tk.Toplevel(root)
        win.title("JSON bruto (1ª resposta de produtos)")
        win.geometry("720x560")
        win.configure(bg=C["BG"])
        visor_texto(win, json.dumps(amostra, indent=2, ensure_ascii=False))

    def ver_cadastro_sku():
        sku = simpledialog.askstring("Diagnóstico — cadastro por SKU",
                                     "Digite o SKU do produto (pai ou variação):", parent=root)
        if not sku:
            return
        sku = sku.strip()
        rows = buscar_produtos(con, sku)
        alvo = None
        for r in rows:
            if (r["sku"] or "").strip().lower() == sku.lower():
                alvo = r
                break
        if alvo is None and rows:
            alvo = rows[0]
        if alvo is None:
            messagebox.showinfo("Diagnóstico", f"Não achei '{sku}' no cache local. "
                                "Sincronize a lista primeiro (ou confira o SKU).")
            return
        set_status(f"Lendo cadastro de {alvo['sku']}…")

        def _t(pid=alvo["id"], sku_alvo=alvo["sku"]):
            try:
                cad = obter_produto_api(client, pid)
            except Exception as e:
                root.after(0, lambda e=e: (set_status("Falha ao ler cadastro."),
                                           messagebox.showerror("Erro", str(e))))
                return

            def _show():
                set_status("Cadastro carregado.")
                win = tk.Toplevel(root)
                win.title(f"Cadastro de {sku_alvo} (JSON)")
                win.geometry("720x560")
                win.configure(bg=C["BG"])
                visor_texto(win, json.dumps(cad, indent=2, ensure_ascii=False))
            root.after(0, _show)
        threading.Thread(target=_t, daemon=True).start()

    def ver_log():
        caminho = client.log_path
        try:
            with open(caminho, "r", encoding="utf-8") as f:
                linhas = f.readlines()
            conteudo = "".join(linhas[-400:]) or "(log vazio)"
        except FileNotFoundError:
            conteudo = "(ainda não há log — faça um lançamento ou uma troca de localização primeiro)"
        except Exception as e:
            conteudo = f"(não consegui ler o log: {e})"

        win = tk.Toplevel(root)
        win.title("Log — o que foi enviado e o que o Tiny respondeu")
        win.geometry("820x560")
        win.configure(bg=C["BG"])
        t = visor_texto(win, conteudo, wrap="word", ver_fim=True)

        rod = ttk.Frame(win)
        rod.pack(fill="x", padx=10, pady=(0, 10))

        def copiar():
            root.clipboard_clear()
            root.clipboard_append(conteudo)
            set_status("Log copiado para a área de transferência.")

        def limpar():
            try:
                open(caminho, "w", encoding="utf-8").close()
                t.config(state="normal")
                t.delete("1.0", "end")
                t.config(state="disabled")
                set_status("Log limpo.")
            except Exception:
                pass

        ttk.Button(rod, text="Copiar tudo", style="Accent.TButton", command=copiar).pack(side="left")
        ttk.Button(rod, text="Limpar log", style="Danger.TButton", command=limpar).pack(side="left", padx=8)
        ttk.Label(rod, style="Muted.TLabel",
                  text="Copie e me mande para eu ver o que o Tiny respondeu.").pack(side="left", padx=8)

    # =========================================================
    # BACKFILL — preenche saldo, localização e vínculo pai/variação
    # (a linha 'def' abaixo tinha sido perdida numa edição: o corpo ficou
    #  "colado" dentro de ver_log e o recurso inteiro parou de funcionar)
    # =========================================================
    def iniciar_backfill(forcar: bool = False):
        if estado["backfill"] or not config.access_token:
            if forcar and not config.access_token:
                notebook.select(aba_cfg)
                messagebox.showwarning("Conexão", "Conecte-se ao Tiny primeiro.")
            return
        estado["backfill"] = True

        def _t():
            try:
                con_t = conectar_db()
                if forcar:
                    rows = con_t.execute("SELECT id, localizacao, pai_id FROM produtos ORDER BY nome").fetchall()
                else:
                    # ORDER BY nome: mesma ordem da lista na tela — o topo da
                    # tabela é preenchido primeiro e o progresso fica visível.
                    rows = con_t.execute(
                        "SELECT id, localizacao, pai_id FROM produtos WHERE localizacao IS NULL "
                        "OR localizacao='' OR saldo IS NULL ORDER BY nome").fetchall()
                pend = [(r["id"], not (r["localizacao"] or "").strip(), r["pai_id"] is None)
                        for r in rows]
                if not pend:
                    con_t.close()
                    return
                try:
                    client._garantir_token()
                except ta.TinyError:
                    con_t.close()
                    return
                total = len(pend)
                root.after(0, lambda: set_status(f"Carregando saldos e localizações… (0/{total})"))

                def buscar(pid, falta_local, pai_desconhecido):
                    # saldos: vêm do mesmo endpoint usado na seleção (confiável)
                    fisico = reservado = None
                    espera = 5
                    for _ in range(4):
                        try:
                            fisico, reservado, _d = extrair_estoque(obter_estoque_api(client, pid))
                            break
                        except ta.NaoAutenticado:
                            return pid, None, None, None, None
                        except ta.TinyError as e:
                            if "429" in str(e):
                                time.sleep(espera); espera = min(espera * 2, 40); continue
                            break
                    # cadastro: lê de quem está sem localização e, no carregamento COMPLETO,
                    # também de quem ainda não teve o vínculo pai/variação mapeado (pai_id nulo).
                    # Não mexe na localização de quem já tem (só usa o cadastro p/ o vínculo).
                    local = None
                    cad = None
                    if falta_local or (forcar and pai_desconhecido):
                        espera = 5
                        for _ in range(4):
                            try:
                                cad = obter_produto_api(client, pid)
                                if falta_local:
                                    local = _buscar_local_profundo(cad)
                                break
                            except ta.NaoAutenticado:
                                break
                            except ta.TinyError as e:
                                if "429" in str(e):
                                    time.sleep(espera); espera = min(espera * 2, 40); continue
                                break
                    return pid, local, fisico, reservado, cad

                feitos = 0
                with ThreadPoolExecutor(max_workers=WORKERS_LOCAL) as ex:
                    futuros = [ex.submit(buscar, pid, fl, pd) for (pid, fl, pd) in pend]
                    for fut in as_completed(futuros):
                        pid, local, fisico, reservado, cad = fut.result()
                        feitos += 1
                        if local:
                            con_t.execute("UPDATE produtos SET localizacao=? WHERE id=?", (local, pid))
                        if fisico is not None:
                            con_t.execute("UPDATE produtos SET saldo=?, reservado=? WHERE id=?",
                                          (fisico, reservado or 0, pid))
                        if cad is not None:
                            # vínculo pai/variação: a variação aponta o pai; o pai lista os filhos.
                            # marca a própria peça como conferida (id do pai, ou ""=sem pai)
                            pai = extrair_pai_id(cad)
                            set_pai(con_t, str(pid), pai if pai else "")
                            for filho in extrair_variacoes_ids(cad):
                                set_pai(con_t, filho, str(pid))
                        if feitos % 10 == 0 or feitos == total:
                            con_t.commit()
                            pct = int(feitos * 100 / total)
                            root.after(0, lambda n=feitos, p=pct: set_status(
                                f"Carregando saldos e localizações que faltam… "
                                f"{n}/{total} ({p}%) — pode usar o programa normalmente"))
                        if feitos % 25 == 0 or feitos == total:
                            root.after(0, lambda: (preencher_tabela(tv_loc, busca_loc.get()),
                                                   preencher_tabela(tv_mov, busca_mov.get())))
                con_t.commit()
                con_t.close()
                root.after(0, lambda: set_status("Saldos e localizações carregados."))
            finally:
                estado["backfill"] = False
        threading.Thread(target=_t, daemon=True).start()

    # ---------- sincronização ----------
    def sincronizar(auto: bool):
        if estado["sincronizando"]:
            return
        if not config.access_token:
            if not auto:
                notebook.select(aba_cfg)
                messagebox.showwarning("Conexão", "Conecte-se ao Tiny primeiro.")
            return
        estado["sincronizando"] = True
        set_status("Sincronizando (somente leitura)…")

        def _falhou(status, popup_msg, warning=False):
            def _f():
                set_status(status)
                if not auto:
                    (messagebox.showwarning if warning else messagebox.showerror)("Sincronização", popup_msg)
            root.after(0, _f)

        def _t():
            try:
                con_thread = conectar_db()
                qtd = sincronizar_lista(client, con_thread)

                # ---- saldos em massa (API v2), se o token estiver configurado ----
                # 1ª vez: baixa TUDO (data antiga). Depois: só o que mudou desde a
                # última leitura — normalmente 1 página em ~1 segundo, a cada 5 min.
                msg_v2 = ""
                token_v2 = (config.token_v2 or "").strip()
                if token_v2:
                    inicio = datetime.now()
                    data_ref = (config.saldos_v2_ultima or "").strip() or "01/01/2015"
                    try:
                        root.after(0, lambda: set_status(
                            "Baixando saldos de todos os produtos (em massa)…"))
                        atualizados = baixar_saldos_v2(
                            con_thread,
                            lambda data, pag: ta.listar_estoque_v2(token_v2, data, pag),
                            data_ref)
                        # marca a leitura com 30 min de folga p/ nunca perder mudança
                        config.saldos_v2_ultima = (inicio - timedelta(minutes=30)
                                                   ).strftime("%d/%m/%Y %H:%M:%S")
                        config.salvar()
                        if atualizados:
                            msg_v2 = f" · {atualizados} saldo(s) em massa"
                    except ta.TinyError as e:
                        msg_v2 = " · saldos em massa: erro (ver log)"
                        client._log(f"SALDOS V2 erro: {e}")
                con_thread.close()

                def ok():
                    preencher_tabela(tv_mov, busca_mov.get())
                    preencher_tabela(tv_loc, busca_loc.get())
                    preencher_busca_lote(busca_lote.get())
                    preencher_busca_ml(busca_ml.get())
                    agora = datetime.now().strftime("%H:%M:%S")
                    sync_var.set(f"sincronização: {agora} · {qtd} produtos")
                    set_status(f"Sincronizado: {qtd} produtos.{msg_v2}")
                    iniciar_backfill()      # completa o que faltar (um a um)
                root.after(0, ok)
            except ta.NaoAutenticado:
                _falhou("Sessão expirada — reconecte (Configurações).",
                        "Sessão expirada. Reconecte na aba Configurações.", warning=True)
            except ta.TinyError as e:
                _falhou(f"Falha ao sincronizar: {e}", f"O Tiny recusou a sincronização:\n\n{e}")
            except Exception as e:
                import traceback
                tb = traceback.format_exc()[-900:]
                _falhou(f"Erro inesperado: {e}", f"Erro inesperado ao sincronizar:\n\n{e}\n\n{tb}")
            finally:
                estado["sincronizando"] = False
        threading.Thread(target=_t, daemon=True).start()

    def loop_sync():
        sincronizar(auto=True)
        root.after(INTERVALO_SYNC_MS, loop_sync)

    # ---------- rascunhos de lote: auto-salvar, restaurar e salvar ao fechar ----------
    def _coletar_rascunho_local():
        itens = []
        for iid in tv_lista.get_children():
            if tv_lista.set(iid, "status").strip():
                continue
            itens.append({"id": iid, "sku": tv_lista.set(iid, "sku"),
                          "produto": tv_lista.set(iid, "produto"),
                          "atual": tv_lista.set(iid, "atual"), "nova": tv_lista.set(iid, "nova")})
        return {"itens": itens} if itens else None

    def _coletar_rascunho_qtd():
        itens = []
        for iid in tv_lote_ml.get_children():
            if tv_lote_ml.set(iid, "status").strip():
                continue
            itens.append({"id": iid, "sku": tv_lote_ml.set(iid, "sku"),
                          "produto": tv_lote_ml.set(iid, "produto"),
                          "fisico": tv_lote_ml.set(iid, "fisico"), "qtd": tv_lote_ml.set(iid, "qtd")})
        if not itens:
            return None
        return {"tipo": tipo_lote_var.get(), "obs": obs_lote_var.get(), "itens": itens}

    def salvar_rascunhos():
        try:
            salvar_rascunho_db(con, "localizacao", _coletar_rascunho_local())
            salvar_rascunho_db(con, "quantidade", _coletar_rascunho_qtd())
        except Exception:
            pass

    def restaurar_rascunhos():
        d = carregar_rascunho_db(con, "localizacao")
        if d and d.get("itens"):
            for it in d["itens"]:
                if it.get("id") and it["id"] not in tv_lista.get_children():
                    val = (it.get("nova") or "").strip()
                    val = "" if val == DICA_CELULA else val      # ignora texto-guia antigo
                    tv_lista.insert("", "end", iid=it["id"],
                                    values=(it.get("sku", ""), it.get("produto", ""),
                                            it.get("atual", "—"), "", ""))
                    caixas_loc["garantir"](it["id"], val)
        d2 = carregar_rascunho_db(con, "quantidade")
        if d2 and d2.get("itens"):
            tipo_lote_var.set(d2.get("tipo", "E"))
            obs_lote_var.set(d2.get("obs", ""))
            for it in d2["itens"]:
                if it.get("id") and it["id"] not in tv_lote_ml.get_children():
                    val = (it.get("qtd") or "").strip()
                    val = "" if val == DICA_CELULA else val      # ignora texto-guia antigo
                    tv_lote_ml.insert("", "end", iid=it["id"],
                                      values=(it.get("sku", ""), it.get("produto", ""),
                                              it.get("fisico", ""), "", ""))
                    caixas_ml["garantir"](it["id"], val)

    def _auto_salvar():
        salvar_rascunhos()
        root.after(15000, _auto_salvar)

    def _ao_fechar():
        salvar_rascunhos()
        root.destroy()

    restaurar_rascunhos()
    atualizar_historico()
    root.protocol("WM_DELETE_WINDOW", _ao_fechar)
    root.after(15000, _auto_salvar)

    preencher_tabela(tv_mov)
    preencher_tabela(tv_loc)
    if not config.access_token:
        notebook.select(aba_cfg)
    else:
        sincronizar(auto=False)
    root.after(INTERVALO_SYNC_MS, loop_sync)

    root.mainloop()
    con.close()


def _confirmar(root, C, json_mod, titulo, linhas, url, corpo) -> bool:
    import tkinter as tk
    from tkinter import ttk, scrolledtext

    win = tk.Toplevel(root)
    win.title(titulo)
    win.geometry("580x460")
    win.configure(bg=C["BG"])
    win.transient(root)
    win.grab_set()

    ttk.Label(win, text=titulo, style="Title.TLabel").pack(anchor="w", padx=16, pady=(14, 8))
    for ln in linhas:
        ttk.Label(win, text=ln).pack(anchor="w", padx=16, pady=2)
    ttk.Label(win, text=f"Requisição: {url}", style="Muted.TLabel").pack(anchor="w", padx=16, pady=(10, 0))
    ttk.Label(win, text="Corpo (JSON) que será enviado:", style="Muted.TLabel").pack(anchor="w", padx=16)
    t = scrolledtext.ScrolledText(win, height=9, font=(fonte_mono(), 9),
                                  bg=C["CARD"], fg=C["TEXT"], insertbackground=C["TEXT"],
                                  borderwidth=1, relief="solid")
    t.pack(fill="both", expand=True, padx=16, pady=6)
    t.insert("1.0", json_mod.dumps(corpo, indent=2, ensure_ascii=False))
    t.config(state="disabled")

    resultado = {"ok": False}
    rod = ttk.Frame(win)
    rod.pack(fill="x", pady=(4, 12))
    ttk.Button(rod, text="Confirmar e enviar", style="Accent.TButton",
               command=lambda: (resultado.__setitem__("ok", True), win.destroy())).pack(side="right", padx=16)
    ttk.Button(rod, text="Cancelar", command=win.destroy).pack(side="right")
    win.wait_window()
    return resultado["ok"]


def _confirmar_lote(root, C, validos, invalidos) -> bool:
    import tkinter as tk
    from tkinter import ttk, scrolledtext

    win = tk.Toplevel(root)
    win.title("Confirmar troca de localização em lote")
    win.geometry("560x520")
    win.configure(bg=C["BG"])
    win.transient(root)
    win.grab_set()

    ttk.Label(win, text=f"Trocar a localização de {len(validos)} item(ns)",
              style="Title.TLabel").pack(anchor="w", padx=16, pady=(14, 4))
    if invalidos:
        ttk.Label(win, text=f"{len(invalidos)} linha(s) com problema serão ignoradas.",
                  style="Muted.TLabel").pack(anchor="w", padx=16)
    ttk.Label(win, text="Revise antes de processar:", style="Muted.TLabel").pack(
        anchor="w", padx=16, pady=(8, 0))

    t = scrolledtext.ScrolledText(win, height=15, font=(fonte_mono(), 9),
                                  bg=C["CARD"], fg=C["TEXT"], insertbackground=C["TEXT"],
                                  borderwidth=1, relief="solid")
    t.pack(fill="both", expand=True, padx=16, pady=6)
    linhas = [f"{s}   →   {v}" for s, v in validos]
    if invalidos:
        linhas += [""] + [f"IGNORADO: {s}  ({e})" for s, e in invalidos]
    t.insert("1.0", "\n".join(linhas))
    t.config(state="disabled")

    resultado = {"ok": False}
    rod = ttk.Frame(win)
    rod.pack(fill="x", pady=(4, 12))
    ttk.Button(rod, text="Confirmar e trocar", style="Accent.TButton",
               command=lambda: (resultado.__setitem__("ok", True), win.destroy())).pack(side="right", padx=16)
    ttk.Button(rod, text="Cancelar", command=win.destroy).pack(side="right")
    win.wait_window()
    return resultado["ok"]


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        msg = traceback.format_exc()
        try:
            with open(os.path.join(_base_dir(), "erro_estoque_z4.txt"), "w", encoding="utf-8") as f:
                f.write(msg)
        except Exception:
            pass
        try:
            import tkinter as tk
            from tkinter import scrolledtext
            r = tk.Tk()
            r.title("Erro ao iniciar o Estoque Z4")
            r.geometry("700x440")
            t = scrolledtext.ScrolledText(r, wrap="word", font=(fonte_mono(), 9))
            t.pack(fill="both", expand=True, padx=8, pady=8)
            t.insert("1.0", ("DICA: 'No module named tiny_api' = deixe tiny_api.py na mesma "
                             "pasta deste arquivo.\n\n") + msg)
            r.mainloop()
        except Exception:
            print(msg)
