import unittest
from collections import deque
from contextlib import closing
from pathlib import Path
import sqlite3
from struct import pack, pack_into
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock

from acoes_dbo import AcoesDBO, GU_ZENI, ObjetoDBO
from compras_treino_dbo import (ComprasTreino, GU_SHOP_BUY, GU_SHOP_END, GU_SHOP_START, QILABIYA,
                               UG_SHOP_BUY, UG_SHOP_END, UG_SHOP_START)
from consumiveis_dbo import GU_ITEM_COOL_TIME_INFO, GU_ITEM_CREATE, GU_ITEM_INFO
from sessao_dbo import GAME_SUCCESS, Quadro


_BOLSA = 550000
_FICHA, _AVATAR, _NPC = 51, 570, 987


class SessaoSimulada:
    handle = _AVATAR
    auth = ("127.0.0.1", 20200)
    zeni_inicial = 3500
    posicao = (1.0, 0.0, 2.0)
    mundo_id = mundo_tabela = 1
    personagem = SimpleNamespace(id=_FICHA, nivel=4)

    def __init__(self):
        self.recebidos = deque()
        self.enviados = []
        self.roteiro = {}

    def receber(self, timeout=None):
        if not self.recebidos:
            raise TimeoutError
        return self.recebidos.popleft()

    def enviar(self, op, corpo=b""):
        self.enviados.append((op, corpo))
        self.recebidos.extend(self.roteiro.get(op, ()))


def escrever_tabelas(pasta):
    bolsa = bytearray(372)
    pack_into("<IB", bolsa, 0, _BOLSA, 1)
    bolsa[178], bolsa[252] = 27, 3
    pocoes = []
    for id_, preco in ((18011, 375), (18021, 265)):
        item = bytearray(372)
        pack_into("<IB", item, 0, id_, 1)
        item[186] = 100
        pack_into("<I", item, 192, preco)
        pocoes.append(item)
    (pasta / "Table_Item_Data.rdf").write_bytes(b"\x01" + bolsa + b"".join(pocoes))
    pagina = bytearray(516)
    pack_into("<I", pagina, 0, 11542)
    pack_into("<I4xI", pagina, 48, 18011, 18021)
    (pasta / "Table_Merchant_Data.rdf").write_bytes(b"\x01" + pagina)
    npc = bytearray(500)
    pack_into("<I", npc, 0, QILABIYA)
    pack_into("<I4xI", npc, 448, 1, 11542)
    (pasta / "Table_NPC_Data.rdf").write_bytes(b"\x01" + npc)


def bolsa(*itens):
    corpo = bytearray(3102)
    corpo[1] = len(itens)
    for indice, dados in enumerate(itens):
        pack_into("<IIBBB", corpo, 2 + indice * 124, *dados)
    return Quadro(GU_ITEM_INFO, bytes(corpo))


def nova_pilha(item, quantidade, posicao, *, ficha=_FICHA, nova=True):
    dados = bytearray(137)
    pack_into("<I8xIIBBB", dados, 0, 340 + posicao, item, ficha, 1, posicao, quantidade)
    dados[136] = nova
    return Quadro(GU_ITEM_CREATE, bytes(dados))


def saldo_apos(valor, avatar=_AVATAR):
    return Quadro(GU_ZENI, pack("<IIBB", avatar, valor, 0, 1))


