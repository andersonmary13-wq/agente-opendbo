"""Estoque e prova de uso das pílulas de recuperação do servidor OpenDBO do PC."""

from dataclasses import dataclass, replace
from math import ceil
from struct import unpack_from
from time import monotonic

from sessao_dbo import ErroSessao, GAME_SUCCESS, Quadro


GU_ITEM_INFO = 5008
GU_ITEM_MOVE, GU_ITEM_UPDATE, GU_ITEM_CREATE, GU_ITEM_DELETE = 5102, 5097, 5103, 5104
GU_ITEM_STACK_UPDATE, GU_ITEM_COOL_TIME_INFO = 5107, 5565
GU_ITEM_USE_RES, GU_CHAR_ACTION_ITEM = 5108, 5062
GU_LP_EP, GU_LP, GU_EP = 5124, 5126, 5127
_SLOTS_BOLSA = range(1, 6)
_LP_PREPARACAO = 0.50
_LP_CRITICO = 0.25
_EP_PREPARACAO = 0.25
_POSTURAS_DESCANSO = (2, 3)  # CHARSTATE_STANDING e CHARSTATE_SITTING.
_DESMAIADO = 4


class ErroConsumivel(ErroSessao):
    """A recuperação ainda precisa ser confirmada ou a luta precisa parar."""


@dataclass(frozen=True)
class Pilha:
    handle: int
    item: int
    quantidade: int
    identificada: bool
    duracao: int = 0


@dataclass(frozen=True)
class Pocao:
    recurso: str
    restaura: int
    grupo: int  # Índice no GU_ITEM_COOL_TIME_INFO, não a máscara do RDF.
    recarga_ms: int = 120_000
    limite_pilha: int = 100


# Table_{Item,Use_Item}_Data.rdf da instalação do PC, efeitos diretos 300 e 301.
POCOES = {
    18011: Pocao("lp", 750, 0),
    18012: Pocao("lp", 1300, 0),
    18013: Pocao("lp", 1850, 0),
    18021: Pocao("ep", 530, 1),
    18022: Pocao("ep", 910, 1),
    18023: Pocao("ep", 1300, 1),
}


class BolsaDBO:
    def __init__(self):
        self.pilhas: dict[tuple[int, int], Pilha] = {}
        self.recargas: dict[int, float] | None = None
        self.carregada = False

    def observar(self, quadro: Quadro) -> None:
        op, corpo = quadro.opcode, quadro.corpo
        if op == GU_ITEM_INFO and len(corpo) == 3102:
            inicio, quantidade = corpo[:2]
            if quantidade <= 25:
                if not inicio:
                    self.pilhas.clear()
                for offset in range(2, 2 + quantidade * 124, 124):
                    handle, item, lugar, slot, qtd = unpack_from("<IIBBB", corpo, offset)
                    self._definir((lugar, slot), Pilha(handle, item, qtd, corpo[offset + 13] == 0, corpo[offset + 107]))
                self.carregada = True
        elif (op, len(corpo)) in ((GU_ITEM_CREATE, 137), (GU_ITEM_UPDATE, 136)):
            handle, item, lugar, slot, qtd, desconhecida = unpack_from("<I8xI4xBBB2x?", corpo)
            self._definir((lugar, slot), Pilha(handle, item, qtd, not desconhecida, corpo[119]))
        elif op == GU_ITEM_DELETE and len(corpo) == 6:
            handle, lugar, slot = unpack_from("<IBB", corpo)
            pilha = self.pilhas.get((lugar, slot))
            if pilha is not None and pilha.handle == handle:
                del self.pilhas[lugar, slot]
        elif op == GU_ITEM_STACK_UPDATE and len(corpo) == 6:
            handle, qtd = unpack_from("<IB", corpo)
            for posicao, pilha in self.pilhas.items():
                if pilha.handle == handle:
                    self._definir(posicao, replace(pilha, quantidade=qtd))
                    break
        elif op == GU_ITEM_MOVE and len(corpo) == 14 and unpack_from("<H", corpo)[0] == GAME_SUCCESS:
            origem, destino = tuple(corpo[10:12]), tuple(corpo[12:14])
            primeiro = self.pilhas.pop(origem, None)
            segundo = self.pilhas.pop(destino, None)
            if primeiro is not None:
                self._definir(destino, primeiro)
            if segundo is not None:
                self._definir(origem, segundo)
        elif op == GU_ITEM_COOL_TIME_INFO and len(corpo) == 199 and corpo[0] <= 22:
            agora = monotonic()
            recargas = {}
            for offset in range(1, 1 + corpo[0] * 9, 9):
                grupo, _, restante = unpack_from("<BII", corpo, offset)
                if grupo >= 22 or grupo in recargas:
                    return
                recargas[grupo] = agora + restante / 1000
            self.recargas = recargas

    def _definir(self, posicao: tuple[int, int], pilha: Pilha) -> None:
        if pilha.quantidade and pilha.item not in (0, 0xFFFFFFFF):
            self.pilhas[posicao] = pilha
        else:
            self.pilhas.pop(posicao, None)

    def recarga_restante(self, grupo: int) -> int | None:
        if self.recargas is None:
            return None
        return max(0, ceil((self.recargas.get(grupo, 0) - monotonic()) * 1000))

    def contar(self, item: int) -> int:
        return sum(pilha.quantidade for (lugar, _), pilha in self.pilhas.items()
                   if lugar in _SLOTS_BOLSA and pilha.item == item)


