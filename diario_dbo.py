"""Diário da sessão nativa x64, atualizado apenas por respostas do GameServer."""

from dataclasses import dataclass, field
from struct import Struct

from Missoes.missoes import No, selecionar_grupo
from sessao_dbo import Quadro


# NtlPacketGU.h. Quadro.corpo já exclui o WORD do opcode.
GU_AVATAR_QUEST_COMPLETE_INFO = 5010
GU_AVATAR_QUEST_PROGRESS_INFO = 5011
GU_QUEST_SVREVT_START_NFY = 5167
GU_QUEST_SVREVT_END_NFY = 5168
GU_QUEST_SVREVT_UPDATE_NFY = 5169
GU_QUEST_GIVEUP_RES = 5170
GU_QUEST_RESET_NFY = 5172
GU_QUEST_FORCED_COMPLETION_NFY = 5174
GU_TS_CONFIRM_STEP_RES = 5187
GU_TS_UPDATE_STATE = 5189

# NtlQuest.h e NtlTSCoreDefine.h.
_LIMITE_MISSOES = 14000
_MAX_ATIVAS = 30
_TAMANHO_PROGRESSO = 85
_SLOTS_EVENTO = 4
_CONTAINER_INVALIDO = 255
_ESTADO_INVALIDO = 0xFFFF
_ESTADO_ERRO_OU_FALHA = 0x0003
_TS_QUEST = 0
_RESULT_SUCCESS = 0
_TIPO_EVENTO_VISITA = 6
# uSTOC_EVT_DATA limita cada categoria, embora o registro persistido reserve quatro slots.
_SLOTS_POR_TIPO = (3, 3, 3, 3, 1, 1, 3)
_LINKS_DE_PASSO = ("yeslnk", "nolnk", "nextlnk", "elnk", "oklnk", "cancellnk", "canclnk")

_CABECALHO_PROGRESSO = Struct("<BHBHBB")
_EVENTO_PROGRESSO = Struct("<BB4I")
_PASSO = Struct("<BHHBBI")
_EVENTO = Struct("<HBB")
_CONTADOR = Struct("<HBBBBi")
_ESTADO = Struct("<BHBHI")
_DOIS_WORDS = Struct("<HH")
_CONCLUSAO_FORCADA = Struct("<HB")


class ErroDiario(ValueError):
    """Pacote de diário incompatível com a revisão x64 usada na prova."""


@dataclass
class _Progresso:
    id: int
    slot: int | None = None
    flags: int = 0
    container: int | None = None
    anterior: int | None = None
    grupo: int | None = None
    info_container: int | None = None
    info_acao: int | None = None
    evento: tuple[int, int] | None = None
    tipo_evento: int | None = None
    valores: list[int | None] = field(default_factory=lambda: [None] * _SLOTS_EVENTO)
    evento_ativo: bool = False
    aceita: bool | None = None


@dataclass(frozen=True)
class _Roteiro:
    containers: dict[int, No]
    antes_do_aceite: frozenset[int]
    repetivel: bool


def _id_evento(container: int, acao: int) -> tuple[int, int] | None:
    if _CONTAINER_INVALIDO in (container, acao):
        return None
    return container, acao


def _valido(id_: int) -> bool:
    return 0 <= id_ < _LIMITE_MISSOES


def _ler_exato(formato: Struct, quadro: Quadro) -> tuple:
    if len(quadro.corpo) != formato.size:
        raise ErroDiario(f"O pacote {quadro.opcode} tem tamanho incompatível com o diário x64.")
    return formato.unpack(quadro.corpo)


