"""Sessão nativa x64 para o OpenDBO de teste em loopback.

Os tamanhos incluem o opcode quando vêm das structs C++. O atributo corpo
dos quadros e os argumentos de enviar excluem os dois bytes do opcode.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from hashlib import sha3_256
from pathlib import Path
from queue import Empty, Full, Queue
from threading import Event, Thread
from typing import Callable
import ipaddress
import math
import socket
import struct
import time
import uuid
from xml.etree import ElementTree


AUTH_SUCCESS, CHARACTER_SUCCESS, GAME_SUCCESS = 100, 200, 500
UA_LOGIN_REQ, UA_LOGIN_DISCONNECT_REQ = 101, 102
AU_LOGIN_RES, AU_LOGIN_DISCONNECT_RES = 1001, 1002
UC_LOGIN_REQ, UC_CHARACTER_SERVERLIST_REQ = 2001, 2002
UC_CHARACTER_ADD_REQ, UC_CHARACTER_SELECT_REQ = 2004, 2006
UC_CHARACTER_EXIT_REQ, UC_CHARACTER_LOAD_REQ = 2007, 2008
UC_CONNECT_WAIT_CHECK_REQ = 2010
CU_SERVER_FARM_INFO, CU_SERVER_CHANNEL_INFO, CU_LOGIN_RES = 3001, 3002, 3003
CU_CHARACTER_SERVERLIST_RES, CU_CHARACTER_ADD_RES = 3004, 3006
CU_CHARACTER_SELECT_RES, CU_CHARACTER_INFO, CU_CHARACTER_LOAD_RES = 3008, 3009, 3010
CU_CHARACTER_EXIT_RES = 3011
CU_CONNECT_WAIT_CHECK_RES, CU_CONNECT_WAIT_COUNT_NFY = 3016, 3017
UG_CHAR_READY_TO_SPAWN, UG_CHAR_READY = 4024, 4025
UG_GAME_ENTER_REQ, UG_GAME_LEAVE_REQ = 4038, 4039
UG_ENTER_WORLD, UG_LOADING_COMPLETE_NFY = 4041, 4042
UG_CLIENT_INFO_NFY = 4328
GU_AVATAR_INFO_END, GU_AVATAR_WORLD_INFO, GU_AVATAR_CHAR_INFO = 5001, 5005, 5007
GU_ENTER_WORLD_COMPLETE, GU_GAME_ENTER_RES, GU_GAME_LEAVE_RES = 5019, 5021, 5022
UC_HELLO_RO, CU_HELLO_RO, CU_PERFIL_LOCAL = 61000, 61001, 61047

_CABECALHO = struct.Struct("<HH4xQ")
_OPCODE = struct.Struct("<H")
_LIMITE_IO = 3 * 1024 * 1024
_LIMITE_QUADROS = 4096
_VERSAO_DBO = (1, 69)
_NOME_TESTE = "AgenteTeste"
PERSONAGENS_DE_PROVA = (_NOME_TESTE, "AgenteTeste2")
_SYS_ALIVE = 1
_INTERVALO_ALIVE = 5.0
_INTERVALO_INFO_JOGO = 110.0
_LIMITE_RELOGIO_INFO = 108
_VERSAO_PERFIL, _SCHEMA_HELLO, _SCHEMA_PERFIL = 6, 1, 7
_CAPACIDADES_PERFIL = 1 | 4096
# sGU_AVATAR_CHAR_INFO.sPcProfile.byBindType, sem o opcode no corpo.
_OFFSET_VINCULO_AVATAR = 409
_OFFSET_IDENTIDADE_AVATAR = 11
_OFFSET_ZENI_AVATAR = 401
_VINCULO = struct.Struct("<BII")
_LIMITE_TELEMETRIA = 128
_PRAZO_MANUTENCAO_SECUNDARIA = 0.05


class ErroSessao(RuntimeError):
    """Falha de conexão, integridade ou resposta do OpenDBO."""


@dataclass(frozen=True)
class Quadro:
    opcode: int
    corpo: bytes = field(repr=False)


@dataclass(frozen=True)
class Personagem:
    id: int
    nome: str
    nivel: int
    raca: int
    classe: int
    mundo_tabela: int
    mundo_id: int
    posicao: tuple[float, float, float]
    tutorial_concluido: bool
    exclusao_pendente: bool
    renomeacao_pendente: bool


@dataclass(frozen=True)
class Canal:
    id: int
    ocupacao: int
    capacidade: int


@dataclass
class _InfoJogo:
    inicio: float
    proximo: float
    ultimo_relogio: int | None = None

    def corpo(self, agora: float, relogio: int) -> bytes:
        acelerado = self.ultimo_relogio is not None and relogio - self.ultimo_relogio < _LIMITE_RELOGIO_INFO
        # A sessão sem renderização não registra movimentos de câmera.
        return struct.pack("<f?I", agora - self.inicio, acelerado, 0)


def _ipv4_loopback(host: str) -> str:
    if host.lower().rstrip(".") == "localhost":
        return "127.0.0.1"
    try:
        endereco = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError:
        raise ErroSessao("O teste requer um endereço IPv4 local.") from None
    if not endereco.is_loopback:
        raise ErroSessao("O endpoint anunciado não pertence ao loopback do PC.")
    return str(endereco)


def _texto_utf16(texto: str, campo: str, maximo: int = 16) -> bytes:
    if "\x00" in texto:
        raise ErroSessao(f"{campo} inválido.")
    dados = texto.encode("utf-16-le")
    if not 0 < len(dados) <= maximo * 2:
        raise ErroSessao(f"Tamanho inválido para {campo}.")
    return dados.ljust(34, b"\x00")


def _ucs2_texto(dados: bytes) -> str:
    try:
        return dados.decode("utf-16-le").partition("\x00")[0]
    except UnicodeDecodeError:
        raise ErroSessao("O servidor devolveu um nome inválido.") from None


def _endpoint(corpo: bytes, inicio: int) -> tuple[str, int]:
    try:
        endereco = corpo[inicio:inicio + 65].partition(b"\x00")[0].decode("ascii")
    except UnicodeDecodeError:
        raise ErroSessao("Endereço inválido na resposta do servidor.") from None
    return _ipv4_loopback(endereco), struct.unpack_from("<H", corpo, inicio + 65)[0]


def _personagem(linha: bytes, exclusoes: set[int]) -> Personagem:
    if len(linha) != 220:
        raise ErroSessao("O resumo do personagem não usa a estrutura esperada.")
    char_id, = struct.unpack_from("<I", linha)
    mundo_tabela, mundo_id, x, y, z = struct.unpack_from("<IIfff", linha, 47)
    return Personagem(
        char_id, _ucs2_texto(linha[4:38]), linha[46], linha[38], linha[39],
        mundo_tabela, mundo_id, (x, y, z), bool(linha[198]), char_id in exclusoes,
        bool(linha[203]),
    )


def _sucesso(quadro: Quadro, esperado: int, etapa: str, tamanho: int | None = None) -> bytes:
    corpo = quadro.corpo
    if len(corpo) < 2 or (tamanho is not None and len(corpo) + 2 != tamanho):
        raise ErroSessao(f"{etapa} devolveu um pacote de tamanho inesperado.")
    codigo, = struct.unpack_from("<H", corpo)
    if codigo != esperado:
        raise ErroSessao(f"{etapa} recusado pelo servidor (código {codigo}).")
    return corpo


class _TelemetriaConexao:
    def __init__(self, observador: Callable[[dict], None] | None):
        self.recentes = deque(maxlen=_LIMITE_TELEMETRIA)
        self._observador = observador
        self._fila = Queue(maxsize=_LIMITE_TELEMETRIA) if observador is not None else None
        self._encerrada = Event()
        if self._fila is not None:
            try:
                Thread(target=self._entregar, name="dbo-telemetria-rede", daemon=True).start()
            except RuntimeError:
                self._fila = None

    def publicar(self, evento: dict) -> None:
        self.recentes.append(evento)
        if self._fila is not None and not self._encerrada.is_set():
            try:
                self._fila.put_nowait(evento)
            except Full:
                pass  # A sessão mantém seu histórico local mesmo se o observador atrasar.

    def _entregar(self) -> None:
        while not self._encerrada.is_set() or not self._fila.empty():
            try:
                evento = self._fila.get(timeout=0.25)
            except Empty:
                continue
            try:
                self._observador(dict(evento))
            except Exception:
                pass  # O observador não participa do transporte ou do encerramento.

    def fechar(self) -> None:
        self._encerrada.set()


class _Conexao:
    def __init__(self, destino: tuple[str, int], nome: str, timeout: float, telemetria: _TelemetriaConexao):
        host, porta = destino
        if not 0 < porta < 65536:
            raise ErroSessao(f"Porta inválida para {nome}.")
        self.nome = nome
        self._telemetria = telemetria
        self._inicio = time.monotonic()
        self._ultima_leitura: float | None = None
        self._ultimo_sinal: float | None = None
        self._ultimo_relatorio: float | None = None
        self._intervalo_sinal_ms: int | None = None
        self._intervalo_relatorio_ms: int | None = None
        self._erro_manutencao: OSError | None = None
        self.sock = None
        try:
            self.sock = socket.create_connection((_ipv4_loopback(host), porta), timeout=timeout)
            self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        except OSError as erro:
            self._falha("conectar", erro)
            if self.sock is not None:
                try:
                    self.sock.close()
                except OSError:
                    pass
            raise
        self.sequencia_envio = 0
        self.sequencia_recebida = 0
        self.dados = bytearray()
        self.pendentes: deque[Quadro] = deque()
        self.bytes_pendentes = 0
        self.proximo_alive = time.monotonic() + _INTERVALO_ALIVE
        self.info_jogo: _InfoJogo | None = None
        self._registrar("conectado")

    def _registrar(self, evento: str, agora: float | None = None, **detalhes) -> None:
        if agora is None:
            agora = time.monotonic()

        def desde(instante: float | None) -> int | None:
            return None if instante is None else round((agora - instante) * 1000)

        self._telemetria.publicar({
            "evento": evento, "canal": self.nome, "idade_ms": desde(self._inicio),
            "instante_monotonico_ms": round(agora * 1000),
            "desde_leitura_ms": desde(self._ultima_leitura),
            "desde_sinal_ms": desde(self._ultimo_sinal), "intervalo_sinal_ms": self._intervalo_sinal_ms,
            "desde_relatorio_ms": desde(self._ultimo_relatorio),
            "intervalo_relatorio_ms": self._intervalo_relatorio_ms, **detalhes,
        })

    def _falha(self, operacao: str, erro: OSError) -> None:
        self._registrar("falha", operacao=operacao, erro=type(erro).__name__,
                        errno=erro.errno, winerror=getattr(erro, "winerror", None))

    def _expirou(self, operacao: str, mensagem: str) -> None:
        self._registrar("aguardando_dados", operacao=operacao, erro="prazo_local")
        raise TimeoutError(mensagem)

    def iniciar_info_jogo(self) -> None:
        agora = time.monotonic()
        self.info_jogo = _InfoJogo(agora, agora + _INTERVALO_INFO_JOGO)

    def enviar(self, opcode: int, corpo: bytes, timeout: float) -> None:
        total = 2 + len(corpo)
        if not 0 < opcode <= 0xFFFF or total > 0x7FFF:
            raise ErroSessao("Opcode ou comprimento inválido.")
        cabecalho = _CABECALHO.pack(total, self.sequencia_envio, 0)
        try:
            self.sock.settimeout(timeout)
            self.sock.sendall(cabecalho + _OPCODE.pack(opcode) + corpo)
        except OSError as erro:
            self._falha("enviar", erro)
            raise
        self.sequencia_envio = (self.sequencia_envio + 1) & 0xFFFF

    def _proximo_timer(self) -> float:
        if self._erro_manutencao is not None:
            return math.inf
        if self.info_jogo is None:
            return self.proximo_alive
        return min(self.proximo_alive, self.info_jogo.proximo)

    def _manter_prazos(self, limite: float, secundaria: _Conexao | None) -> None:
        agora = time.monotonic()
        if limite <= agora:
            return
        self._manter_vivo(agora, limite - agora)
        if secundaria is not None and secundaria._proximo_timer() < limite:
            agora = time.monotonic()
            if secundaria._proximo_timer() <= agora < limite:
                try:
                    secundaria._manter_vivo(agora, min(limite - agora, _PRAZO_MANUTENCAO_SECUNDARIA))
                except OSError as erro:
                    # O envio com falha já foi registrado. A etapa que precisar deste canal recebe o erro.
                    secundaria._erro_manutencao = erro

    def _carregar(self, necessario: int, limite: float, secundaria: _Conexao | None = None) -> None:
        while len(self.dados) < necessario:
            self._manter_prazos(limite, secundaria)
            proximo_envio = self._proximo_timer()
            if secundaria is not None:
                proximo_envio = min(proximo_envio, secundaria._proximo_timer())
            agora = time.monotonic()
            sobra = limite - agora
            if sobra <= 0:
                self._expirou("receber", f"Expirou a espera de dados em {self.nome}.")
            try:
                self.sock.settimeout(min(sobra, max(0.001, proximo_envio - agora)))
                trecho = self.sock.recv(65536)
            except OSError as erro:
                if isinstance(erro, TimeoutError) and erro.errno is None and getattr(erro, "winerror", None) is None:
                    continue
                self._falha("receber", erro)
                raise
            if not trecho:
                self._registrar("falha", operacao="receber", erro="servico_encerrou_canal")
                raise ErroSessao(f"O servidor encerrou o canal {self.nome}.")
            self._ultima_leitura = time.monotonic()
            self.dados.extend(trecho)

    def proximo(self, limite: float, secundaria: _Conexao | None = None) -> Quadro:
        self._manter_prazos(limite, secundaria)
        self._carregar(_CABECALHO.size, limite, secundaria)
        tamanho, sequencia, _ = _CABECALHO.unpack_from(self.dados)
        if tamanho < 2 or tamanho & 0x8000 or sequencia != self.sequencia_recebida:
            self._registrar("falha", operacao="receber", erro="cabecalho_incompativel")
            raise ErroSessao(f"Cabeçalho nativo incompatível em {self.nome}.")
        fim = _CABECALHO.size + tamanho
        self._carregar(fim, limite, secundaria)
        opcode, = _OPCODE.unpack_from(self.dados, _CABECALHO.size)
        quadro = Quadro(opcode, bytes(self.dados[_CABECALHO.size + 2:fim]))
        del self.dados[:fim]
        self.sequencia_recebida = (sequencia + 1) & 0xFFFF
        return quadro

    def _manter_vivo(self, agora: float, timeout: float) -> None:
        limite = agora + timeout
        if agora >= self.proximo_alive:
            self.enviar(_SYS_ALIVE, b"", timeout)
            self.proximo_alive = agora + _INTERVALO_ALIVE
            enviado = time.monotonic()
            if self._ultimo_sinal is not None:
                self._intervalo_sinal_ms = round((enviado - self._ultimo_sinal) * 1000)
            self._ultimo_sinal = enviado
            self._registrar("sinal_enviado", enviado)
            agora = enviado
        if self.info_jogo is not None and self.info_jogo.proximo <= agora < limite:
            relogio = int(time.time())
            self.enviar(UG_CLIENT_INFO_NFY, self.info_jogo.corpo(agora, relogio), limite - agora)
            self.info_jogo.ultimo_relogio = relogio
            self.info_jogo.proximo = agora + _INTERVALO_INFO_JOGO
            enviado = time.monotonic()
            if self._ultimo_relatorio is not None:
                self._intervalo_relatorio_ms = round((enviado - self._ultimo_relatorio) * 1000)
            self._ultimo_relatorio = enviado
            self._registrar("relatorio_enviado", enviado)

    def guardar(self, quadro: Quadro) -> None:
        if len(self.pendentes) >= _LIMITE_QUADROS or self.bytes_pendentes + len(quadro.corpo) > _LIMITE_IO:
            self._registrar("falha", operacao="receber", erro="fila_de_quadros_cheia")
            raise ErroSessao(f"Fila de mensagens não processadas excedida em {self.nome}.")
        self.pendentes.append(quadro)
        self.bytes_pendentes += len(quadro.corpo)

    def tirar(self, indice: int = 0) -> Quadro:
        quadro = self.pendentes[indice]
        del self.pendentes[indice]
        self.bytes_pendentes -= len(quadro.corpo)
        return quadro

    def fechar(self) -> None:
        self.sock.close()
        self.dados.clear()
        self.pendentes.clear()
        self.bytes_pendentes = 0
        self._registrar("fechado")


class SessaoDBO:
    """Login, lobby e entrada no PC. Cada conexão tem sequência própria."""

    def __init__(self, auth: tuple[str, int], timeout: float = 8.0, *, confirmar_perfil_local: bool = True,
                 observador_conexao: Callable[[dict], None] | None = None):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("O tempo de espera precisa ser positivo.")
        self.auth = (_ipv4_loopback(auth[0]), auth[1])
        self.timeout = timeout
        self._telemetria = _TelemetriaConexao(observador_conexao)
        self._conexoes: dict[str, _Conexao] = {}
        self._conta: int | None = None
        self._farm: int | None = None
        self._lista: tuple[Personagem, ...] | None = None
        self._carregamento_solicitado = False
        self._tentou_criar = False
        self._spawn_iniciado = False
        self._confirmar_perfil_local = confirmar_perfil_local
        self._perfis: dict[int, int] = {}
        self.canais: tuple[Canal, ...] = ()
        self.personagem: Personagem | None = None
        self.handle: int | None = None
        self.mundo_id: int | None = None
        self.mundo_tabela: int | None = None
        self.posicao: tuple[float, float, float] | None = None
        self.ponto_retorno: tuple[int, int, int] | None = None
        self.zeni_inicial: int | None = None
        self.exp_inicial: int | None = None
        self.exp_max_inicial: int | None = None
        self.lp_inicial: int | None = None
        self.ep_inicial: int | None = None
        self.deslocamento_objetos: int | None = None

    @classmethod
    def de_cliente(cls, pasta_cliente: str | Path, timeout: float = 8.0, *,
                   confirmar_perfil_local: bool = True,
                   observador_conexao: Callable[[dict], None] | None = None) -> SessaoDBO:
        config = Path(pasta_cliente) / "ConfigOptions.xml"
        try:
            op = ElementTree.parse(config).getroot().find("op")
            if op is None:
                raise KeyError("op")
            return cls((op.attrib["ip"], int(op.attrib["port"])), timeout,
                       confirmar_perfil_local=confirmar_perfil_local, observador_conexao=observador_conexao)
        except (OSError, ElementTree.ParseError, KeyError, ValueError):
            raise ErroSessao("ConfigOptions.xml inválido na pasta do cliente de teste.") from None

    def __enter__(self) -> SessaoDBO:
        return self

    def __exit__(self, *exc: object) -> None:
        self.fechar()

    def _conectar(self, canal: str, destino: tuple[str, int]) -> None:
        if canal in self._conexoes:
            raise ErroSessao(f"O canal {canal} já está aberto.")
        self._conexoes[canal] = _Conexao(destino, canal, self.timeout, self._telemetria)

    def _canal(self, canal: str) -> _Conexao:
        try:
            conexao = self._conexoes[canal]
        except KeyError:
            raise ErroSessao(f"O canal {canal} ainda está fechado.") from None
        if conexao._erro_manutencao is not None:
            raise conexao._erro_manutencao
        return conexao

    def _canal_secundario(self, canal: str) -> _Conexao | None:
        if canal == "game":
            return self._conexoes.get("char")
        if canal == "char":
            return self._conexoes.get("game")
        return None

    def _desconectar(self, canal: str) -> None:
        conexao = self._conexoes.pop(canal, None)
        if conexao is not None:
            conexao.fechar()

    def enviar(self, opcode: int, corpo: bytes = b"", *, canal: str = "game") -> None:
        self._canal(canal).enviar(opcode, corpo, self.timeout)

    def manter_jogo(self) -> None:
        self._canal("game")._manter_vivo(time.monotonic(), self.timeout)

    def telemetria_conexao(self) -> list[dict]:
        """Devolve o histórico recente sem depender da entrega ao observador opcional."""
        return [dict(evento) for evento in self._telemetria.recentes.copy()]

    def receber(self, *, canal: str = "game", timeout: float | None = None) -> Quadro:
        conexao = self._canal(canal)
        if conexao.pendentes:
            return conexao.tirar()
        limite = time.monotonic() + (self.timeout if timeout is None else timeout)
        return conexao.proximo(limite, self._canal_secundario(canal))

    def aguardar(self, opcode, *, canal: str = "game", timeout: float | None = None) -> Quadro:
        aceitos = {opcode} if isinstance(opcode, int) else set(opcode)
        conexao = self._canal(canal)
        for indice, quadro in enumerate(conexao.pendentes):
            if quadro.opcode in aceitos:
                return conexao.tirar(indice)
        secundaria = self._canal_secundario(canal)
        limite = time.monotonic() + (self.timeout if timeout is None else timeout)
        while time.monotonic() < limite:
            quadro = conexao.proximo(limite, secundaria)
            if quadro.opcode in aceitos:
                return quadro
            conexao.guardar(quadro)
        conexao._expirou("aguardar", f"O pacote esperado não chegou no canal {canal}.")

    def autenticar(self, usuario: str, senha: str) -> None:
        if self._conta is not None or self._conexoes:
            raise ErroSessao("A sessão já iniciou a autenticação.")
        nome = _texto_utf16(usuario, "usuário", 15)
        if len(usuario) < 3 or "\x00" in senha or not 0 < len(senha.encode("utf-16-le")) <= 32:
            raise ErroSessao("Comprimento inválido do usuário ou da senha.")
        # O cliente Windows converte WCHAR com a página ANSI antes do SHA3.
        material = senha.encode("mbcs")
        digest = sha3_256(material).hexdigest().encode("ascii")
        mac = uuid.getnode().to_bytes(6, "big")
        if not any(mac) or mac[0] & 1:
            raise ErroSessao("O Windows não forneceu um endereço de adaptador válido.")

        try:
            self._conectar("auth", self.auth)
            corpo = nome + digest + b"\x00" + struct.pack("<HH6s", *_VERSAO_DBO, mac)
            self.enviar(UA_LOGIN_REQ, corpo, canal="auth")
            resposta = _sucesso(self.aguardar(AU_LOGIN_RES, canal="auth"), AUTH_SUCCESS, "Login", 795)
            conta, = struct.unpack_from("<I", resposta, 52)
            farm = resposta[56]
            quantidade = resposta[62]
            if not conta or not 1 <= quantidade <= 10:
                raise ErroSessao("O AuthServer não forneceu o destino de personagens.")
            locais = [63 + indice * 73 for indice in range(quantidade)]
            inicio = min(locais, key=lambda pos: struct.unpack_from("<I", resposta, pos + 67)[0])
            destino = _endpoint(resposta, inicio)
            chave = resposta[36:52]
            self.enviar(UA_LOGIN_DISCONNECT_REQ, nome + b"\x01", canal="auth")
            self.aguardar(AU_LOGIN_DISCONNECT_RES, canal="auth")
            self._desconectar("auth")
            self._conectar("char", destino)
            self.enviar(UC_LOGIN_REQ, struct.pack("<I16sB", conta, chave, farm), canal="char")
            lobby = _sucesso(self.aguardar(CU_LOGIN_RES, canal="char"), CHARACTER_SUCCESS, "Lobby", 13)
            if self._confirmar_perfil_local:
                self._negociar_perfil()
            self._conta = conta
            self._farm = lobby[2]
        except (OSError, ErroSessao):
            for canal in tuple(self._conexoes):
                self._desconectar(canal)
            raise

    def _escolher_farm(self) -> int:
        if self._farm != 255:
            return self._farm
        self.enviar(UC_CHARACTER_SERVERLIST_REQ, canal="char")
        _sucesso(self.aguardar(CU_CHARACTER_SERVERLIST_RES, canal="char"),
                 CHARACTER_SUCCESS, "Lista de servidores", 4)
        farm = self.aguardar(CU_SERVER_FARM_INFO, canal="char").corpo
        if not farm or farm[0] == 255:
            raise ErroSessao("O lobby não anunciou um servidor de jogo.")
        self._farm = farm[0]
        return self._farm

    def _negociar_perfil(self) -> None:
        # Nesta instalação o cliente original negocia a leitura de perfil após CU_LOGIN_RES.
        self.enviar(UC_HELLO_RO, struct.pack("<HHII", _VERSAO_PERFIL, _SCHEMA_HELLO,
                                             _CAPACIDADES_PERFIL, 0), canal="char")
        resposta = self.aguardar(CU_HELLO_RO, canal="char").corpo
        if len(resposta) != 14:
            raise ErroSessao("O lobby devolveu uma negociação de perfil incompatível.")
        versao, schema, codigo, capacidades, _ = struct.unpack("<HHHII", resposta)
        if (versao, schema, codigo) != (_VERSAO_PERFIL, _SCHEMA_HELLO, 0) or capacidades & _CAPACIDADES_PERFIL != _CAPACIDADES_PERFIL:
            raise ErroSessao("O lobby recusou a versão de perfil da instalação de teste.")

    def _confirmar_dbo(self, ficha: Personagem) -> None:
        if not self._confirmar_perfil_local:
            return
        limite = time.monotonic() + self.timeout
        while ficha.id not in self._perfis:
            sobra = limite - time.monotonic()
            if sobra <= 0:
                raise TimeoutError("O lobby ainda não verificou o perfil da ficha selecionada.")
            resposta = self.aguardar(CU_PERFIL_LOCAL, canal="char", timeout=sobra).corpo
            if len(resposta) != 287:
                raise ErroSessao("O lobby devolveu um perfil com tamanho inesperado.")
            versao, schema, resultado, conta, char_id = struct.unpack_from("<HHHII", resposta)
            if (versao, schema, conta) != (_VERSAO_PERFIL, _SCHEMA_PERFIL, self._conta):
                raise ErroSessao("O perfil devolvido não pertence à sessão autenticada.")
            self._perfis[char_id] = resultado
        if self._perfis[ficha.id] != 1:  # NoProfile é a identificação nativa emitida pelo QueryServer.
            raise ErroSessao(f"O QueryServer ainda não confirmou a ficha como DBO nativo (código {self._perfis[ficha.id]}).")

    def listar_personagens(self) -> tuple[Personagem, ...]:
        if self._conta is None or self.personagem is not None:
            raise ErroSessao("A lista de personagens requer o lobby autenticado.")
        if self._lista is not None:
            return self._lista
        if self._carregamento_solicitado:
            raise ErroSessao("Abra uma nova sessão para consultar a lista após uma leitura incompleta.")
        farm = self._escolher_farm()
        self._carregamento_solicitado = True
        self.enviar(UC_CHARACTER_LOAD_REQ, struct.pack("<IB", self._conta, farm), canal="char")
        _sucesso(self.aguardar(CU_CHARACTER_LOAD_RES, canal="char"), CHARACTER_SUCCESS, "Lista de personagens", 7)
        dados = self.aguardar(CU_CHARACTER_INFO, canal="char").corpo
        if len(dados) < 65 or dados[64] > 8 or len(dados) < 65 + dados[64] * 220:
            raise ErroSessao("O lobby devolveu uma lista de personagens inválida.")
        exclusoes = {id_ for id_, tempo in struct.iter_unpack("<II", dados[:64]) if tempo}
        resumo = tuple(_personagem(dados[i:i + 220], exclusoes)
                       for i in range(65, 65 + dados[64] * 220, 220))
        if len({item.id for item in resumo}) != len(resumo) or len({item.nome.casefold() for item in resumo}) != len(resumo):
            raise ErroSessao("A lista do lobby tem identidades duplicadas.")
        canal = self.aguardar(CU_SERVER_CHANNEL_INFO, canal="char").corpo
        if not canal or canal[0] > 10 or len(canal) < 1 + canal[0] * 119:
            raise ErroSessao("O lobby devolveu uma lista de canais inválida.")
        canais = []
        for i in range(1, 1 + canal[0] * 119, 119):
            id_farm, id_canal, visivel, estado, capacidade, ocupacao = struct.unpack_from("<BBBBII", canal, i)
            if id_farm == farm and id_canal < 9 and visivel and estado in (0, 3) and ocupacao < capacidade:
                canais.append(Canal(id_canal, ocupacao, capacidade))
        self.canais = tuple(canais)
        self._lista = resumo
        return resumo

    def criar_personagem_teste(self, nome: str) -> Personagem:
        if nome not in PERSONAGENS_DE_PROVA or self._tentou_criar or self.personagem is not None:
            raise ErroSessao("A criação exige uma sessão de lobby com um nome de teste autorizado.")
        fichas = self.listar_personagens()
        if len(fichas) >= 8 or any(ficha.nome.casefold() == nome.casefold() for ficha in fichas):
            raise ErroSessao("O nome de teste já existe ou o lobby está cheio.")
        self._tentou_criar = True
        # DBO nativo: humano, artista marcial, masculino, aparência 1.
        corpo = _texto_utf16(nome, "personagem") + struct.pack("<8BI", 0, 0, 0, 1, 1, 1, 1, 0, 0)
        self.enviar(UC_CHARACTER_ADD_REQ, corpo, canal="char")
        resposta = _sucesso(self.aguardar(CU_CHARACTER_ADD_RES, canal="char"), CHARACTER_SUCCESS, "Criação", 224)
        ficha = _personagem(resposta[2:], set())
        if ficha.nome != nome or ficha.raca != 0 or ficha.classe != 0 or ficha.nivel != 1:
            raise ErroSessao("O servidor devolveu uma ficha diferente da criação solicitada.")
        self._lista = (*fichas, ficha)
        return ficha

    def entrar(self, nome: str = _NOME_TESTE, *, tutorial: bool = True) -> Personagem:
        if self.personagem is not None or "game" in self._conexoes or self._tentou_criar:
            raise ErroSessao("Abra uma nova sessão para entrar após criar uma ficha ou acessar o mundo.")
        fichas = self.listar_personagens()
        if not self.canais:
            raise ErroSessao("Não há canal comum disponível no servidor de testes.")
        ficha = next((p for p in fichas if p.nome.casefold() == nome.casefold()), None)
        if ficha is None:
            raise ErroSessao("O personagem solicitado não aparece no lobby.")
        if ficha.exclusao_pendente or ficha.renomeacao_pendente:
            raise ErroSessao("A ficha tem exclusão ou renomeação pendente.")
        self._confirmar_dbo(ficha)
        canal = min(self.canais, key=lambda item: (item.ocupacao / item.capacidade, item.id))
        self.enviar(UC_CONNECT_WAIT_CHECK_REQ, bytes((canal.id,)), canal="char")
        espera = self.aguardar((CU_CONNECT_WAIT_CHECK_RES, CU_CONNECT_WAIT_COUNT_NFY), canal="char")
        if espera.opcode == CU_CONNECT_WAIT_COUNT_NFY:
            limite = time.monotonic() + self.timeout
            while espera.opcode == CU_CONNECT_WAIT_COUNT_NFY:
                if len(espera.corpo) != 4:
                    raise ErroSessao("O lobby devolveu uma posição de fila inválida.")
                if struct.unpack("<I", espera.corpo)[0] == 0:
                    break
                sobra = limite - time.monotonic()
                if sobra <= 0:
                    raise TimeoutError("O lobby ainda não liberou a fila do canal.")
                espera = self.aguardar((CU_CONNECT_WAIT_CHECK_RES, CU_CONNECT_WAIT_COUNT_NFY), canal="char", timeout=sobra)
        if espera.opcode == CU_CONNECT_WAIT_CHECK_RES:
            _sucesso(espera, CHARACTER_SUCCESS, "Seleção do canal", 4)
        self.enviar(UC_CHARACTER_SELECT_REQ, struct.pack("<IB", ficha.id, canal.id), canal="char")
        entrada = _sucesso(self.aguardar(CU_CHARACTER_SELECT_RES, canal="char"), CHARACTER_SUCCESS,
                           "Seleção do personagem", 91)
        id_, = struct.unpack_from("<I", entrada, 2)
        if id_ != ficha.id:
            raise ErroSessao("O lobby autorizou a entrada de outro personagem.")
        self._conectar("game", _endpoint(entrada, 22))
        try:
            chave = entrada[6:22]
            usar_tutorial = tutorial and not ficha.tutorial_concluido
            self.enviar(UG_GAME_ENTER_REQ, struct.pack("<II16s?", self._conta, ficha.id, chave, usar_tutorial))
            _sucesso(self.aguardar(GU_GAME_ENTER_RES), GAME_SUCCESS, "Entrada no GameServer", 79)
            self.enviar(UC_CHARACTER_EXIT_REQ, b"\x02", canal="char")
            _sucesso(self.aguardar(CU_CHARACTER_EXIT_RES, canal="char"), CHARACTER_SUCCESS,
                     "Saída do CharServer", 22)
            self._desconectar("char")
            avatar = self.aguardar(GU_AVATAR_CHAR_INFO).corpo
            if len(avatar) < _OFFSET_VINCULO_AVATAR + _VINCULO.size:
                raise ErroSessao("O GameServer devolveu um avatar inválido.")
            if struct.unpack_from("<I", avatar, _OFFSET_IDENTIDADE_AVATAR)[0] != ficha.id:
                raise ErroSessao("O avatar do GameServer diverge da ficha selecionada.")
            self.handle, = struct.unpack_from("<I", avatar)
            self.ponto_retorno = _VINCULO.unpack_from(avatar, _OFFSET_VINCULO_AVATAR)
            self.zeni_inicial, = struct.unpack_from("<I", avatar, _OFFSET_ZENI_AVATAR)
            self.exp_inicial, self.exp_max_inicial = struct.unpack_from("<II", avatar, _OFFSET_ZENI_AVATAR - 8)
            # Este GameServer preenche os recursos atuais em sPC_PROFILE ao entrar.
            self.lp_inicial, self.ep_inicial = struct.unpack_from("<iH", avatar, 379)
            self.aguardar(GU_AVATAR_INFO_END)
            self.enviar(UG_ENTER_WORLD)
            mapa = self.aguardar(GU_AVATAR_WORLD_INFO).corpo
            if len(mapa) != 154:
                raise ErroSessao("O GameServer devolveu uma estrutura de mundo inesperada.")
            self.mundo_id, self.mundo_tabela = struct.unpack_from("<II", mapa, 24)
            self.deslocamento_objetos, = struct.unpack_from("<I", mapa, 32)
            self.posicao = struct.unpack_from("<fff", mapa)
            if self.handle == 0xFFFFFFFF or not all(map(math.isfinite, self.posicao)):
                raise ErroSessao("O GameServer devolveu uma posição inválida.")
            self.aguardar(GU_ENTER_WORLD_COMPLETE)
            self.enviar(UG_LOADING_COMPLETE_NFY)
            self.enviar(UG_CHAR_READY_TO_SPAWN)
            self.enviar(UG_CHAR_READY, b"\x00")
            self._canal("game").iniciar_info_jogo()
            self._spawn_iniciado = True
            self.personagem = ficha
            return ficha
        except (OSError, ErroSessao):
            self._desconectar("game")
            raise

    def fechar(self) -> None:
        if self._spawn_iniciado and "game" in self._conexoes:
            try:
                self.enviar(UG_GAME_LEAVE_REQ)
                self.aguardar(GU_GAME_LEAVE_RES, timeout=min(self.timeout, 2.0))
            except (ErroSessao, OSError):
                pass
        for canal in tuple(self._conexoes):
            self._desconectar(canal)
        self._spawn_iniciado = False
        self._telemetria.fechar()
