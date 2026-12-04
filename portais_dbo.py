"""Teletransportadores registrados no diário da própria ficha."""

from dataclasses import dataclass
from math import dist, isfinite
import struct

from acoes_dbo import GU_ZENI, ErroAcao, distancia_horizontal
from Missoes.dados import registros


UG_REGISTRAR_PORTAL, UG_USAR_PORTAL = 4120, 4121
GU_PORTAIS, GU_REGISTRAR_PORTAL, GU_USAR_PORTAL = 5500, 5501, 5502
TELEPORTE_POR_NPC = 5
NPC_TELETRANSPORTADOR = 33


class ViagemRecusada(ErroAcao):
    """O servidor recusou a viagem, ou o agente a descartou antes do envio."""


@dataclass(frozen=True)
class DestinoPortal:
    id: int
    mundo: int
    posicao: tuple[float, float, float]
    ligacoes: tuple[int, ...]
    tarifas: tuple[int, ...]


@dataclass(frozen=True)
class Teletransportador:
    npc: int
    ponto: int
    mundo: int
    posicao: tuple[float, float, float]
    area: int | None


def carregar_portais(tabelas, spawns):
    destinos = {}
    for linha in registros((tabelas / "Table_Portal_Data.rdf").read_bytes(), 452):
        ponto, mundo = struct.unpack_from("<I", linha)[0], struct.unpack_from("<I", linha, 56)[0]
        posicao = struct.unpack_from("<fff", linha, 64)
        if 1 <= ponto <= 70 and all(map(isfinite, posicao)):
            destinos[ponto] = DestinoPortal(ponto, mundo, posicao, tuple(linha[100:170]),
                                           struct.unpack_from("<70I", linha, 172))

    npcs = []
    for linha in registros((tabelas / "Table_NPC_Data.rdf").read_bytes(), 500):
        if linha[445] != NPC_TELETRANSPORTADOR:
            continue
        npc, = struct.unpack_from("<I", linha)
        ponto, = struct.unpack_from("<I", linha, 484)
        if ponto not in destinos:
            continue
        for spawn in spawns.get(npc, ()):
            npcs.append(Teletransportador(npc, ponto, spawn["world_id"], (spawn["x"], spawn["y"], spawn["z"]),
                                            spawn["map_id"]))
    return destinos, tuple(npcs)


class PortaisDBO:
    def __init__(self, acoes, destinos, npcs):
        self.acoes, self.destinos, self.npcs = acoes, destinos, npcs
        self.desbloqueados: set[int] | None = None
        self.zeni = acoes.sessao.zeni_inicial

    def observar(self, quadro):
        corpo = quadro.corpo
        if quadro.opcode == GU_PORTAIS and len(corpo) == 101 and corpo[0] <= 100:
            self.desbloqueados = set(corpo[1:1 + corpo[0]]) & self.destinos.keys()
        elif quadro.opcode == GU_ZENI and len(corpo) == 10:
            handle, saldo = struct.unpack_from("<II", corpo)
            if handle == self.acoes.handle:
                self.zeni = saldo

    def registrar(self, local, *, instancia, timeout=5):
        if self.desbloqueados is None:
            raise ErroAcao("O servidor ainda não enviou a lista de destinos liberados.")
        if local.ponto in self.desbloqueados:
            return False
        npc = self._npc_proximo(local, instancia)
        antes = self.acoes.sequencia
        self.acoes.sessao.enviar(UG_REGISTRAR_PORTAL, struct.pack("<I", npc.handle))
        quadro = self.acoes.resposta(GU_REGISTRAR_PORTAL, antes, lambda corpo: len(corpo) == 7 and
                                    struct.unpack_from("<I", corpo, 2)[0] == npc.handle, timeout=timeout)
        self.acoes._sucesso(quadro, "Registro de teletransportador")
        if quadro.corpo[6] != local.ponto:
            raise ErroAcao("O registro devolveu outro ponto de teletransporte.")
        self.desbloqueados.add(local.ponto)
        return True

    def tarifas(self, origem, destino):
        primeiro, segundo = self.destinos[origem.ponto], self.destinos[destino]
        if origem.ponto == destino or primeiro.ligacoes[destino - 1] != destino:
            return None
        nativa, exibida = segundo.tarifas[origem.ponto - 1], primeiro.tarifas[destino - 1]
        if nativa == 0xFFFFFFFF or exibida == 0xFFFFFFFF:
            return None
        return nativa, exibida

    def viajar(self, origem, destino, reserva, *, instancia):
        tarifas = self.tarifas(origem, destino)
        if tarifas is None or self.desbloqueados is None or destino not in self.desbloqueados:
            raise ViagemRecusada("O destino ainda não está liberado por este teletransportador.")
        saldo = self.zeni
        tarifa, exibida = tarifas
        if reserva < 0 or saldo is None or saldo < max(tarifa, exibida) + reserva:
            raise ViagemRecusada("A viagem excede o Zeni autorizado para o percurso.")
        npc = self._npc_proximo(origem, instancia)
        alvo = self.destinos[destino]
        antes = self.acoes.sequencia
        self.acoes.sessao.enviar(UG_USAR_PORTAL, struct.pack("<IB", npc.handle, destino - 1))
        quadro = self.acoes.resposta(GU_USAR_PORTAL, antes, lambda corpo: len(corpo) == 35 and
                                    struct.unpack_from("<I", corpo, 2)[0] == npc.handle)
        codigo, = struct.unpack_from("<H", quadro.corpo)
        if codigo != 500:
            raise ViagemRecusada(f"O teletransportador recusou a viagem (código {codigo}).")
        posicao = struct.unpack_from("<fff", quadro.corpo, 7)
        mundo, = struct.unpack_from("<I", quadro.corpo, 31)
        if (quadro.corpo[6] != destino or mundo != alvo.mundo or not all(map(isfinite, posicao))
                or dist(posicao, alvo.posicao) > 1):
            raise ErroAcao("O destino devolvido pelo teletransportador diverge do itinerário.")
        chegada = self.acoes.confirmar_teleporte(antes, mundo, posicao, tipo=TELEPORTE_POR_NPC)
        if tarifa:
            self.acoes.resposta(GU_ZENI, antes, lambda corpo: self._debito(corpo, saldo - tarifa))
        if self.zeni != saldo - tarifa:
            raise ErroAcao("O saldo observado diverge do preço registrado da viagem.")
        return chegada, tarifa

    def _debito(self, corpo, esperado):
        return (len(corpo) == 10 and struct.unpack_from("<II", corpo) == (self.acoes.handle, esperado)
                and corpo[9] == 19)

    def _npc_proximo(self, local, instancia):
        npc = self.acoes.encontrar("npc", local.npc)
        if (local.mundo != self.acoes.mundo_tabela or instancia != self.acoes.mundo_id or npc is None
                or distancia_horizontal(self.acoes.posicao, npc.posicao) > 2.8):
            raise ViagemRecusada("O teletransportador ainda não está ao alcance.")
        return npc