def _ler_progresso(corpo: bytes) -> dict[int, _Progresso]:
    if len(corpo) != 1 + _MAX_ATIVAS * _TAMANHO_PROGRESSO or corpo[0] > _MAX_ATIVAS:
        raise ErroDiario("GU_AVATAR_QUEST_PROGRESS_INFO tem tamanho ou contagem inválida.")
    resultado = {}
    for inicio in range(1, 1 + corpo[0] * _TAMANHO_PROGRESSO, _TAMANHO_PROGRESSO):
        versao, id_, slot, flags, atual, anterior = _CABECALHO_PROGRESSO.unpack_from(corpo, inicio)
        if versao != 0 or not _valido(id_) or id_ in resultado:
            raise ErroDiario("O diário tem versão inválida ou uma ficha de missão repetida ou inválida.")
        tc, ta, *contagens = _EVENTO_PROGRESSO.unpack_from(corpo, inicio + 64)
        evento = _id_evento(tc, ta)
        grupo, info_container, info_acao = corpo[inicio + 82:inicio + 85]
        progresso = _Progresso(id_, slot, flags, atual, anterior, grupo, info_container, info_acao)
        if evento is not None:
            progresso.evento = evento
            progresso.evento_ativo = True
            progresso.valores = [n if n <= 0x7FFFFFFF else None for n in contagens]
        resultado[id_] = progresso
    return resultado