def vital_do_quadro(quadro: Quadro, handle: int, recurso: str) -> tuple[int, int, int] | None:
    """Devolve valor atual, máximo e ID de efeito quando a atualização é do próprio avatar."""
    op, corpo = quadro.opcode, quadro.corpo
    if (op, len(corpo)) not in ((GU_LP, 16), (GU_EP, 12), (GU_LP_EP, 20)):
        return None
    dono, efeito = unpack_from("<II", corpo)
    if dono != handle:
        return None
    if recurso == "lp" and op in (GU_LP, GU_LP_EP):
        atual, maximo = unpack_from("<ii", corpo, 8)
    elif recurso == "ep" and op in (GU_EP, GU_LP_EP):
        atual, maximo = unpack_from("<HH", corpo, 16 if op == GU_LP_EP else 8)
    else:
        return None
    return (atual, maximo, efeito) if 0 <= atual <= maximo else None


class ConsumiveisDBO:
    def __init__(self, acoes, registrar=None):
        self.acoes = acoes
        self.registrar = registrar or (lambda *args, **dados: None)
        self._incerto = False
        self._recusados: set[int] = set()
        self._estoque_publicado = False

    def conferir_estoque(self) -> bool:
        bolsa = self.acoes.bolsa
        if not self.acoes.aguardar(lambda: bolsa.carregada and bolsa.recargas is not None, timeout=5):
            self.registrar("treino pausado", motivo="O servidor ainda não confirmou bolsa e recargas.")
            return False
        estoque = {"lp": 0, "ep": 0}
        for (lugar, _), pilha in bolsa.pilhas.items():
            pocao = POCOES.get(pilha.item)
            if (lugar in _SLOTS_BOLSA and pocao and pilha.identificada and pilha.duracao == 0
                    and 0 < pilha.quantidade <= pocao.limite_pilha):
                estoque[pocao.recurso] += pilha.quantidade
        if not self._estoque_publicado:
            self.registrar("estoque de poções confirmado", lp=estoque["lp"], ep=estoque["ep"],
                           recarga_lp_ms=bolsa.recarga_restante(0), recarga_ep_ms=bolsa.recarga_restante(1))
            self._estoque_publicado = True
        if not estoque["lp"]:
            self.registrar("treino pausado", motivo="A bolsa observada ficou sem poções de LP para o combate.")
            return False
        return True

    def verificar_risco(self) -> None:
        lp, maximo = self.acoes.lp, self.acoes.lp_max
        if self.acoes.estado == _DESMAIADO or lp == 0 or (lp is not None and maximo and lp <= maximo * _LP_CRITICO):
            raise ErroConsumivel(f"LP crítico ({lp}/{maximo}). Interrompendo o ataque para recuperação.")

    def preparar(self) -> bool:
        if self._incerto:
            self.registrar("treino pausado", motivo="Releia a bolsa após confirmar o consumo pendente.")
            return False
        if not self.conferir_estoque():
            return False
        if not self.acoes.aguardar(lambda: self.acoes.lp is not None and bool(self.acoes.lp_max), timeout=5):
            self.registrar("treino pausado", motivo="O servidor ainda não confirmou o LP atual e máximo.")
            return False
        if self.acoes.estado == _DESMAIADO or self.acoes.lp == 0:
            self.registrar("treino pausado", motivo="LP atual do avatar indisponível ou igual a zero.")
            return False
        if self.acoes.lp < self.acoes.lp_max * _LP_PREPARACAO:
            if not self._recuperar("lp") and not self._aguardar_lp():
                return False
        if self.acoes.ep is not None and self.acoes.ep_max and self.acoes.ep < self.acoes.ep_max * _EP_PREPARACAO:
            self._recuperar("ep")
        return not self._incerto

    def _pocoes(self, recurso: str):
        for local, pilha in self.acoes.bolsa.pilhas.items():
            pocao = POCOES.get(pilha.item)
            if (local[0] in _SLOTS_BOLSA and pocao and pocao.recurso == recurso and pilha.identificada
                    and pilha.duracao == 0 and pilha.item not in self._recusados
                    and 0 < pilha.quantidade <= pocao.limite_pilha):
                yield local, pilha, pocao

    def _aguardar_lp(self) -> bool:
        if self._incerto:
            return False
        acoes = self.acoes
        bolsa = acoes.bolsa
        recargas = [bolsa.recarga_restante(pocao.grupo) for _, _, pocao in self._pocoes("lp")]
        if not recargas or any(ms is None or ms <= 0 for ms in recargas):
            return False
        espera_ms = min(recargas)
        melhor_lp = acoes.lp
        instancia = (acoes.mundo_tabela, acoes.mundo_id)

        def conferir_seguranca():
            nonlocal melhor_lp
            self.verificar_risco()
            if (acoes.mundo_tabela, acoes.mundo_id) != instancia or not acoes.lp_max:
                raise ErroConsumivel("O mundo ou os vitais mudaram durante a espera pela poção.")
            if acoes.lp is None or acoes.lp < melhor_lp:
                raise ErroConsumivel("LP caiu durante a espera pela poção. Encerrando o treino neste ponto.")
            melhor_lp = acoes.lp

        def recuperado():
            return acoes.lp is not None and bool(acoes.lp_max) and acoes.lp >= acoes.lp_max * _LP_PREPARACAO

        def em_descanso():
            return acoes.estado in _POSTURAS_DESCANSO

        def conferir_descanso():
            conferir_seguranca()
            if not em_descanso():
                raise ErroConsumivel("O personagem mudou de postura durante a espera pela poção.")

        try:
            conferir_seguranca()
            if not acoes.aguardar(em_descanso, timeout=2, verificar_risco=conferir_seguranca):
                raise ErroConsumivel("A recarga continua e o estado de descanso ainda não foi confirmado.")
            self.registrar("aguardando recuperação de LP", lp=acoes.lp, lp_max=acoes.lp_max,
                           recarga_ms=espera_ms, motivo="A poção ainda está em recarga. Aguardando fora de combate.")
            disponivel = acoes.aguardar(lambda: recuperado() or any(
                bolsa.recarga_restante(pocao.grupo) == 0 for _, _, pocao in self._pocoes("lp")),
                timeout=espera_ms / 1000 + 1, verificar_risco=conferir_descanso)
            conferir_descanso()
        except ErroConsumivel as erro:
            self.registrar("treino pausado", motivo=str(erro))
            return False
        if recuperado():
            self.registrar("LP recuperado naturalmente", lp=acoes.lp, lp_max=acoes.lp_max)
            return True
        return disponivel and self._recuperar("lp")

    def _recuperar(self, recurso: str) -> bool:
        atual = getattr(self.acoes, recurso)
        maximo = getattr(self.acoes, recurso + "_max")
        bolsa = self.acoes.bolsa
        opcoes = []
        for local, pilha, pocao in self._pocoes(recurso):
            if bolsa.recarga_restante(pocao.grupo) == 0:
                falta = maximo - atual
                opcoes.append((max(pocao.restaura - falta, 0), -min(pocao.restaura, falta), local, pilha, pocao))
        if not opcoes:
            self.registrar("poção aguardando", recurso=recurso,
                           motivo="Nenhuma pilha utilizável com recarga liberada.")
            return False
        _, _, local, pilha, pocao = min(opcoes)
        self.registrar("usando poção", item=pilha.item, recurso=recurso, estoque=bolsa.contar(pilha.item),
                       motivo=f"{recurso.upper()} abaixo da margem de início de combate ({atual}/{maximo}).")
        confirmacao = self._usar(local, pilha, pocao, atual)
        if confirmacao and recurso == "lp" and self.acoes.lp < self.acoes.lp_max * _LP_PREPARACAO:
            self.registrar("treino pausado", recurso=recurso, motivo="A cura ainda deixou LP abaixo da margem.")
            return False
        return confirmacao

    def _usar(self, local: tuple[int, int], pilha: Pilha, pocao: Pocao, atual: int) -> bool:
        acoes = self.acoes
        estoque = acoes.bolsa.contar(pilha.item)
        inicio = acoes.sequencia
        limite = monotonic() + 6
        self._incerto = True
        try:
            acoes.solicitar_consumivel(local)
            recibo = acoes.resposta(GU_ITEM_USE_RES, inicio,
                                     lambda c: len(c) == 10 and tuple(c[6:8]) == local,
                                     timeout=max(0, limite - monotonic()))
            resultado, item = unpack_from("<HI", recibo.corpo)
            if resultado != GAME_SUCCESS:
                self._incerto = False
                self._recusados.add(pilha.item)
                self.registrar("poção recusada", item=pilha.item, resultado=resultado)
                return False
            if item != pilha.item:
                raise ErroConsumivel("O aceite devolveu outro item para o slot usado.")
            acao = acoes.resposta(GU_CHAR_ACTION_ITEM, inicio,
                                  lambda c: len(c) == 2895 and unpack_from("<I", c)[0] == acoes.handle
                                  and unpack_from("<I", c, 10)[0] == item
                                  and unpack_from("<I", c, 15)[0] == acoes.handle,
                                  timeout=max(0, limite - monotonic()))
            codigo, evento = unpack_from("<HI", acao.corpo, 4)
            if codigo != GAME_SUCCESS or not acao.corpo[14] or not evento or evento == 0xFFFFFFFF:
                raise ErroConsumivel("A ação do item ainda não confirma um efeito aplicado.")

            def foi_aplicado():
                if acoes.bolsa.contar(item) != estoque - 1:
                    return None
                restante = acoes.bolsa.pilhas.get(local)
                if pilha.quantidade == 1:
                    if restante is not None:
                        return None
                elif (restante is None or restante.handle != pilha.handle
                      or restante.item != item or restante.quantidade != pilha.quantidade - 1):
                    return None
                for numero, quadro in acoes.eventos:
                    if numero > inicio:
                        vital = vital_do_quadro(quadro, acoes.handle, pocao.recurso)
                        if vital is not None and vital[2] == evento and vital[0] > atual:
                            return vital[0]
                return None

            if not acoes.aguardar(foi_aplicado, timeout=max(0, limite - monotonic())):
                raise ErroConsumivel("A pilha e o efeito do avatar ainda não foram confirmados.")
        except TimeoutError:
            self.registrar("consumo pendente", item=pilha.item, motivo="O servidor ainda não confirmou o uso.")
            return False
        except ErroSessao as erro:
            self.registrar("consumo pendente", item=pilha.item, motivo=str(erro))
            return False
        acoes.bolsa.recargas[pocao.grupo] = monotonic() + pocao.recarga_ms / 1000
        self._incerto = False
        self.registrar("poção confirmada", item=item, efeito=evento,
                       recurso=pocao.recurso, antes=atual, valor_confirmado=foi_aplicado(),
                       estoque_antes=estoque, estoque_depois=estoque - 1, recarga_ms=pocao.recarga_ms)
        return True
