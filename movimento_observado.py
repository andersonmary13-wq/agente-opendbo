"""Posição autoritativa do próprio avatar, obtida pelo GameServer de teste."""

from dataclasses import dataclass
from math import dist, floor, isfinite
from struct import Struct, pack, unpack_from
from time import monotonic

from acoes_dbo import (DEST_MOVE, FAINTING, GU_STATE, STANDING, DeslocamentoInterrompido, ErroAcao,
                       compactar_posicao)


UG_POSICAO_AGENTE, GU_POSICAO_AGENTE = 61240, 61241
UG_CHAR_MOVE = 4026
_RESPOSTA = Struct("<IIIIBBBffffff")
_INTERVALO = 0.28


@dataclass(frozen=True)
class PosicaoObservada:
    estado: int
    colidiu: bool
    concluiu: bool
    posicao: tuple[float, float, float]
    direcao: tuple[float, float, float]


class MovimentoObservado:
    def __init__(self, acoes):
        self.acoes = acoes
        self.proximo = 0.0
        self.pedido = 0
        self.aguardando = False
        self.ultima: PosicaoObservada | None = None
        self.amostras = 0
        self.destinos_tentados = 0
        self.paradas_confirmadas = 0

    def _decodificar(self, corpo):
        if len(corpo) != _RESPOSTA.size or not self.aguardando:
            return None
        nonce, handle, instancia, mundo, estado, colisao, concluido, x, y, z, dx, dy, dz = _RESPOSTA.unpack(corpo)
        acoes = self.acoes
        if (nonce, handle, instancia, mundo) != (self.pedido, acoes.handle, acoes.mundo_id, acoes.mundo_tabela):
            return None
        if colisao not in (0, 1) or concluido not in (0, 1):
            return None
        if not all(isfinite(v) and abs(v) <= 80_000 for v in (x, y, z)) or not all(
                isfinite(v) and abs(v) <= 1.01 for v in (dx, dy, dz)):
            return None
        return PosicaoObservada(estado, bool(colisao), bool(concluido), (x, y, z), (dx, dy, dz))

    def observar(self, quadro):
        if quadro.opcode == GU_POSICAO_AGENTE and (mostra := self._decodificar(quadro.corpo)) is not None:
            self.acoes.posicao, self.acoes.direcao, self.acoes.estado = mostra.posicao, mostra.direcao, mostra.estado
            self.ultima = mostra

    def amostrar(self, fim):
        espera = self.proximo - monotonic()
        if espera > 0 and not self.acoes.aguardar(lambda: monotonic() >= self.proximo,
                                                  timeout=min(espera + 0.01, max(0.0, fim - monotonic()))):
            raise ErroAcao("O prazo da leitura de posição acabou antes da próxima amostra.")
        restante = fim - monotonic()
        if restante <= 0:
            raise ErroAcao("O prazo da leitura de posição acabou.")
        inicio = self.acoes.sequencia
        self.pedido = (self.pedido + 1) & 0xFFFFFFFF
        self.aguardando = True
        self.proximo = monotonic() + _INTERVALO
        try:
            self.acoes.sessao.enviar(UG_POSICAO_AGENTE, pack("<I", self.pedido))
            quadro = self.acoes.resposta(GU_POSICAO_AGENTE, inicio, lambda c: self._decodificar(c) is not None,
                                         timeout=min(restante, 2))
            self.observar(quadro)
            self.amostras += 1
            return self.ultima
        finally:
            self.aguardando = False

    def esperar_destino(self, destino, tolerancia, fim):
        melhor = float("inf")
        ultima_melhora = monotonic()
        while monotonic() < fim:
            amostra = self.amostrar(fim)
            restante = dist(amostra.posicao, destino)
            if amostra.estado == FAINTING:
                raise ErroAcao("O avatar caiu durante o deslocamento.")
            if (amostra.estado == DEST_MOVE and amostra.concluiu and not amostra.colidiu
                    and restante <= tolerancia):
                return amostra.posicao
            if restante < melhor - 0.2:
                melhor, ultima_melhora = restante, monotonic()
            if amostra.colidiu or amostra.concluiu or amostra.estado != DEST_MOVE or monotonic() - ultima_melhora > 2:
                raise DeslocamentoInterrompido(f"A posição observada parou a {restante:.1f} m do destino.")
        raise DeslocamentoInterrompido("O prazo acabou antes de confirmar o destino da marcha.")

    def parar(self, fim):
        amostra = self.amostrar(fim)
        if amostra.estado == STANDING:
            return amostra.posicao
        if amostra.estado != DEST_MOVE:
            raise ErroAcao(f"O estado {amostra.estado} não permite confirmar uma parada a pé.")
        antes = self.acoes.sequencia
        direcao = pack("<hhh", *(floor(c * 10_000) for c in amostra.direcao))
        instante = int(monotonic() * 1000) & 0xFFFFFFFF
        corpo = b"\0" + compactar_posicao(amostra.posicao) + direcao + pack("<BI", 0, instante)
        self.acoes.sessao.enviar(UG_CHAR_MOVE, corpo)
        self.acoes.resposta(GU_STATE, antes, lambda c: len(c) >= 55 and unpack_from("<I", c)[0] == self.acoes.handle
                            and c[4] == STANDING, timeout=max(0.01, min(2, fim - monotonic())))
        self.paradas_confirmadas += 1
        return self.acoes.posicao
