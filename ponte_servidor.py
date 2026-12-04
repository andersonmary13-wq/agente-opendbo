"""Transporte do painel para o contrato VIP do emulador."""

from __future__ import annotations

import ipaddress
import json
import math
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from ponte import Estado, MAX_ESTADO_BYTES, agora_ms

VERSAO_API = 1


class SemRedirecionamento(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def endpoint_valido(url: str) -> str:
    u = urlsplit(url)
    if not u.hostname or u.username or u.password or u.query or u.fragment:
        raise ValueError("Informe um endereço do servidor sem credenciais ou parâmetros.")
    if u.scheme == "http":
        try:
            local = ipaddress.ip_address(u.hostname).is_loopback
        except ValueError:
            local = u.hostname == "localhost"
        if not local:
            raise ValueError("Use HTTPS no endereço remoto do serviço VIP.")
    elif u.scheme != "https":
        raise ValueError("Informe o endereço completo do serviço VIP com https://.")
    return url.rstrip("/")


class PonteServidor:
    """O IP, portas e endereços dos recursos pertencem ao servidor configurado."""

    def __init__(self, endpoint: str, token: str, abrir_url=None):
        self.endpoint = endpoint_valido(endpoint)
        if not token or "\n" in token or "\r" in token:
            raise ValueError("Informe a credencial de sessão do serviço VIP.")
        self.token = token
        self.sessao: str | None = None
        self.personagem: int | None = None
        self.servidor_id = None
        self.mapas = {}
        self.sequencia = 0
        self.ultima_falha = ""
        self._abrir_url = abrir_url or build_opener(ProxyHandler({}), SemRedirecionamento()).open

    def _chamar(self, caminho: str, dados=None):
        headers = {"Authorization": f"Bearer {self.token}", "Accept": "application/json"}
        corpo = None if dados is None else json.dumps(dados, ensure_ascii=False).encode("utf-8")
        if corpo is not None:
            headers["Content-Type"] = "application/json"
        req = Request(f"{self.endpoint}/api/agente/v{VERSAO_API}/{caminho}", data=corpo, headers=headers)
        try:
            with self._abrir_url(req, timeout=2.5) as resposta:
                bruto = resposta.read(MAX_ESTADO_BYTES + 1)
            if len(bruto) > MAX_ESTADO_BYTES:
                raise RuntimeError("O serviço VIP respondeu com dados acima do limite.")
            resultado = json.loads(bruto)
        except HTTPError as erro:
            if erro.code in (401, 403):
                raise RuntimeError("A sessão VIP expirou ou o servidor recusou a autorização.") from None
            if erro.code == 409:
                raise RuntimeError("O personagem ou a revisão da sessão mudou no servidor.") from None
            raise RuntimeError(f"O serviço VIP respondeu com HTTP {erro.code}.") from None
        except (OSError, URLError, HTTPException, ValueError, UnicodeError):
            raise RuntimeError("O serviço VIP está indisponível no endereço configurado.") from None
        if not isinstance(resultado, dict) or resultado.get("api_version") != VERSAO_API:
            raise RuntimeError("A versão do serviço VIP é incompatível com este painel.")
        if self.servidor_id is not None and resultado.get("server_id") != self.servidor_id:
            raise RuntimeError("O endereço respondeu por outra instalação. Confirme o servidor antes de continuar.")
        return resultado

    def listar_personagens(self) -> list[dict]:
        r = self._chamar("personagens")
        identidade = r.get("server_id")
        if not isinstance(identidade, str) or not identidade.strip():
            raise RuntimeError("O serviço não identificou a instalação do OpenDBO.")
        mapas, personagens = r.get("maps", []), r.get("characters")
        if not isinstance(mapas, list) or not isinstance(personagens, list):
            raise RuntimeError("O serviço enviou uma lista de mapas ou personagens inválida.")
        for registros in (mapas, personagens):
            if any(not isinstance(item, dict) or type(item.get("id")) is not int
                   or not isinstance(item.get("name"), str) or not item["name"].strip()
                   for item in registros):
                raise RuntimeError("O serviço enviou um mapa ou personagem sem identificação válida.")
            if (len({item["name"] for item in registros}) != len(registros)
                    or len({item["id"] for item in registros}) != len(registros)):
                raise RuntimeError("O serviço enviou mapas ou personagens duplicados.")
        self.servidor_id = identidade
        self.mapas = {mapa["name"]: mapa["id"] for mapa in mapas}
        return personagens

    def abrir_sessao(self, personagem: int) -> None:
        if self.servidor_id is None:
            raise RuntimeError("Leia a lista de personagens para verificar a instalação.")
        if self.personagem == personagem and self.sessao:
            return
        if self.sessao:
            raise RuntimeError("Pare a sessão anterior antes de escolher outro personagem.")
        r = self._chamar("sessoes", {"character_id": personagem, "server_id": self.servidor_id})
        if r.get("character_id") != personagem or not r.get("session"):
            raise RuntimeError("O servidor não confirmou o personagem escolhido.")
        self.sessao, self.personagem = str(r["session"]), personagem

    def ler(self) -> Estado | None:
        if not self.sessao:
            return None
        try:
            pacote = self._chamar(f"sessoes/{quote(self.sessao, safe='')}/estado")
            dados = pacote["state"]
            if (dados.get("schema") != 1 or self.sessao != dados.get("session") or
                    dados.get("server_id") != self.servidor_id or not dados.get("map_version")):
                raise RuntimeError("A leitura chegou para uma sessão diferente.")
            estado = Estado(dados)
            if (not all(math.isfinite(valor) for valor in estado.ponto)
                    or not isinstance(estado.personagem.get("name", ""), str)
                    or not isinstance(dados.get("map_name", ""), str)):
                raise RuntimeError("O estado do mapa chegou com dados inválidos.")
            if estado.chave[1] != self.personagem or not estado.atualizado:
                raise RuntimeError("O estado do personagem mudou. Retome após reler a sessão.")
            self.ultima_falha = ""
            return estado
        except (RuntimeError, KeyError, TypeError, ValueError, OverflowError, AttributeError) as erro:
            self.ultima_falha = str(erro)
            return None

    def reservar(self, estado: Estado) -> int:
        self.sequencia = max(self.sequencia + 1, agora_ms(), int(estado.resultado.get("seq", 0)) + 1)
        return self.sequencia

    def enviar(self, estado: Estado, acao: str, *args: int | float | str, sequencia=None) -> int:
        if not estado.atualizado or (acao != "stop" and not estado.focado):
            raise RuntimeError("O servidor ainda não liberou a sessão para agir.")
        sessao, cid, mundo, mapa, instancia = estado.chave
        if not self.sessao or sessao != self.sessao or cid != self.personagem:
            raise RuntimeError("O comando faz parte de outra sessão.")
        if estado.dados.get("server_id") != self.servidor_id or not estado.dados.get("map_version"):
            raise RuntimeError("O comando pertence a outra instalação ou a uma versão de mapa desconhecida.")
        agora = agora_ms()
        seq = self.reservar(estado) if sequencia is None else sequencia
        corpo = {"seq": seq, "character_id": cid, "world_id": mundo, "map_id": mapa,
                 "instance_id": instancia, "observed_at": estado.dados["timestamp_ms"],
                 "server_id": self.servidor_id, "map_version": estado.dados["map_version"],
                 "expires_at": agora + 2600, "action": acao, "args": list(args)}
        r = self._chamar(f"sessoes/{quote(sessao, safe='')}/comandos", corpo)
        if r.get("seq") != seq or r.get("session") != sessao:
            raise RuntimeError("A resposta não confirma a identidade do comando. Reenvio suspenso.")
        return seq

    def encerrar(self) -> None:
        if not self.sessao:
            return
        r = self._chamar(f"sessoes/{quote(self.sessao, safe='')}/encerrar",
                         {"character_id": self.personagem, "server_id": self.servidor_id})
        if r.get("session") != self.sessao or r.get("closed") is not True:
            raise RuntimeError("O servidor ainda não confirmou o encerramento.")
        self.sessao = self.personagem = None