class DiarioDBO:
    """Uma instância por sessão. Alimente os quadros do jogo uma vez, na ordem recebida."""

    def __init__(self):
        self._persistidas: set[int] | None = None
        self._concluidas: set[int] = set()
        self._recebeu_progresso = False
        self._registros: dict[int, _Progresso] = {}
        self._roteiros: dict[int, _Roteiro] = {}
        self._ultimos_passos: dict[int, dict] = {}
        self._encerradas: dict[int, str] = {}

    def registrar_roteiro(self, gatilho: No) -> None:
        """Usa o `.t` local para interpretar fases, aceite e términos do grupo principal."""
        id_ = gatilho.props.get("tid")
        if not isinstance(id_, int) or not _valido(id_):
            raise ValueError("O gatilho não contém um ID de missão válido.")
        containers = {no.props["cid"]: no for no in selecionar_grupo(gatilho).filhos
                      if type(no.props.get("cid")) is int}
        visitados = set()
        pre_aceite = set()
        seguintes = [0]
        encontrou_proposta = False
        while seguintes:
            atual = seguintes.pop()
            no = containers.get(atual)
            if no is None or atual in visitados:
                continue
            visitados.add(atual)
            pre_aceite.add(atual)
            if no.tipo == "CDboTSContProposal":
                encontrou_proposta = True
            elif no.tipo != "CDboTSContEnd":
                seguintes.extend(no.props[chave] for chave in ("yeslnk", "nextlnk", "oklnk")
                                 if type(no.props.get(chave)) is int)
        self._roteiros[id_] = _Roteiro(containers, frozenset(pre_aceite if encontrou_proposta else ()),
                                     bool(gatilho.props.get("rq", 0)))
        registro = self._registros.get(id_)
        if registro and registro.evento_ativo:
            registro.tipo_evento = self._tipo_no_roteiro(id_, registro.evento)

    def observar(self, quadro: Quadro) -> bool:
        """Aplica a observação reconhecida. Pacotes alheios não alteram o diário."""
        op, corpo = quadro.opcode, quadro.corpo
        if op == GU_AVATAR_QUEST_COMPLETE_INFO:
            if len(corpo) != _LIMITE_MISSOES // 8:
                raise ErroDiario("O bitmap de missões concluídas tem tamanho incompatível.")
            self._persistidas = {8 * i + bit for i, byte in enumerate(corpo) if byte
                                 for bit in range(8) if byte & (1 << bit)}
        elif op == GU_AVATAR_QUEST_PROGRESS_INFO:
            self._registros = _ler_progresso(corpo)
            for registro in self._registros.values():
                if registro.evento_ativo:
                    registro.tipo_evento = self._tipo_no_roteiro(registro.id, registro.evento)
            self._recebeu_progresso = True
        elif op == GU_TS_CONFIRM_STEP_RES:
            self._confirmar_passo(*_ler_exato(_PASSO, quadro))
        elif op in (GU_QUEST_SVREVT_START_NFY, GU_QUEST_SVREVT_END_NFY):
            self._atualizar_evento(*_ler_exato(_EVENTO, quadro), inicio=op == GU_QUEST_SVREVT_START_NFY)
        elif op == GU_QUEST_SVREVT_UPDATE_NFY:
            id_, tc, ta, tipo, slot, valor = _ler_exato(_CONTADOR, quadro)
            self._atualizar_contador(id_, tc, ta, tipo, slot,
                                     corpo[6] if tipo == _TIPO_EVENTO_VISITA else valor)
        elif op == GU_TS_UPDATE_STATE:
            ts, id_, operacao, flags, _ = _ler_exato(_ESTADO, quadro)
            registro = self._registros.get(id_) if ts == _TS_QUEST else None
            if registro is not None and registro.flags != _ESTADO_INVALIDO and operacao in (0, 1):
                registro.flags = registro.flags | flags if operacao == 0 else registro.flags & ~flags
        elif op == GU_QUEST_GIVEUP_RES:
            id_, resultado = _ler_exato(_DOIS_WORDS, quadro)
            if _valido(id_) and resultado == _RESULT_SUCCESS:
                self._encerrar(id_, "abandonada")
        elif op == GU_QUEST_RESET_NFY:
            ini, fim = _ler_exato(_DOIS_WORDS, quadro)
            self._esquecer(ini, fim)
        elif op == GU_QUEST_FORCED_COMPLETION_NFY:
            id_, completa = _ler_exato(_CONCLUSAO_FORCADA, quadro)
            if not _valido(id_) or completa not in (0, 1):
                raise ErroDiario("A notificação de conclusão contém ID ou booleano inválido.")
            if completa:
                self._concluidas.add(id_)
            else:
                self._concluidas.discard(id_)
                if self._persistidas is not None:
                    self._persistidas.discard(id_)
        else:
            return False
        return True

    def _confirmar_passo(self, ts: int, resultado: int, id_: int, atual: int, proximo: int, _: int) -> None:
        if ts != _TS_QUEST or not _valido(id_):
            return
        roteiro = self._roteiros.get(id_)
        conhecido = None if roteiro is None else proximo == _CONTAINER_INVALIDO or proximo in roteiro.containers
        self._ultimos_passos[id_] = {"container_id": atual, "proximo_container": proximo,
                                     "resultado": resultado, "destino_conhecido": conhecido}
        registro = self._registros.get(id_)
        if resultado != _RESULT_SUCCESS or conhecido is False or (registro and registro.container not in (None, atual)):
            return
        origem = roteiro.containers.get(atual) if roteiro else None
        if origem is not None and origem.tipo == "CDboTSContEnd":
            if registro is not None and registro.container == atual and proximo == _CONTAINER_INVALIDO:
                aceita = self._aceita(registro, roteiro)
                if origem.props.get("type") == 1 and aceita is True:
                    self._encerrar(id_, "entregue")
                elif origem.props.get("type", 0) == 0:
                    self._encerrar(id_, "falhou" if aceita else "cancelada")
            return
        if origem is not None:
            destinos = {origem.props[chave] for chave in _LINKS_DE_PASSO if chave in origem.props}
            if destinos and proximo not in destinos:
                return
        if registro is None:
            if atual != 0 or origem is None or origem.tipo != "CDboTSContStart":
                return
            if id_ in self._entregues() and not roteiro.repetivel:
                return
            registro = self._registros[id_] = _Progresso(id_, aceita=False)
            self._encerradas.pop(id_, None)
        if origem is not None:
            if origem.tipo == "CDboTSContStart" and proximo == origem.props.get("yeslnk"):
                registro.aceita = not roteiro.antes_do_aceite
            elif origem.tipo == "CDboTSContProposal" and proximo == origem.props.get("oklnk"):
                registro.aceita = True
        registro.anterior, registro.container = atual, proximo

    def _tipo_no_roteiro(self, id_: int, evento: tuple[int, int] | None) -> int | None:
        roteiro = self._roteiros.get(id_)
        if roteiro is None or evento is None:
            return None
        container = roteiro.containers.get(evento[0])
        if container is None:
            return None
        acao = next((n for n in container.diretos("CDboTSActSToCEvt") if n.props.get("taid") == evento[1]), None)
        return acao.props.get("eitype") if acao else None

    def _atualizar_evento(self, id_: int, tc: int, ta: int, *, inicio: bool) -> None:
        registro = self._registros.get(id_)
        evento = _id_evento(tc, ta)
        if registro is None or evento is None:
            return
        if inicio:
            registro.tipo_evento = self._tipo_no_roteiro(id_, evento)
            registro.valores = [None] * _SLOTS_EVENTO
            if registro.tipo_evento in (0, 1):
                # O início chama sSToCEvtData.Init(); para abates o servidor conserva os zeros.
                registro.valores[:3] = [0, 0, 0]
            registro.evento, registro.evento_ativo = evento, True
        elif registro.evento == evento:
            registro.evento_ativo = False

    def _atualizar_contador(self, id_: int, tc: int, ta: int, tipo: int, slot: int, valor: int) -> None:
        registro = self._registros.get(id_)
        if not registro or not registro.evento_ativo or registro.evento != (tc, ta):
            return
        if not 0 <= tipo < len(_SLOTS_POR_TIPO) or not 0 <= slot < _SLOTS_POR_TIPO[tipo] or valor < 0:
            return
        if (registro.tipo_evento is not None and tipo != registro.tipo_evento) or (tipo == _TIPO_EVENTO_VISITA and valor > 1):
            return
        registro.tipo_evento = tipo
        registro.valores[slot] = valor

    def _encerrar(self, id_: int, motivo: str) -> None:
        self._encerradas[id_] = motivo
        self._registros.pop(id_, None)
        if motivo == "entregue":
            self._concluidas.add(id_)

    def _esquecer(self, ini: int, fim: int) -> None:
        for registros in (self._registros, self._encerradas, self._ultimos_passos):
            for id_ in list(registros):
                if ini <= id_ < fim:
                    del registros[id_]
        for ids in (self._persistidas, self._concluidas):
            if ids is not None:
                ids.difference_update(range(ini, min(fim, _LIMITE_MISSOES)))

    def _entregues(self) -> set[int]:
        return self._concluidas | (self._persistidas or set())

    @staticmethod
    def _aceita(registro: _Progresso, roteiro: _Roteiro | None) -> bool | None:
        if registro.aceita is not None:
            return registro.aceita
        if roteiro is not None and registro.container is not None:
            no = roteiro.containers.get(registro.container)
            if no is None:
                return None
            if no.tipo == "CDboTSContEnd" and no.props.get("type") != 1:
                return registro.anterior not in roteiro.antes_do_aceite
            return registro.container not in roteiro.antes_do_aceite
        return None

    def snapshot(self) -> dict:
        """Produz um dicionário compatível com estado['missoes'] do planejador."""
        ativas, provisorias = [], []
        for id_, registro in sorted(self._registros.items()):
            roteiro = self._roteiros.get(id_)
            no = roteiro.containers.get(registro.container) if roteiro else None
            aceita = self._aceita(registro, roteiro)
            estado = "em_andamento"
            if registro.flags != _ESTADO_INVALIDO and registro.flags & _ESTADO_ERRO_OU_FALHA:
                estado = "falhou"
            elif no and no.tipo == "CDboTSContReward" and aceita is not False:
                estado = "pronta"
            tc, ta = registro.evento or (None, None)
            dados = {"id": id_, "estado": estado, "aceita": aceita, "slot": registro.slot,
                     "flags": registro.flags, "container_id": registro.container,
                     "container_anterior": registro.anterior, "container_tipo": no.tipo if no else None,
                     "grupo": registro.grupo, "quest_info_container": registro.info_container,
                     "quest_info_action": registro.info_acao, "event_container": tc, "event_action": ta,
                     "event_type": registro.tipo_evento, "event_active": registro.evento_ativo,
                     "event_values": list(registro.valores)}
            (provisorias if aceita is False else ativas).append(dados)
        return {"conhecidas": self._persistidas is not None and self._recebeu_progresso,
                "entregues_conhecidas": self._persistidas is not None, "ativas_conhecidas": self._recebeu_progresso,
                "entregues": sorted(self._entregues()), "entregues_no_login": sorted(self._persistidas or ()),
                "ativas": ativas, "provisorias": provisorias, "encerradas": dict(self._encerradas),
                "ultimos_passos": {id_: dict(passo) for id_, passo in self._ultimos_passos.items()}}
