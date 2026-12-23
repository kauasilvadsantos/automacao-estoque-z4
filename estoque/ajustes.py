"""Endereços da API, nomes de campo e pasta do programa.

O nome dos campos muda conforme a conta do Tiny: confira em "Ver JSON bruto".
"""

from __future__ import annotations

import os
import sys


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


def base_dir() -> str:
    """Pasta do programa: ao lado do .exe, ou a raiz do projeto quando roda pelo Python."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


DB_PATH = os.path.join(base_dir(), "estoque_z4.db")
