"""Regras do estoque, sem rede e sem tela.

Aqui fica a trava de nunca zerar uma peça (validar_movimento) e a leitura dos
campos que o Tiny devolve em formatos diferentes.
"""

from __future__ import annotations

import copy
from datetime import datetime
from typing import Any, Optional

from .ajustes import _CAND_DISPONIVEL, _CAND_LOCAL, _CAND_RESERVADO, _CAND_SALDO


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
    Ex.: ('Entrada de nota', 'ANA') -> 'Entrada de nota - ANA'.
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
