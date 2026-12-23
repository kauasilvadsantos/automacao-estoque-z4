"""Cópia local em SQLite: produtos, movimentos e lotes."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Optional

from .ajustes import DB_PATH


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
