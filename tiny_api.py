"""
tiny_api.py
-----------
Cliente Tiny (API V3) dedicado ao app de ESTOQUE da Z4.
Autossuficiente: faz a conexão OAuth do zero (inclusive o login pelo navegador)
e guarda o token num arquivo PRÓPRIO (config_estoque_z4.json).

Suporta GET, POST e PUT em JSON. Só usa a biblioteca padrão do Python.
"""

from __future__ import annotations

import json
import os
import sys
import time
import secrets
import threading
import urllib.parse
import urllib.request
import urllib.error
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer

API_BASE = "https://api.tiny.com.br/public-api/v3"
OAUTH_AUTH_URL = "https://accounts.tiny.com.br/realms/tiny/protocol/openid-connect/auth"
OAUTH_TOKEN_URL = "https://accounts.tiny.com.br/realms/tiny/protocol/openid-connect/token"

# API 2.0 (token próprio da conta): usada SÓ para ler saldos em massa,
# porque a V3 não tem consulta de estoque em lote (só um produto por vez).
API2_ESTOQUE_URLS = (
    "https://api.tiny.com.br/api2/lista.atualizacoes.estoque.php",
    "https://api.tiny.com.br/api2/lista.atualizacoes.estoque",
)


def _base_dir() -> str:
    if getattr(sys, "frozen", False):          # rodando como .exe (PyInstaller)
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


CONFIG_PATH = os.path.join(_base_dir(), "config_estoque_z4.json")


@dataclass
class Config:
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = "http://localhost:8123/callback"
    operador: str = ""
    tema: str = "claro"
    token_v2: str = ""              # token da API 2.0 (saldos em massa) — opcional
    saldos_v2_ultima: str = ""      # última leitura de saldos ("dd/mm/aaaa hh:mm:ss")
    access_token: str = ""
    refresh_token: str = ""
    access_token_expira_em: float = 0.0

    @classmethod
    def carregar(cls, caminho: str = CONFIG_PATH) -> "Config":
        if os.path.exists(caminho):
            try:
                with open(caminho, "r", encoding="utf-8") as f:
                    dados = json.load(f)
                return cls(**{k: v for k, v in dados.items() if k in cls.__annotations__})
            except Exception:
                pass
        return cls()

    def salvar(self, caminho: str = CONFIG_PATH) -> None:
        with open(caminho, "w", encoding="utf-8") as f:
            json.dump(self.__dict__, f, indent=2, ensure_ascii=False)


class TinyError(Exception):
    pass


class NaoAutenticado(TinyError):
    pass


