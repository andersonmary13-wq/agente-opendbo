"""Desvios opcionais sem perder o destino da missão."""

from math import dist
from contextlib import contextmanager
from time import monotonic

from acoes_dbo import ErroAcao, distancia_horizontal
from portais_dbo import ViagemRecusada
from rotas_nativas import ErroRota


RAIO_TELETRANSPORTADOR = 50
RAIO_MONUMENTO = 150
TEMPO_TELEPORTE = 8
GANHO_MINIMO_TELEPORTE = 12


class TrajetoMissao:
    def __init__(self, rota, portais, monumentos, localizar, registrar, *, permitir_viagem, reserva):
        self.rota, self.acoes = rota, rota.acoes
        self.portais, self.monumentos = portais, monumentos
        self.localizar, self.registrar = localizar, registrar
        self.permitir_viagem, self.reserva = permitir_viagem, reserva
        self.tentativas = set()

    def _distancia_por_malha(self, mundo, origem, destino, *, margem=2.5, area=None):
        try:
            trilha = self.rota.recursos.planejar(mundo, origem, destino)
        except ErroRota:
            return None
        if distancia_horizontal(trilha[-1], destino) > margem or (
            destino[1] is not None and abs(trilha[-1][1] - destino[1]) > margem
        ):
            return None
        if area is not None and any(self.localizar(mundo, p)[0] != area for p in trilha):
            return None
        return dist(origem, trilha[0]) + sum(dist(a, b) for a, b in zip(trilha, trilha[1:]))

    @contextmanager
    def _espaco_do_desvio(self, area):
        permitir = self.rota.permitir
        if area is not None:
            self.rota.permitir = lambda mundo, instancia, ponto: (
                permitir(mundo, instancia, ponto) and self.localizar(mundo, ponto)[0] == area
            )
        try:
            yield
        finally:
            self.rota.permitir = permitir

    def _npc_ao_alcance(self, local, restante):
        fim = monotonic() + restante
        npc = self.acoes.encontrar("npc", local.npc)
        posicao = npc.posicao if npc is not None else local.posicao
        self.rota.aproximar_npc(posicao, local.npc, timeout=restante)
        if not self.acoes.aguardar(lambda: self.acoes.encontrar("npc", local.npc) is not None,
                                   timeout=max(0, min(2, fim - monotonic()))):
            raise ErroAcao("O teletransportador não apareceu na área alcançada.")
        npc = self.acoes.encontrar("npc", local.npc)
        if npc is None or not self.rota.esta_ao_lado_do_npc(npc.posicao, npc.tblidx):
            raise ErroAcao("O teletransportador ficou fora do alcance de interação.")

    def aproximar_npc(self, posicao, id_npc):
        return self.rota.aproximar_npc(posicao, id_npc, movimentar=self.chegar)

    def esta_ao_lado_do_npc(self, posicao, id_npc):
        return self.rota.esta_ao_lado_do_npc(posicao, id_npc)

    def _paradas_proximas(self, mundo, atual):
        entradas = []
        if self.portais is not None and self.portais.desbloqueados is not None:
            entradas.extend((RAIO_TELETRANSPORTADOR, "teletransportador", p.ponto, p,
                             self.portais.registrar) for p in self.portais.npcs
                            if p.ponto not in self.portais.desbloqueados)
        if self.monumentos is not None and self.monumentos.reveladas is not None:
            entradas.extend((RAIO_MONUMENTO, "monumento", p.regiao, p, self.monumentos.revelar)
                            for p in self.monumentos.pontos if p.regiao not in self.monumentos.reveladas)
        area = self.localizar(mundo, atual)[0]
        candidatas = ((distancia_horizontal(atual, p.posicao), raio, tipo, id_, p, acao)
                      for raio, tipo, id_, p, acao in entradas
                      if p.mundo == mundo and (tipo, id_) not in self.tentativas
                      and (self.permitir_viagem or (area is not None and p.area == area))
                      and distancia_horizontal(atual, p.posicao) <= raio)
        return sorted(candidatas, key=lambda entrada: entrada[:4])

    def _descobrir_ponto(self, mundo, instancia, atual, destino, restante):
        inicio = monotonic()
        area = None if self.permitir_viagem else self.localizar(mundo, atual)[0]
        for _, raio, tipo, id_, ponto, acao in self._paradas_proximas(mundo, atual):
            ida = self._distancia_por_malha(mundo, atual, ponto.posicao, area=area)
            if ida is None or ida > raio:
                continue
            remanescente = self._distancia_por_malha(mundo, ponto.posicao, destino, area=area)
            if remanescente is None:
                continue
            reserva_retorno = remanescente / 4 + 5
            if ida / 3 + 7 + reserva_retorno >= restante - (monotonic() - inicio):
                continue
            self.tentativas.add((tipo, id_))
            self.registrar("desvio perto da rota da missão", tipo=tipo, ponto=id_, distancia=round(ida, 1))
            fim_parada = inicio + restante - reserva_retorno
            limite_desvio = min(ida / 3 + 5, fim_parada - monotonic())
            try:
                with self._espaco_do_desvio(area):
                    if tipo == "teletransportador":
                        self._npc_ao_alcance(ponto, limite_desvio)
                    else:
                        self.rota.chegar(ponto.posicao, tolerancia=2.2, timeout=limite_desvio)
                if (self.acoes.mundo_tabela, self.acoes.mundo_id) != (mundo, instancia):
                    raise ErroRota("A instância mudou durante o desvio.")
                confirma_ate = min(4, fim_parada - monotonic())
                if confirma_ate <= 0:
                    raise ErroRota("O prazo do desvio terminou antes de interagir.")
                if acao(ponto, instancia=instancia, timeout=confirma_ate):
                    self.registrar("desbloqueio confirmado no jogo", tipo=tipo, ponto=id_, instancia=instancia)
            except ErroAcao as exc:
                self.registrar("desvio interrompido, retomando objetivo", tipo=tipo, ponto=id_, motivo=str(exc))
            return True
        return False

    def perseguir(self, destino, *, tolerancia):
        return self.rota.chegar(destino, tolerancia=tolerancia)

    def permite_posicao(self, ponto):
        return self.rota.permitir(self.acoes.mundo_tabela, self.acoes.mundo_id, ponto)

    def _atalho(self, destino):
        p = self.portais
        if not self.permitir_viagem or p is None or not p.desbloqueados or p.zeni is None:
            return None
        acoes = self.acoes
        mundo, atual = acoes.mundo_tabela, acoes.posicao
        if distancia_horizontal(atual, destino) <= 100:
            return None
        opcoes = []
        for origem in p.npcs:
            if origem.mundo != mundo or distancia_horizontal(atual, origem.posicao) > 150:
                continue
            for id_ in p.desbloqueados:
                fim = p.destinos[id_]
                tarifas = p.tarifas(origem, id_)
                if fim.mundo == mundo and tarifas is not None and p.zeni >= max(tarifas) + self.reserva:
                    estimativa = distancia_horizontal(atual, origem.posicao) + distancia_horizontal(fim.posicao, destino)
                    opcoes.append((estimativa, max(tarifas), origem.npc, id_, origem))
        if not opcoes:
            return None
        direto = self._distancia_por_malha(mundo, atual, destino)
        corrida = self.acoes.velocidade_corrida or 4
        # Se o corredor entre grupos estiver indisponível, a reta dá apenas um
        # limite inferior do tempo a pé. As duas pontas do portal ainda exigem malha.
        tempo_a_pe = (direto if direto is not None else distancia_horizontal(atual, destino)) / corrida
        alternativas = []
        for _, custo, _, id_, origem in sorted(opcoes, key=lambda o: o[:4])[:4]:
            ida = self._distancia_por_malha(mundo, atual, origem.posicao)
            fim = self._distancia_por_malha(mundo, p.destinos[id_].posicao, destino)
            if ida is not None and fim is not None:
                segundos = (ida + fim) / corrida + TEMPO_TELEPORTE
                if tempo_a_pe - segundos >= GANHO_MINIMO_TELEPORTE:
                    alternativas.append((segundos, custo, id_, origem))
        return min(alternativas, key=lambda o: o[:3], default=None)

    def exercitar_teletransporte(self, npcs_inicio):
        """Viaja por um teletransportador com tarifa de retorno já coberta."""
        p = self.portais
        if not self.permitir_viagem or p is None or not p.desbloqueados or p.zeni is None:
            raise ViagemRecusada("A missão exige teletransporte autorizado e destinos liberados.")
        inicio, mundo, instancia = self.acoes.posicao, self.acoes.mundo_tabela, self.acoes.mundo_id
        opcoes = []
        for origem in p.npcs:
            if origem.npc not in npcs_inicio or origem.mundo != mundo or origem.ponto not in p.desbloqueados:
                continue
            for retorno in p.npcs:
                if retorno.mundo != mundo or retorno.ponto not in p.desbloqueados or retorno.ponto == origem.ponto:
                    continue
                ida, volta = p.tarifas(origem, retorno.ponto), p.tarifas(retorno, origem.ponto)
                if ida is None or volta is None or p.zeni < max(ida) + max(volta) + self.reserva:
                    continue
                desembarque = p.destinos[retorno.ponto].posicao
                if distancia_horizontal(desembarque, retorno.posicao) <= 35:
                    opcoes.append((max(ida) + max(volta), distancia_horizontal(inicio, origem.posicao),
                                   retorno.ponto, origem, retorno))
        for custo_total, _, ponto, origem, retorno in sorted(opcoes, key=lambda item: item[:3]):
            if self._distancia_por_malha(mundo, p.destinos[ponto].posicao, retorno.posicao) is None:
                continue
            self._npc_ao_alcance(origem, 35)
            chegada, zeni = p.viajar(origem, ponto, self.reserva, instancia=instancia)
            self.registrar("teletransporte de NPC confirmado para a missão", origem=origem.ponto,
                           destino=ponto, posicao=chegada, custo=zeni, ida_e_volta_prevista=custo_total)
            return
        raise ViagemRecusada("Nenhum destino liberado com retorno alcançável cabe na reserva de Zeni.")

    def chegar(self, destino, *, tolerancia=1.5, timeout=180, evitar_npc=None):
        fim = monotonic() + timeout
        instancia = self.acoes.mundo_id
        atalho = self._atalho(destino)
        if atalho:
            segundos, custo, ponto, origem = atalho
            self.registrar("teletransporte liberado encurta o trajeto", origem=origem.ponto, destino=ponto,
                           zeni_maximo=custo, segundos_estimados=round(segundos, 1))
            try:
                self._npc_ao_alcance(origem, fim - monotonic())
            except ErroAcao as exc:
                self.registrar("teletransportador inacessível, seguindo a pé", motivo=str(exc))
            else:
                try:
                    chegada, zeni = self.portais.viajar(origem, ponto, self.reserva, instancia=instancia)
                except ViagemRecusada as exc:
                    self.registrar("viagem recusada, seguindo a pé", motivo=str(exc))
                else:
                    self.registrar("viagem confirmada pelo servidor", ponto=ponto, posicao=chegada, custo=zeni)

        fez_desvio = False

        def ao_avancar(*contexto):
            nonlocal fez_desvio
            if not fez_desvio:
                fez_desvio = self._descobrir_ponto(*contexto)
                return fez_desvio
            return False

        restante = fim - monotonic()
        if restante <= 0:
            raise ErroRota("Prazo de navegação esgotado antes de retomar o objetivo.")
        return self.rota.chegar(destino, tolerancia=tolerancia, timeout=restante, ao_avancar=ao_avancar,
                               evitar_npc=evitar_npc)
