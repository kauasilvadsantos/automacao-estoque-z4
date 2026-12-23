import pytest

from estoque import banco
from estoque.leitura import sincronizar_lista
from estoque.regras import compor_observacao, eh_kit, extrair_estoque, montar_put_localizacao, validar_movimento


@pytest.mark.parametrize("tipo, qtd, saldo, passa, novo", [
    ("E", 5, 10, True, 15), ("S", 4, 10, True, 6), ("B", 7, 10, True, 7),
    ("B", 0, 10, False, None),      # balanço para zero
    ("S", 10, 10, False, None),     # saída que zera
    ("S", 11, 10, False, None),     # saída maior que o saldo
    ("S", 1, None, False, None),    # saldo ainda não lido
    ("E", -1, 10, False, None),
])
def test_nunca_zera(tipo, qtd, saldo, passa, novo):
    ok, mensagem, saldo_novo = validar_movimento(tipo, qtd, saldo)
    assert (ok, saldo_novo) == (passa, novo)
    assert passa or mensagem


def test_soma_depositos_e_ignora_o_desconsiderado():
    assert extrair_estoque({"depositos": [
        {"saldo": 8, "reservado": 2}, {"saldo": 4, "reservado": 0},
        {"saldo": 99, "reservado": 0, "desconsiderar": "S"}]}) == (12, 2, 10)


def test_trocar_localizacao_nao_mexe_no_saldo():
    cadastro = {"nome": "Peça", "estoque": {"localizacao": "01-01-A", "quantidade": 9}}
    corpo = montar_put_localizacao(cadastro, ["estoque", "localizacao"], "02-03-B")
    assert corpo == {"nome": "Peça", "estoque": {"localizacao": "02-03-B"}}
    assert cadastro["estoque"]["localizacao"] == "01-01-A"


def test_observacao_leva_o_operador_uma_vez():
    assert compor_observacao("Entrada de nota", "ANA") == "Entrada de nota - ANA"
    assert compor_observacao("Entrada - ANA", "ANA") == "Entrada - ANA"


def test_kit():
    assert eh_kit({"tipo": "K"}) and not eh_kit({"tipo": "P", "sku": "PEC-1"})


class TinyFalso:
    ultima_resposta_bruta = None

    def __init__(self, itens): self.itens = itens
    def get(self, caminho, params=None):
        o = (params or {}).get("offset", 0)
        return {"itens": self.itens[o:o + 100], "paginacao": {"total": len(self.itens)}}


def test_sincronizacao_traz_e_remove(tmp_path, monkeypatch):
    monkeypatch.setattr(banco, "DB_PATH", str(tmp_path / "teste.db"))
    con = banco.conectar_db()
    pecas = [{"id": n, "sku": f"PEC-{n:03}", "descricao": f"Peça {n}"} for n in range(1, 131)]
    sincronizar_lista(TinyFalso(pecas), con)
    assert len(banco.buscar_produtos(con)) == 130
    sincronizar_lista(TinyFalso(pecas[:-1]), con)
    assert banco.buscar_produtos(con, "PEC-130") == []