class TinyClient:
    def __init__(self, config: Config):
        self.config = config
        self.ultima_resposta_bruta = None
        self.log_path = None          # se definido, grava as escritas e os erros aqui
        # Controle de ritmo (evita 429): no mínimo este intervalo entre requisições.
        # 1.1s ≈ 54/min — seguro para o plano básico (60/min). Planos maiores podem reduzir.
        self.intervalo_min = 1.1
        self._lock = threading.Lock()
        self._proximo_permitido = 0.0

    def _log(self, texto: str) -> None:
        if not self.log_path:
            return
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {texto}\n")
        except Exception:
            pass

    def _aguardar_vez(self) -> None:
        """
        Espaça as requisições para respeitar o limite por minuto do Tiny.
        Reserva um horário sob a trava (rapidíssimo) e dorme FORA dela — assim nenhuma
        requisição fica presa esperando outra (evita travamento/starvation).
        """
        with self._lock:
            agora = time.monotonic()
            momento = self._proximo_permitido if self._proximo_permitido > agora else agora
            self._proximo_permitido = momento + self.intervalo_min
        espera = momento - time.monotonic()
        if espera > 0:
            time.sleep(espera)

    # ---------------- OAuth ----------------
    def url_autorizacao(self, state: str) -> str:
        params = {
            "client_id": self.config.client_id,
            "redirect_uri": self.config.redirect_uri,
            "response_type": "code",
            "scope": "openid",
            "state": state,
        }
        return f"{OAUTH_AUTH_URL}?{urllib.parse.urlencode(params)}"

    def trocar_codigo_por_token(self, code: str) -> None:
        self._guardar_token(self._post_token({
            "grant_type": "authorization_code",
            "client_id": self.config.client_id,
            "client_secret": self.config.client_secret,
            "code": code,
            "redirect_uri": self.config.redirect_uri,
        }))

    def renovar_token(self) -> None:
        if not self.config.refresh_token:
            raise NaoAutenticado("Sem refresh_token. Clique em 'Conectar ao Tiny'.")
        try:
            self._guardar_token(self._post_token({
                "grant_type": "refresh_token",
                "client_id": self.config.client_id,
                "client_secret": self.config.client_secret,
                "refresh_token": self.config.refresh_token,
            }))
        except NaoAutenticado:
            raise
        except TinyError as e:
            # refresh_token vencido/revogado: em vez de um erro críptico de OAuth,
            # avisa claramente que é só reconectar.
            raise NaoAutenticado("Sessão expirada — clique em 'Conectar ao Tiny' na aba "
                                 f"Configurações para entrar de novo. (detalhe: {e})") from e

    def _post_token(self, dados: dict) -> dict:
        corpo = urllib.parse.urlencode(dados).encode("utf-8")
        req = urllib.request.Request(
            OAUTH_TOKEN_URL, data=corpo,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raise TinyError(f"Falha no OAuth ({e.code}): "
                            f"{e.read().decode('utf-8', 'ignore')}") from e
        except urllib.error.URLError as e:
            raise TinyError(f"Sem conexão com o Tiny: {e.reason}") from e

    def _guardar_token(self, token: dict) -> None:
        self.config.access_token = token.get("access_token", "")
        if token.get("refresh_token"):
            self.config.refresh_token = token["refresh_token"]
        self.config.access_token_expira_em = time.time() + max(
            0, int(token.get("expires_in", 0)) - 60)
        self.config.salvar()

    def _garantir_token(self) -> None:
        if not self.config.access_token:
            raise NaoAutenticado("Conecte-se ao Tiny primeiro.")
        if time.time() >= self.config.access_token_expira_em:
            self.renovar_token()

    # ---------------- Requisições ----------------
    def _request(self, metodo: str, caminho: str, params: dict | None = None,
                 corpo: dict | None = None, _tentativa: int = 0) -> dict:
        self._garantir_token()
        self._aguardar_vez()
        url = f"{API_BASE}{caminho}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        dados = None
        headers = {
            "Authorization": f"Bearer {self.config.access_token}",
            "Accept": "application/json",
        }
        if corpo is not None:
            dados = json.dumps(corpo).encode("utf-8")
            headers["Content-Type"] = "application/json"
        if metodo != "GET":
            corpo_txt = json.dumps(corpo, ensure_ascii=False)[:900] if corpo is not None else "(vazio)"
            self._log(f"{metodo} {caminho} | corpo enviado: {corpo_txt}")
        req = urllib.request.Request(url, data=dados, headers=headers, method=metodo)
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                texto = resp.read().decode("utf-8")
                status = getattr(resp, "status", None) or resp.getcode()
                if metodo != "GET":
                    self._log(f"{metodo} {caminho} -> OK {status} | resposta: {texto[:900]}")
                return json.loads(texto) if texto.strip() else {}
        except urllib.error.HTTPError as e:
            texto = e.read().decode("utf-8", "ignore")
            if e.code != 429:
                self._log(f"{metodo} {caminho} -> ERRO {e.code} | {texto[:900]}")
            if e.code == 401:
                raise NaoAutenticado(f"401 — token inválido/expirado: {texto}") from e
            if e.code == 429:
                if _tentativa < 5:
                    retry = e.headers.get("Retry-After") if e.headers else None
                    try:
                        espera = float(retry) if retry else 0.0
                    except ValueError:
                        espera = 0.0
                    if espera <= 0:
                        espera = min(2 ** _tentativa, 30) + 1
                    self._log(f"{metodo} {caminho} -> 429, aguardando {espera:g}s e tentando de novo")
                    time.sleep(espera)
                    return self._request(metodo, caminho, params, corpo, _tentativa + 1)
                raise TinyError(f"429 — limite de requisições do Tiny atingido mesmo após esperar. "
                                f"{texto}") from e
            raise TinyError(f"Erro {e.code} em {metodo} {caminho}: {texto}") from e
        except urllib.error.URLError as e:
            self._log(f"{metodo} {caminho} -> SEM CONEXÃO: {e.reason}")
            raise TinyError(f"Sem conexão com o Tiny: {e.reason}") from e

    def get(self, caminho: str, params: dict | None = None) -> dict:
        return self._request("GET", caminho, params=params)

    def post(self, caminho: str, corpo: dict) -> dict:
        return self._request("POST", caminho, corpo=corpo)

    def put(self, caminho: str, corpo: dict) -> dict:
        return self._request("PUT", caminho, corpo=corpo)


# ---------------------------------------------------------------------------
# API 2.0 — saldos em massa (lista.atualizacoes.estoque)
# ---------------------------------------------------------------------------
def listar_estoque_v2(token: str, data_alteracao: str, pagina: int = 1) -> dict:
    """
    Lê os saldos alterados desde 'data_alteracao' (dd/mm/aaaa [hh:mm:ss]),
    100 produtos por página. Retorna o dict 'retorno' da API.
    Consulta vazia => {'produtos': [], 'numero_paginas': 0} (não é erro).
    """
    corpo = urllib.parse.urlencode({
        "token": token,
        "formato": "json",
        "dataAlteracao": data_alteracao,
        "pagina": int(pagina),
    }).encode("utf-8")
    ultimo_erro: Exception | None = None
    dados = None
    for url in API2_ESTOQUE_URLS:          # tenta com e sem o sufixo .php
        req = urllib.request.Request(
            url, data=corpo,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                dados = json.loads(resp.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as e:
            if e.code == 404:
                ultimo_erro = e
                continue
            raise TinyError(f"Saldos (API v2): HTTP {e.code}: "
                            f"{e.read().decode('utf-8', 'ignore')[:300]}") from e
        except urllib.error.URLError as e:
            raise TinyError(f"Saldos (API v2): sem conexão: {e.reason}") from e
        except ValueError as e:
            raise TinyError("Saldos (API v2): resposta não é JSON — confira o token.") from e
    if dados is None:
        raise TinyError(f"Saldos (API v2): endpoint não encontrado. {ultimo_erro}")

    ret = dados.get("retorno") or {}
    status = str(ret.get("status", "")).strip().lower()
    if status != "ok":
        erros = ret.get("erros") or []
        txt = "; ".join(str((x or {}).get("erro", x)) for x in erros if x)
        txt = txt or f"código {ret.get('codigo_erro')}"
        # "consulta não retornou registros" = simplesmente nada mudou
        if str(ret.get("codigo_erro")) == "20" or "retornou registros" in txt.lower():
            return {"produtos": [], "numero_paginas": 0}
        raise TinyError(f"Saldos (API v2): {txt}")
    return ret


# ---------------------------------------------------------------------------
# Login pelo navegador (abre o navegador, captura o code no localhost)
# ---------------------------------------------------------------------------
class _CallbackHandler(BaseHTTPRequestHandler):
    code_recebido = None
    state_esperado = None

    def do_GET(self):  # noqa: N802
        params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        code = params.get("code", [None])[0]
        state = params.get("state", [None])[0]
        ok = code and (state == _CallbackHandler.state_esperado)
        if ok:
            _CallbackHandler.code_recebido = code
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.end_headers()
        msg = ("Conectado com sucesso! Pode fechar esta aba e voltar ao programa."
               if ok else "Falha na autenticacao. Volte ao programa e tente de novo.")
        self.wfile.write(f"<html><body style='font-family:sans-serif;text-align:center;"
                         f"margin-top:80px'><h2>{msg}</h2></body></html>".encode("utf-8"))

    def log_message(self, *args):
        pass


def login_navegador(client: TinyClient, timeout_s: int = 180) -> None:
    """Abre o navegador, captura o 'code' no localhost e troca por token."""
    import webbrowser

    parsed = urllib.parse.urlparse(client.config.redirect_uri)
    host = parsed.hostname or "localhost"
    port = parsed.port or 8123

    state = secrets.token_urlsafe(16)
    _CallbackHandler.code_recebido = None
    _CallbackHandler.state_esperado = state

    try:
        servidor = HTTPServer((host, port), _CallbackHandler)
    except OSError as e:
        raise TinyError(
            f"Não consegui abrir a porta {port} para receber o login — ela já está em uso.\n"
            "Feche o outro programa que estiver fazendo login no Tiny (ou a janela "
            "anterior deste) e tente de novo.") from e
    # atende várias requisições até chegar o code (o navegador pode pedir
    # favicon etc. antes do redirect — uma única handle_request() perdia o login)
    servidor.timeout = 5
    webbrowser.open(client.url_autorizacao(state))
    fim = time.time() + timeout_s
    try:
        while time.time() < fim and not _CallbackHandler.code_recebido:
            servidor.handle_request()
    finally:
        servidor.server_close()

    if not _CallbackHandler.code_recebido:
        raise TinyError("Não recebi o código de autorização (tempo esgotado ou recusado).")
    client.trocar_codigo_por_token(_CallbackHandler.code_recebido)
