"""Ações ordinárias do avatar e leitura de eventos da sessão de teste OpenDBO.

Os opcodes e offsets foram extraídos de NtlPacketUG.h e NtlPacketGU.h
por um probe MSVC x64. Os offsets abaixo excluem os dois bytes de opcode.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import dist, floor, isfinite
from struct import Struct, pack, unpack_from
from time import monotonic
from typing import Callable

from consumiveis_dbo import BolsaDBO, vital_do_quadro
from sessao_dbo import (ErroSessao, GAME_SUCCESS, GU_ENTER_WORLD_COMPLETE, Quadro, SessaoDBO,
                       UG_CHAR_READY, UG_CHAR_READY_TO_SPAWN, UG_ENTER_WORLD, UG_LOADING_COMPLETE_NFY)

UG_SIT_DOWN, UG_FIGHT_MODE = 4009, 4010
UG_ATTACK_BEGIN, UG_ATTACK_END = 4011, 4012
UG_TELEPORT, UG_BIND = 4015, 4016
UG_TARGET_SELECT, UG_DEST_MOVE = 4020, 4027
UG_ITEM_MOVE, UG_ITEM_PICK, UG_SCOUTER = 4054, 4058, 4086
UG_ITEM_USE = 4060
UG_QUICK_SLOT_UPDATE, UG_QUICK_SLOT_DEL, UG_SKILL = 4100, 4101, 4247

GU_ATRIBUTOS_AVATAR, GU_WORLD, GU_ITEM_INFO, GU_SKILL_INFO = 5002, 5005, 5008, 5009
GU_CREATE, GU_DESTROY = 5016, 5017
GU_MOVE_SYNC, GU_MOVE, GU_DEST_MOVE, GU_COLLISION = 5024, 5033, 5034, 5036
TAMANHO_GU_COLLISION = 32
GU_SKILL_RES, GU_ATTACK, GU_SKILL_ACTION = 5049, 5060, 5061
GU_TELEPORT, GU_BIND = 5054, 5058
GU_ITEM_MOVE, GU_ITEM_PICK, GU_LP_EP, GU_LP, GU_EP, GU_STATE = 5102, 5111, 5124, 5126, 5127, 5134
GU_ZENI, GU_EXP, GU_NIVEL, GU_VELOCIDADE = 5125, 5129, 5132, 5133
GU_SCOUTER, GU_QUICK_SLOT_UPDATE, GU_QUICK_SLOT_DEL = 5176, 5216, 5217
GU_TARGET_LOST, GU_TARGET = 5380, 5569

DESPAWNING, STANDING, SITTING, FAINTING, DEST_MOVE = 1, 2, 3, 4, 8
BOLSA, EQUIPAMENTO, SLOT_SCOUTER = 1, 6, 5
TIPOS = {1: "npc", 2: "mob", 6: "item"}
_COORDENADA = Struct("<BxH")
_CONTAGEM_ATRIBUTOS = 104
_MAPA_ATRIBUTOS_COMPLETO = b"\xff" * 13
_OFFSET_CORRIDA_ATRIBUTOS = 96
_OFFSET_ATAQUE_ATRIBUTOS = 64
_OFFSET_ALCANCE_ATRIBUTOS = 114

Posicao = tuple[float, float, float]


def distancia_horizontal(origem: Posicao, destino: Posicao) -> float:
    return dist((origem[0], origem[2]), (destino[0], destino[2]))


class ErroAcao(ErroSessao):
    """Uma ação legítima foi recusada ou não recebeu confirmação."""


class AlvoForaDoAlcance(ErroAcao):
    """O alvo observado saiu do alcance antes do envio do comando."""


class AcaoSemConfirmacao(ErroAcao):
    def __init__(self, opcode):
        self.opcode = opcode
        super().__init__(f"O servidor não confirmou a ação ({opcode}).")


class DeslocamentoInterrompido(ErroAcao):
    """A posição confirmada ao parar ficou aquém do destino planejado."""


class DerrotaSemConfirmacao(ErroAcao):
    """O primeiro golpe foi confirmado, mas o alvo não caiu dentro do prazo."""


@dataclass
class ObjetoDBO:
    handle: int
    tipo: str
    tblidx: int
    posicao: Posicao
    lp: int | None = None
    estado: int | None = None
    condicoes: int = 0

    @property
    def vivo(self) -> bool:
        return self.estado != FAINTING and (self.lp is None or self.lp > 0)


def _ponto(posicao: Posicao) -> Posicao:
    if len(posicao) != 3 or not all(isfinite(c) and abs(c) <= 80_000 for c in posicao):
        raise ValueError("Posição inválida no mapa.")
    return posicao


def compactar_posicao(posicao: Posicao) -> bytes:
    campos = []
    for coordenada in _ponto(posicao):
        unidades = int(coordenada * 100)
        magnitude = abs(unidades)
        superior = (magnitude >> 16) | (0x80 if unidades < 0 else 0)
        campos.append(_COORDENADA.pack(superior, magnitude & 0xFFFF))
    return b"".join(campos)


def _descompactar_posicao(corpo: bytes, offset: int) -> Posicao:
    coordenadas = []
    for indice in range(3):
        superior, inferior = _COORDENADA.unpack_from(corpo, offset + indice * _COORDENADA.size)
        magnitude = ((superior & 0x7F) << 16) | inferior
        coordenadas.append(magnitude / (-100 if superior & 0x80 else 100))
    return coordenadas[0], coordenadas[1], coordenadas[2]


def _u32(corpo: bytes, offset: int = 0) -> int:
    return unpack_from("<I", corpo, offset)[0]


def _u16(corpo: bytes, offset: int = 0) -> int:
    return unpack_from("<H", corpo, offset)[0]


def _espera_medicao(distancia: float, distancia_xz: float, velocidade: float | None) -> float:
    if velocidade is None:
        return max(0.5, distancia / 4.0 + 0.25)
    if velocidade == 0:
        return 0
    return max(0.5, distancia_xz / velocidade + 0.50)


class AcoesDBO:
    def __init__(self, sessao: SessaoDBO, *, observador: Callable[[Quadro], None] | None = None):
        self.sessao = sessao
        self.handle = sessao.handle
        self.posicao = sessao.posicao
        self.direcao: Posicao = (0.0, 0.0, 1.0)
        self.mundo_tabela = sessao.mundo_tabela
        self.mundo_id = sessao.mundo_id
        self.estado = None
        self.lp = getattr(sessao, "lp_inicial", None)
        self.lp_max = getattr(sessao, "lp_max_inicial", None)
        self.ep = getattr(sessao, "ep_inicial", None)
        self.ep_max = getattr(sessao, "ep_max_inicial", None)
        self.zeni = getattr(sessao, "zeni_inicial", None)
        self.nivel = getattr(getattr(sessao, "personagem", None), "nivel", None)
        self.velocidade_corrida: float | None = None
        ataque_inicial = getattr(sessao, "ataque_inicial", None)
        self.ataque: tuple[int, int] | None = ataque_inicial if ataque_inicial != (0, 0) else None
        self.alcance_ataque: float | None = None
        self.exp_atual = getattr(sessao, "exp_inicial", None)
        self.modificacao_recarga: float | None = None
        self.modificacao_ep: float | None = None
        self.observador = observador
        self._alvo_confirmado = None
        self.objetos: dict[int, ObjetoDBO] = {}
        self._derrotados: set[int] = set()
        self.itens: dict[tuple[int, int], int] = {}
        self.bolsa = BolsaDBO()
        self.movimento_observado = None
        self.habilidades: dict[int, int] = {}
        self.recarga_ate: dict[int, float] = {}
        self.eventos: deque[tuple[int, Quadro]] = deque(maxlen=2048)
        self.sequencia = 0

    def observar(self, quadro: Quadro) -> None:
        """Mantém dados do servidor. Atualizar não inventa resultados por tempo."""
        self.sequencia += 1
        self.eventos.append((self.sequencia, quadro))
        op, corpo = quadro.opcode, quadro.corpo
        if self.movimento_observado is not None:
            self.movimento_observado.observar(quadro)
        self.bolsa.observar(quadro)
        if op == GU_WORLD and len(corpo) >= 32:
            self._atualizar_mundo(corpo)
        elif op == GU_CREATE and len(corpo) >= 97:
            self._criar_objeto(corpo)
        elif op == GU_DESTROY and len(corpo) >= 4:
            handle = _u32(corpo)
            self.objetos.pop(handle, None)
            if handle == self._alvo_confirmado:
                self._alvo_confirmado = None
        elif op == GU_TARGET_LOST:
            self._alvo_confirmado = None
        elif op == GU_STATE and len(corpo) >= 55:
            self._atualizar_estado(corpo)
        elif op in (GU_ATRIBUTOS_AVATAR, GU_VELOCIDADE):
            self._ler_atributos_de_combate(op, corpo)
        elif op == GU_NIVEL and len(corpo) == 10 and _u32(corpo) == self.handle and corpo[5] > 0:
            self.nivel = corpo[5]
        elif op == GU_EXP and len(corpo) == 20 and _u32(corpo) == self.handle:
            atual, ganho, base, bonus = unpack_from("<4I", corpo, 4)
            if ganho == base + bonus:
                self.exp_atual = atual
        elif op == GU_ZENI and len(corpo) == 10 and _u32(corpo) == self.handle:
            self.zeni = _u32(corpo, 4)
        elif ((op in (GU_MOVE_SYNC, GU_MOVE, GU_DEST_MOVE) and len(corpo) >= 16)
              or (op == GU_COLLISION and len(corpo) == TAMANHO_GU_COLLISION)):
            self._mudar_posicao(_u32(corpo), _descompactar_posicao(corpo, 4))
        elif op in (GU_LP_EP, GU_LP, GU_EP):
            self._ler_lp_ep(quadro)
        elif op == GU_ITEM_INFO and len(corpo) >= 2 and len(corpo) >= 2 + corpo[1] * 124:
            for offset in range(2, 2 + corpo[1] * 124, 124):
                self.itens[corpo[offset + 8], corpo[offset + 9]] = _u32(corpo, offset + 4)
        elif op == GU_SKILL_INFO and corpo and len(corpo) >= 1 + corpo[0] * 15:
            for offset in range(1, 1 + corpo[0] * 15, 15):
                habilidade = _u32(corpo, offset)
                self.habilidades[habilidade] = corpo[offset + 12]
                self.recarga_ate[habilidade] = monotonic() + _u32(corpo, offset + 4) / 1000
        if self.observador is not None:
            self.observador(quadro)

    def _ler_atributos_de_combate(self, opcode: int, corpo: bytes) -> None:
        if opcode == GU_VELOCIDADE and len(corpo) >= 24:
            offset = 8
        elif (opcode == GU_ATRIBUTOS_AVATAR and len(corpo) >= 365 and corpo[4] == _CONTAGEM_ATRIBUTOS
              and corpo[5:18] == _MAPA_ATRIBUTOS_COMPLETO):
            # O bitmap precede os valores. O offset fixo exige todos os atributos.
            offset = _OFFSET_CORRIDA_ATRIBUTOS
            if _u32(corpo) == self.handle:
                self.lp_max, self.ep_max = unpack_from("<iH", corpo, 30)
                self.ataque = unpack_from("<H2xH", corpo, _OFFSET_ATAQUE_ATRIBUTOS)
                alcance, = unpack_from("<f", corpo, _OFFSET_ALCANCE_ATRIBUTOS)
                if isfinite(alcance) and alcance > 0:
                    self.alcance_ataque = alcance
                recarga, ep = unpack_from("<f8xf", corpo, 122)
                if isfinite(recarga) and recarga >= -100:
                    self.modificacao_recarga = recarga
                if isfinite(ep) and ep >= -100:
                    self.modificacao_ep = ep
        else:
            return
        if _u32(corpo) == self.handle:
            velocidade, = unpack_from("<f", corpo, offset)
            if isfinite(velocidade) and velocidade >= 0:
                self.velocidade_corrida = velocidade

    def _ler_lp_ep(self, quadro: Quadro) -> None:
        corpo = quadro.corpo
        if len(corpo) < 4:
            return
        handle = _u32(corpo)
        if handle == self.handle:
            lp = vital_do_quadro(quadro, handle, "lp")
            ep = vital_do_quadro(quadro, handle, "ep")
            if lp is not None:
                self.lp, self.lp_max, _ = lp
            if ep is not None:
                self.ep, self.ep_max, _ = ep
        elif handle in self.objetos and (lp := vital_do_quadro(quadro, handle, "lp")) is not None:
            vida = lp[0]
            self.objetos[handle].lp = vida
            if vida == 0 and self.objetos[handle].tipo == "mob":
                self._derrotados.add(handle)

    def _atualizar_mundo(self, corpo: bytes) -> None:
        instancia, tabela = unpack_from("<II", corpo, 24)
        if (instancia, tabela) != (self.mundo_id, self.mundo_tabela):
            self.objetos.clear()
            self._derrotados.clear()
            self._alvo_confirmado = None
        self.mundo_id, self.mundo_tabela = instancia, tabela
        self.posicao = unpack_from("<fff", corpo)
        self.direcao = unpack_from("<fff", corpo, 12)

    def _criar_objeto(self, corpo: bytes) -> None:
        tipo = TIPOS.get(corpo[4])
        if tipo is None:
            return
        handle, tabela = _u32(corpo), _u32(corpo, 5)
        self._derrotados.discard(handle)
        offset = {"npc": 84, "mob": 85, "item": 12}[tipo]
        posicao = unpack_from("<fff", corpo, offset)
        if tipo == "item":
            self.objetos[handle] = ObjetoDBO(handle, tipo, tabela, posicao)
        else:
            estado = offset - 27
            condicoes = unpack_from("<Q", corpo, estado + 5)[0]
            self.objetos[handle] = ObjetoDBO(handle, tipo, tabela, posicao, _u32(corpo, 9), corpo[estado], condicoes)

    def _atualizar_estado(self, corpo: bytes) -> None:
        handle, estado = _u32(corpo), corpo[4]
        self._mudar_posicao(handle, unpack_from("<fff", corpo, 31))
        if handle == self.handle:
            self.estado = estado
            self.direcao = unpack_from("<fff", corpo, 43)
        elif handle in self.objetos:
            self.objetos[handle].estado = estado
            self.objetos[handle].condicoes = unpack_from("<Q", corpo, 9)[0]
            if estado == FAINTING and self.objetos[handle].tipo == "mob":
                self._derrotados.add(handle)

    def _mudar_posicao(self, handle: int, ponto: Posicao) -> None:
        if handle == self.handle:
            self.posicao = ponto
        elif handle in self.objetos:
            self.objetos[handle].posicao = ponto

    def atualizar(self, timeout: float | None = None) -> Quadro:
        quadro = self.sessao.receber(timeout=timeout)
        self.observar(quadro)
        return quadro

    def aguardar(self, predicado: Callable[[], bool], *, timeout: float = 10,
                 verificar_risco: Callable[[], None] | None = None) -> bool:
        fim = monotonic() + timeout
        while True:
            if verificar_risco is not None:
                verificar_risco()
            if predicado():
                return True
            restante = fim - monotonic()
            if restante <= 0:
                return False
            try:
                self.atualizar(restante)
            except TimeoutError:
                return predicado()

    def resposta(self, op: int, desde: int, filtro=None, *, timeout: float = 10,
                 verificar_risco: Callable[[], None] | None = None) -> Quadro:
        def localizar():
            return next((q for numero, q in self.eventos if numero > desde and q.opcode == op
                         and (filtro is None or filtro(q.corpo))), None)

        if not self.aguardar(lambda: localizar() is not None, timeout=timeout, verificar_risco=verificar_risco):
            raise AcaoSemConfirmacao(op)
        return localizar()

    def encontrar(self, tipo: str, tblidx: int | None = None) -> ObjetoDBO | None:
        candidatos = (obj for obj in self.objetos.values() if obj.tipo == tipo
                      and (tblidx is None or obj.tblidx == tblidx) and obj.vivo)
        origem = self._origem()
        return min(candidatos, key=lambda obj: dist(origem, obj.posicao), default=None)

    def _origem(self) -> Posicao:
        if self.posicao is None:
            raise ErroAcao("A posição do avatar ainda não foi recebida.")
        return _ponto(self.posicao)

    def _objeto(self, alvo: ObjetoDBO | int, tipo: str | None = None, *, raio: float = 25) -> ObjetoDBO:
        handle = alvo.handle if isinstance(alvo, ObjetoDBO) else alvo
        atual = self.objetos.get(handle)
        if atual is None or not atual.vivo or (tipo is not None and atual.tipo != tipo):
            raise ErroAcao("O alvo não está visível, vivo ou no tipo esperado.")
        distancia = distancia_horizontal if atual.tipo == "npc" else dist
        if distancia(self._origem(), atual.posicao) > raio:
            raise AlvoForaDoAlcance("O alvo está fora do alcance desta ação.")
        return atual

    def _parar_e_medir(self, timeout: float = 5) -> Posicao:
        # O servidor transmite sua posição atual ao mudar a postura. Assim o
        # ensaio nunca declara a chegada pelo tempo ou envia posição simulada.
        for sentar, estado in ((True, SITTING), (False, STANDING)):
            inicio = self.sequencia
            self.sessao.enviar(UG_SIT_DOWN, pack("<?", sentar))
            self.resposta(GU_STATE, inicio, lambda c: len(c) >= 55 and _u32(c) == self.handle
                          and c[4] == estado, timeout=timeout)
        return self._origem()

    def mover(self, destino: Posicao, *, tolerancia: float = 1.5, timeout: float = 25,
              origem_validada: Posicao | None = None) -> Posicao:
        agora = monotonic()
        if not isfinite(timeout) or timeout <= 0:
            raise ErroAcao("O tempo do deslocamento precisa ser positivo.")
        limite = agora + timeout
        observador = self.movimento_observado
        if observador is not None and origem_validada is None:
            observador.amostrar(limite)
        origem, destino = self._origem(), _ponto(destino)
        if observador is not None:
            if self.estado not in (STANDING, DEST_MOVE):
                raise ErroAcao(f"O estado {self.estado} não permite iniciar a marcha a pé.")
            if origem_validada is not None and origem != origem_validada:
                raise DeslocamentoInterrompido("A posição mudou depois da validação do trecho.")
        distancia = dist(origem, destino)
        # Um comando de destino ordinário por trecho curto. O estado nativo
        # DESTMOVE faz o GameServer caminhar com a velocidade do personagem.
        if not 0 < tolerancia <= 3 or distancia > 45:
            raise ErroAcao("O trecho a pé excede a área segura da prova.")
        if distancia <= (tolerancia if observador is None else 0.1):
            return origem
        inicio = self.sequencia
        tempo_ms = int(monotonic() * 1000) & 0xFFFFFFFF
        destino_wire = compactar_posicao(destino)
        destino_quantizado = _descompactar_posicao(destino_wire, 0)

        def confirmou_destino(corpo):
            if len(corpo) < 55 or _u32(corpo) != self.handle or corpo[4] != DEST_MOVE:
                return False
            if observador is None:
                return True
            # sCHARSTATE_BASE tem 52 bytes após o handle. DESTMOVE acrescenta
            # índice, flag e segundo destino antes da contagem e do primeiro XYZ.
            return len(corpo) >= 84 and corpo[71] == 1 and dist(unpack_from("<fff", corpo, 72), destino_quantizado) <= 0.01

        if observador is not None:
            observador.destinos_tentados += 1
        self.sessao.enviar(UG_DEST_MOVE, b"\0" + compactar_posicao(origem)
                          + destino_wire + pack("<I", tempo_ms))
        self.resposta(GU_STATE, inicio, confirmou_destino, timeout=max(0.01, min(limite - monotonic(), 5)))
        if observador is not None:
            return observador.esperar_destino(destino, tolerancia, limite)
        origem_confirmada = self._origem()
        distancia = dist(origem_confirmada, destino)
        distancia_xz = distancia_horizontal(origem_confirmada, destino)
        começou = monotonic()
        menor_velocidade = self.velocidade_corrida
        andar_ate = min(limite, começou + _espera_medicao(distancia, distancia_xz, menor_velocidade))
        while (restante := andar_ate - monotonic()) > 0:
            try:
                quadro = self.atualizar(restante)
            except TimeoutError:
                break
            if (quadro.opcode == GU_COLLISION and len(quadro.corpo) == TAMANHO_GU_COLLISION
                    and _u32(quadro.corpo) == self.handle):
                break
            if self.estado == FAINTING:
                raise ErroAcao("O avatar caiu durante o deslocamento.")
            if (quadro.opcode == GU_STATE and len(quadro.corpo) >= 55 and _u32(quadro.corpo) == self.handle
                    and dist(self._origem(), destino) <= tolerancia):
                break
            velocidade = self.velocidade_corrida
            if velocidade == 0:
                break
            if velocidade is not None and (menor_velocidade is None or velocidade < menor_velocidade):
                menor_velocidade = velocidade
                estimado = começou + _espera_medicao(distancia, distancia_xz, velocidade)
                andar_ate = min(limite, max(andar_ate, estimado))
        chegada = self._parar_e_medir()
        if dist(chegada, destino) > tolerancia:
            raise DeslocamentoInterrompido(f"O servidor parou a {dist(chegada, destino):.1f} m do destino.")
        return chegada

    def finalizar_movimento(self, fim):
        if self.movimento_observado is not None:
            return self.movimento_observado.parar(fim)
        return self._origem()

    def selecionar(self, alvo: ObjetoDBO | int) -> ObjetoDBO:
        atual = self._objeto(alvo)
        if self._alvo_confirmado != atual.handle:
            inicio = self.sequencia
            self.sessao.enviar(UG_TARGET_SELECT, pack("<BI", 0, atual.handle))
            self.resposta(GU_TARGET, inicio, lambda c: len(c) >= 8 and _u32(c) == atual.handle)
            self._alvo_confirmado = atual.handle
        return atual

    def confirmar_teleporte(self, desde: int, mundo: int, destino: Posicao,
                           *, tipo: int = 0, timeout: float = 35) -> Posicao:
        """Completa o teleporte que o servidor já iniciou para este avatar."""
        esperado = _ponto(destino)
        self.resposta(GU_STATE, desde, lambda c: len(c) >= 57 and _u32(c) == self.handle
                      and c[4] == DESPAWNING and c[56] == tipo, timeout=timeout)
        antes = self.sequencia
        self.sessao.enviar(UG_TELEPORT)
        quadro = self.resposta(GU_TELEPORT, antes)
        self._sucesso(quadro, "Teleporte")
        corpo = quadro.corpo
        if len(corpo) < 40 or corpo[31]:
            raise ErroAcao("O teleporte não pertence ao servidor da sessão.")
        chegada = _ponto(unpack_from("<fff", corpo, 2))
        if dist(chegada, esperado) > 2:
            raise ErroAcao("O destino confirmado diverge do objetivo autorizado.")
        # Um teleporte distante no mesmo mundo pode omitir sWorldInfo.
        # A entrada subsequente é a fonte da tabela e da posição definitivas.
        self.objetos.clear()
        self._alvo_confirmado = None
        self._derrotados.clear()
        antes = self.sequencia
        self.sessao.enviar(UG_ENTER_WORLD)
        self.resposta(GU_WORLD, antes, lambda c: len(c) >= 32 and _u32(c, 28) == mundo)
        self.resposta(GU_ENTER_WORLD_COMPLETE, antes)
        self.sessao.enviar(UG_LOADING_COMPLETE_NFY)
        self.sessao.enviar(UG_CHAR_READY_TO_SPAWN)
        self.sessao.enviar(UG_CHAR_READY, b"\0")
        if self.mundo_tabela != mundo or dist(_ponto(self.posicao), chegada) > 2:
            raise ErroAcao("A entrada no mundo não confirmou a posição do teleporte.")
        return self.posicao

    def registrar_pedra(self, id_pedra: int, posicao: Posicao) -> str:
        if dist(self._origem(), _ponto(posicao)) > 3:
            raise ErroAcao("A Pedra de Popo ainda está fora do alcance.")
        vinculo = (1, self.mundo_id, id_pedra)
        if self.sessao.ponto_retorno == vinculo:
            return "vínculo confirmado na ficha"
        antes = self.sequencia
        self.sessao.enviar(UG_BIND, pack("<I", id_pedra))
        quadro = self.resposta(GU_BIND, antes, lambda c: len(c) == 11 and _u32(c, 7) == id_pedra)
        self._sucesso(quadro, "Registro na Pedra de Popo")
        if quadro.corpo[2] != 1 or _u32(quadro.corpo, 3) != self.mundo_id:
            raise ErroAcao("O registro retornou outro mundo ou tipo de ponto de retorno.")
        self.sessao.ponto_retorno = vinculo
        return "registro confirmado pelo servidor"

    def _monstro_atacavel(self, alvo: ObjetoDBO | int) -> ObjetoDBO:
        atual = self._objeto(alvo, "mob", raio=4)
        # Visibilidade da entidade não torna um alvo em aparição atacável.
        if not self.aguardar(
            lambda: (atual.handle in self.objetos and self.objetos[atual.handle].vivo
                     and self.objetos[atual.handle].estado not in (0, 1, FAINTING)
                     and not self.objetos[atual.handle].condicoes & (1 | 32 | 64)),
            timeout=8,
        ):
            raise ErroAcao("O monstro ainda não está em um estado atacável.")
        return self._objeto(atual.handle, "mob", raio=4)

    def atacar(self, alvo: ObjetoDBO | int, *, ate_derrotar: bool = False, timeout: float = 28,
               timeout_inicio: float | None = None, verificar_risco: Callable[[], None] | None = None) -> Quadro:
        if verificar_risco is not None:
            verificar_risco()
        atual = self._monstro_atacavel(alvo)
        self.selecionar(atual)

        def conferir_antes_do_golpe():
            if verificar_risco is not None:
                verificar_risco()
            alvo_atual = self.objetos.get(atual.handle)
            if (verificar_risco is not None and alvo_atual is not None and alvo_atual.vivo
                    and self.alcance_ataque is not None
                    and dist(self._origem(), alvo_atual.posicao) > self.alcance_ataque + 0.5):
                raise AlvoForaDoAlcance("O monstro saiu do alcance estimado do ataque normal.")

        conferir_antes_do_golpe()
        inicio = self.sequencia
        try:
            self.sessao.enviar(UG_FIGHT_MODE, b"\0\1")
            self.sessao.enviar(UG_ATTACK_BEGIN, b"\0\0")
            quadro = self.resposta(GU_ATTACK, inicio, lambda c: len(c) >= 8 and _u32(c) == self.handle
                                  and _u32(c, 4) == atual.handle,
                                  timeout=timeout if timeout_inicio is None else timeout_inicio,
                                  verificar_risco=conferir_antes_do_golpe)
            if ate_derrotar and not self.aguardar(lambda: atual.handle in self._derrotados, timeout=timeout,
                                                  verificar_risco=verificar_risco):
                raise DerrotaSemConfirmacao("O servidor ainda não confirmou a derrota do monstro.")
            return quadro
        finally:
            try:
                self.sessao.enviar(UG_ATTACK_END, b"\0\0")
                self.sessao.enviar(UG_FIGHT_MODE, b"\0\0")
            except (OSError, ErroSessao):
                pass

    def solicitar_consumivel(self, posicao: tuple[int, int]) -> None:
        lugar, slot = posicao
        if not 1 <= lugar <= 5 or not 0 <= slot <= 0xFF or posicao not in self.bolsa.pilhas:
            raise ErroAcao("A poção precisa estar em um slot observado da bolsa.")
        direcao = pack("<hhh", *(floor(c * 10_000) for c in _ponto(self.direcao)))
        corpo = (pack("<IBBI", self.handle, lugar, slot, 0xFFFFFFFF) + compactar_posicao(self._origem())
                 + direcao + b"\xff\xff\x00")
        self.sessao.enviar(UG_ITEM_USE, corpo)

    def derrota_confirmada(self, handle: int) -> bool:
        return handle in self._derrotados

    def usar_habilidade(self, tblidx: int, alvo: ObjetoDBO | int, *, timeout: float = 10,
                        verificar_risco: Callable[[], None] | None = None) -> Quadro:
        slot = self.habilidades.get(tblidx)
        if slot is None:
            raise ErroAcao("A habilidade não consta entre as habilidades aprendidas.")
        prazo = self.recarga_ate.get(tblidx, 0)
        if prazo > monotonic():
            if not self.aguardar(lambda: monotonic() >= prazo, timeout=min(120, prazo - monotonic() + 0.4),
                                  verificar_risco=verificar_risco):
                raise ErroAcao("A habilidade ainda está em recarga na leitura do servidor.")
        atual = self._monstro_atacavel(alvo)
        origem = self._origem()
        direcao = pack("<hhh", *(floor(c * 10_000) for c in _ponto(self.direcao)))
        corpo = (pack("<BBBI", 0, slot, 0xFF, atual.handle) + compactar_posicao(origem) + direcao
                 + compactar_posicao(origem) + compactar_posicao(atual.posicao) + pack("<BI", 1, atual.handle))
        inicio = self.sequencia
        if verificar_risco is not None:
            verificar_risco()
        self.sessao.enviar(UG_SKILL, corpo)
        self._sucesso(self.resposta(GU_SKILL_RES, inicio, timeout=timeout, verificar_risco=verificar_risco),
                      "Habilidade")
        acao = self.resposta(GU_SKILL_ACTION, inicio, lambda c: len(c) >= 19 and _u32(c) == self.handle
                              and _u32(c, 10) == tblidx and _u32(c, 15) == atual.handle, timeout=timeout,
                              verificar_risco=verificar_risco)
        depois = next(n for n, quadro in self.eventos if quadro is acao)
        self.resposta(GU_STATE, depois, lambda c: len(c) >= 55 and _u32(c) == self.handle
                      and c[4] == STANDING, timeout=timeout, verificar_risco=verificar_risco)
        return acao

    def scouter(self, alvo: ObjetoDBO | int) -> int:
        atual = self._objeto(alvo)
        if (EQUIPAMENTO, SLOT_SCOUTER) not in self.itens:
            raise ErroAcao("O servidor não informou um Scouter equipado.")
        inicio = self.sequencia
        self.sessao.enviar(UG_SCOUTER, pack("<I", atual.handle))
        quadro = self.resposta(GU_SCOUTER, inicio, lambda c: len(c) >= 10 and _u32(c) == atual.handle)
        self._sucesso(quadro, "Leitura do Scouter", offset=4)
        return _u32(quadro.corpo, 6)

    def recolher(self, alvo: ObjetoDBO | int) -> Quadro:
        atual = self._objeto(alvo, "item", raio=4)
        inicio = self.sequencia
        self.sessao.enviar(UG_ITEM_PICK, pack("<BI", 0, atual.handle))
        quadro = self.resposta(GU_ITEM_PICK, inicio, lambda c: len(c) >= 6 and _u32(c) == atual.tblidx)
        self._sucesso(quadro, "Coleta", offset=4)
        return quadro

    def mover_item(self, origem: tuple[int, int], destino: tuple[int, int]) -> Quadro:
        locais = (*origem, *destino)
        if origem not in self.itens or destino in self.itens:
            raise ErroAcao("O movimento exige uma origem observada e um destino livre.")
        inicio = self.sequencia
        self.sessao.enviar(UG_ITEM_MOVE, pack("<4B", *locais))
        quadro = self.resposta(GU_ITEM_MOVE, inicio)
        self._sucesso(quadro, "Mover item")
        if tuple(quadro.corpo[10:14]) != locais:
            raise ErroAcao("O servidor confirmou um movimento de item diferente.")
        self.itens[destino] = self.itens.pop(origem)
        return quadro

    def registrar_atalho(self, habilidade: int, slot: int = 0) -> Quadro:
        if habilidade not in self.habilidades or not 0 <= slot <= 47:
            raise ErroAcao("Informe um atalho válido para uma habilidade aprendida.")
        inicio = self.sequencia
        self.sessao.enviar(UG_QUICK_SLOT_UPDATE, pack("<IBBBB", habilidade, slot, 1, 0xFF, 0xFF))
        quadro = self.resposta(GU_QUICK_SLOT_UPDATE, inicio)
        self._sucesso(quadro, "Registrar atalho")
        if len(quadro.corpo) < 8 or _u32(quadro.corpo, 2) != habilidade or quadro.corpo[6] != slot:
            raise ErroAcao("O servidor confirmou um atalho diferente.")
        return quadro

    def retirar_atalho(self, slot: int = 0) -> Quadro:
        inicio = self.sequencia
        self.sessao.enviar(UG_QUICK_SLOT_DEL, pack("<B", slot))
        return self.resposta(GU_QUICK_SLOT_DEL, inicio, lambda c: c == bytes((slot,)))

    @staticmethod
    def _sucesso(quadro: Quadro, etapa: str, offset: int = 0) -> None:
        if len(quadro.corpo) < offset + 2:
            raise ErroAcao(f"{etapa} recebeu uma resposta incompleta.")
        codigo = _u16(quadro.corpo, offset)
        if codigo != GAME_SUCCESS:
            raise ErroAcao(f"{etapa} recusado pelo servidor (código {codigo}).")