class TesteCompraTreino(unittest.TestCase):
    def setUp(self):
        temporario = TemporaryDirectory()
        self.addCleanup(temporario.cleanup)
        pasta = Path(temporario.name)
        escrever_tabelas(pasta)
        posicao = {"world_id": 1, "map_id": 77, "x": 8.0, "y": 0.0, "z": 2.0}
        self.tabelas = pasta
        self.spawns = {QILABIYA: [posicao]}
        self.diario = pasta / "compras.sqlite"
        self.compras = ComprasTreino(self.tabelas, self.spawns, diario=self.diario)
        self.sessao = SessaoSimulada()
        self.acoes = AcoesDBO(self.sessao)
        self.acoes.observar(bolsa((60, _BOLSA, 0, 0, 1), (61, 18011, 1, 0, 3)))
        self.acoes.observar(Quadro(GU_ITEM_COOL_TIME_INFO, bytes(199)))
        self.npc = ObjetoDBO(_NPC, "npc", QILABIYA, (8.0, 0.0, 2.0))
        self.acoes.objetos[_NPC] = self.npc
        self.rota = Mock()
        self.rota.localizar.return_value = 77, "Shopping District"
        self.rota.esta_ao_lado_do_npc.return_value = True

        def aproximar(_):
            self.acoes.posicao = (6.0, 0.0, 2.0)
            return self.npc

        self.motor = SimpleNamespace(acoes=self.acoes, sessao=self.sessao, permitir_viagem=False,
                                     mapa=77, rota=self.rota, registrar=Mock(), _alcancar_npc=Mock(side_effect=aproximar))
        self.sessao.roteiro = {
            UG_SHOP_START: [Quadro(GU_SHOP_START, pack("<IBH", _NPC, 0, GAME_SUCCESS))],
            UG_SHOP_END: [Quadro(GU_SHOP_END, pack("<H", GAME_SUCCESS))],
        }

    def test_compra_apenas_falta_na_loja_correta_e_confirma_volta(self):
        self.sessao.roteiro[UG_SHOP_BUY] = [saldo_apos(2485), nova_pilha(18011, 2, 1),
                                           nova_pilha(18021, 1, 2), Quadro(GU_SHOP_BUY, pack("<IH", _NPC, GAME_SUCCESS))]
        resultado = self.compras.repor(self.motor, {18011: 5, 18021: 1}, 2000)
        self.assertEqual(resultado.estado, "confirmada")
        self.assertEqual(resultado.comprados, {18011: 2, 18021: 1})
        self.assertEqual(resultado.saldo, 2485)
        self.assertEqual(self.sessao.enviados, [
            (UG_SHOP_START, pack("<IB", _NPC, 0)),
            (UG_SHOP_BUY, pack("<IB6B", _NPC, 2, 0, 0, 2, 0, 2, 1)),
            (UG_SHOP_END, b""),
        ])
        self.rota.chegar.assert_called_once_with((1.0, 0.0, 2.0), tolerancia=2.0)

    def test_limita_quantidade_ao_saldo_que_sobra_apos_reserva(self):
        self.sessao.roteiro[UG_SHOP_BUY] = [saldo_apos(3125), nova_pilha(18011, 1, 1),
                                           Quadro(GU_SHOP_BUY, pack("<IH", _NPC, GAME_SUCCESS))]
        resultado = self.compras.repor(self.motor, {18011: 5, 18021: 1}, 3100)
        self.assertEqual((resultado.estado, resultado.comprados, resultado.saldo), ("parcial", {18011: 1}, 3125))

    def test_bolsa_sem_capacidade_confirmada_e_sem_vagas_nao_geram_pedido(self):
        for pagina in (bolsa((60, 99999, 0, 0, 1), (61, 18011, 1, 0, 3)),
                       bolsa((60, _BOLSA, 0, 0, 1), (61, 18011, 1, 0, 3),
                             (62, 18021, 1, 1, 1), (63, 1234, 1, 2, 1))):
            self.acoes.observar(pagina)
            self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 0).estado, "bloqueada")
        self.assertFalse(self.sessao.enviados)
        self.motor._alcancar_npc.assert_not_called()

    def test_saldo_de_outro_avatar_nao_libera_a_compra(self):
        self.sessao.roteiro[UG_SHOP_BUY] = [saldo_apos(2750, avatar=1), nova_pilha(18011, 2, 1),
                                           Quadro(GU_SHOP_BUY, pack("<IH", _NPC, GAME_SUCCESS))]
        resultado = self.compras.repor(self.motor, {18011: 5}, 1000)
        self.assertEqual(resultado.estado, "incerta")
        self.assertEqual(self.acoes.zeni, 3500)
        self.rota.chegar.assert_not_called()

    def test_pilha_de_outra_ficha_nao_confirma_recebimento(self):
        self.sessao.roteiro[UG_SHOP_BUY] = [saldo_apos(2750), nova_pilha(18011, 2, 1, ficha=_FICHA + 1),
                                           Quadro(GU_SHOP_BUY, pack("<IH", _NPC, GAME_SUCCESS))]
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
        self.assertEqual(self.acoes.zeni, 2750)

    def test_bolsa_temporaria_nao_entra_nas_vagas_confirmadas(self):
        pagina = bytearray(bolsa((60, _BOLSA, 0, 0, 1), (61, 18011, 1, 0, 3)).corpo)
        pagina[2 + 107] = 1
        self.acoes.observar(Quadro(GU_ITEM_INFO, bytes(pagina)))
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "bloqueada")
        self.assertFalse(self.sessao.enviados)

    def test_ack_perdido_preserva_guardas_e_nao_repete_compra(self):
        self.sessao.roteiro[UG_SHOP_BUY] = [saldo_apos(2750), nova_pilha(18011, 2, 1)]
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
        self.assertEqual(self.compras.repor(self.motor, {18011: 7}, 1000).estado, "incerta")
        self.assertEqual([op for op, _ in self.sessao.enviados], [UG_SHOP_START, UG_SHOP_BUY, UG_SHOP_END])

    def _reabrir_leitura(self, *, saldo, unidades, desconhecida=False, duracao=0):
        nova = SessaoSimulada()
        nova.handle += 1
        nova.zeni_inicial = saldo
        acoes = AcoesDBO(nova)
        pagina = bytearray(bolsa((60, _BOLSA, 0, 0, 1), (61, 18011, 1, 0, unidades)).corpo)
        pagina[2 + 124 + 13] = desconhecida
        pagina[2 + 124 + 107] = duracao
        acoes.observar(Quadro(GU_ITEM_INFO, bytes(pagina)))
        acoes.observar(Quadro(GU_ITEM_COOL_TIME_INFO, bytes(199)))
        self.motor.sessao, self.motor.acoes = nova, acoes
        return nova, ComprasTreino(self.tabelas, self.spawns, diario=self.diario)

    def test_reinicio_com_leitura_inconclusiva_nao_dispara_segundo_pedido(self):
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
        nova, recompras = self._reabrir_leitura(saldo=3500, unidades=3)
        self.assertEqual(recompras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
        self.assertFalse(nova.enviados)
        self.assertEqual([op for op, _ in self.sessao.enviados], [UG_SHOP_START, UG_SHOP_BUY, UG_SHOP_END])

    def test_reinicio_reconcilia_estoque_e_debito_sem_novo_pedido(self):
        self.sessao.roteiro[UG_SHOP_BUY] = [saldo_apos(2750), nova_pilha(18011, 2, 1)]
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
        nova, recompras = self._reabrir_leitura(saldo=2750, unidades=5)
        conciliada = recompras.repor(self.motor, {18011: 5}, 1000)
        self.assertEqual((conciliada.estado, conciliada.comprados), ("confirmada", {18011: 2}))
        self.assertEqual(recompras.repor(self.motor, {18011: 5}, 1000).estado, "suficiente")
        self.assertFalse(nova.enviados)

    def test_saldo_e_total_bruto_de_pilha_inutilizavel_nao_conciliam_compra(self):
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
        for leitura in ({"desconhecida": True}, {"duracao": 1}):
            with self.subTest(leitura=leitura):
                nova, recompras = self._reabrir_leitura(saldo=2750, unidades=5, **leitura)
                self.assertEqual(recompras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
                self.assertFalse(nova.enviados)
        with closing(sqlite3.connect(self.diario)) as banco:
            self.assertEqual(banco.execute("SELECT COUNT(*) FROM compras_pendentes").fetchone(), (1,))

    def test_conciliacao_ignora_pilha_inutilizavel_ja_existente_no_pedido(self):
        pagina = bytearray(bolsa((60, _BOLSA, 0, 0, 1), (61, 18011, 1, 0, 3)).corpo)
        pagina[2 + 124 + 13] = 1
        self.acoes.observar(Quadro(GU_ITEM_INFO, bytes(pagina)))
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
        nova, recompras = self._reabrir_leitura(saldo=1625, unidades=5)
        conciliada = recompras.repor(self.motor, {18011: 5}, 1000)
        self.assertEqual((conciliada.estado, conciliada.comprados), ("confirmada", {18011: 5}))
        self.assertFalse(nova.enviados)

    def test_criacao_sem_marca_de_item_novo_nao_confirma_compra(self):
        self.sessao.roteiro[UG_SHOP_BUY] = [saldo_apos(2750), nova_pilha(18011, 2, 1, nova=False),
                                           Quadro(GU_SHOP_BUY, pack("<IH", _NPC, GAME_SUCCESS))]
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")

    def test_registro_confirmado_no_disco_antes_de_4065(self):
        enviar = self.sessao.enviar

        def conferir_antes_de_enviar(op, corpo=b""):
            if op == UG_SHOP_BUY:
                with closing(sqlite3.connect(self.diario)) as banco:
                    ficha, avatar, saldo = banco.execute("SELECT ficha, avatar, saldo FROM compras_pendentes").fetchone()
                self.assertEqual((ficha, avatar, saldo), (_FICHA, _AVATAR, 2750))
            enviar(op, corpo)

        self.sessao.enviar = conferir_antes_de_enviar
        self.sessao.roteiro[UG_SHOP_BUY] = [saldo_apos(2750), nova_pilha(18011, 2, 1),
                                           Quadro(GU_SHOP_BUY, pack("<IH", _NPC, GAME_SUCCESS))]
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "confirmada")
        with closing(sqlite3.connect(self.diario)) as banco:
            self.assertEqual(banco.execute("SELECT COUNT(*) FROM compras_pendentes").fetchone(), (0,))

    def test_erro_local_de_gravacao_impede_envio_de_compra(self):
        arquivo = self.tabelas / "arquivo-no-lugar-da-pasta"
        arquivo.write_bytes(b"x")
        compras = ComprasTreino(self.tabelas, self.spawns, diario=arquivo / "compras.sqlite")
        resultado = compras.repor(self.motor, {18011: 5}, 1000)
        self.assertEqual(resultado.estado, "bloqueada")
        self.assertEqual([op for op, _ in self.sessao.enviados], [UG_SHOP_START, UG_SHOP_END])

    def test_guarda_de_area_e_reserva_antes_da_abertura(self):
        self.motor.mapa = 22
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 0).estado, "bloqueada")
        self.motor.mapa = 77
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 3200).estado, "bloqueada")
        self.assertFalse(self.sessao.enviados)

    def test_recusa_apos_debito_exige_conferencia(self):
        self.sessao.roteiro[UG_SHOP_BUY] = [saldo_apos(2750), Quadro(GU_SHOP_BUY, pack("<IH", _NPC, 999))]
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
        self.assertEqual(self.compras.repor(self.motor, {18011: 5}, 1000).estado, "incerta")
