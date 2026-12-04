import unittest
from collections import deque
from struct import pack, pack_into
from unittest.mock import Mock, patch

from acoes_dbo import AcoesDBO, ObjetoDBO, STANDING, UG_ATTACK_BEGIN, UG_ATTACK_END, UG_FIGHT_MODE, UG_ITEM_USE
from consumiveis_dbo import (ConsumiveisDBO, ErroConsumivel, GU_CHAR_ACTION_ITEM, GU_EP, GU_ITEM_COOL_TIME_INFO,
                             GU_ITEM_CREATE, GU_ITEM_DELETE, GU_ITEM_INFO, GU_ITEM_STACK_UPDATE, GU_ITEM_UPDATE,
                             GU_ITEM_USE_RES, GU_LP)
from sessao_dbo import GAME_SUCCESS, Quadro


class SessaoSimulada:
    handle = 31
    posicao = (1.0, 0.0, 2.0)
    mundo_id = mundo_tabela = 1
    lp_inicial = lp_max_inicial = 1000
    ep_inicial = ep_max_inicial = 400

    def __init__(self):
        self.recebidos = deque()
        self.enviados = []

    def receber(self, timeout=None):
        if not self.recebidos:
            raise TimeoutError
        return self.recebidos.popleft()

    def enviar(self, codigo, corpo):
        self.enviados.append((codigo, corpo))


def pacote_bolsa(*pilhas):
    corpo = bytearray(3102)
    corpo[1] = len(pilhas)
    for indice, (handle, item, lugar, slot, quantidade) in enumerate(pilhas):
        pack_into("<IIBBB", corpo, 2 + indice * 124, handle, item, lugar, slot, quantidade)
    return Quadro(GU_ITEM_INFO, bytes(corpo))


def pacote_recargas(*grupos):
    corpo = bytearray(199)
    corpo[0] = len(grupos)
    for indice, (grupo, restante) in enumerate(grupos):
        pack_into("<BII", corpo, 1 + indice * 9, grupo, 120000, restante)
    return Quadro(GU_ITEM_COOL_TIME_INFO, bytes(corpo))


def resposta_uso(item, slot, codigo=GAME_SUCCESS, lugar=1):
    return Quadro(GU_ITEM_USE_RES, pack("<HIBBBB", codigo, item, lugar, slot, 255, 255))


def efeito_item(item, evento):
    corpo = pack("<IHIIBI", 31, GAME_SUCCESS, evento, item, 1, 31).ljust(2895, b"\0")
    return Quadro(GU_CHAR_ACTION_ITEM, corpo)


class TesteConsumiveis(unittest.TestCase):
    def setUp(self):
        self.sessao = SessaoSimulada()
        self.acoes = AcoesDBO(self.sessao)
        self.acoes.estado = STANDING
        self.log = Mock()
        self.consumiveis = ConsumiveisDBO(self.acoes, self.log)

    def test_cura_lp_confirma_evento_e_baixa_correta_antes_de_liberar(self):
        self.acoes.observar(pacote_bolsa((41, 18012, 1, 1, 2), (42, 18011, 2, 3, 3)))
        self.acoes.observar(pacote_recargas())
        self.acoes.lp = 300
        self.sessao.recebidos.extend([
            Quadro(GU_LP, pack("<IIii", 31, 501, 1000, 1000)),
            efeito_item(18011, 501),
            Quadro(GU_ITEM_STACK_UPDATE, pack("<IB?", 42, 2, False)),
            resposta_uso(18011, 3, lugar=2),
        ])

        self.assertTrue(self.consumiveis.preparar())
        op, corpo = self.sessao.enviados[0]
        self.assertEqual(op, UG_ITEM_USE)
        self.assertEqual(corpo, pack("<IBBI", 31, 2, 3, 0xFFFFFFFF)
                         + bytes.fromhex("00 00 64 00 00 00 00 00 00 00 c8 00")
                         + pack("<hhhBBB", 0, 0, 10000, 255, 255, 0))
        self.assertEqual(self.acoes.bolsa.contar(18011), 2)
        self.assertGreater(self.acoes.bolsa.recarga_restante(0), 119000)
        self.assertEqual(self.acoes.bolsa.recarga_restante(1), 0)
        self.log.assert_called_with("poção confirmada", item=18011, efeito=501, recurso="lp", antes=300,
                                    valor_confirmado=1000, estoque_antes=3, estoque_depois=2, recarga_ms=120000)

    def test_ep_independe_da_recarga_lp_e_reconhece_ultima_pilha(self):
        self.acoes.observar(pacote_bolsa((51, 18021, 1, 5, 1), (41, 18011, 1, 3, 2)))
        self.acoes.observar(pacote_recargas((0, 60_000)))
        self.acoes.ep = 10
        self.sessao.recebidos.extend([
            Quadro(GU_EP, pack("<IIHH", 31, 502, 400, 400)),
            efeito_item(18021, 502),
            Quadro(GU_ITEM_DELETE, pack("<IBB", 51, 1, 5)),
            resposta_uso(18021, 5),
        ])

        self.assertTrue(self.consumiveis.preparar())
        self.assertEqual(self.acoes.ep, 400)
        self.assertEqual(self.acoes.bolsa.contar(18021), 0)
        self.assertGreater(self.acoes.bolsa.recarga_restante(1), 119000)

    def test_falta_recarga_declina_lp_e_margem_saudavel_preserva_pocao(self):
        self.acoes.observar(pacote_bolsa((41, 18011, 1, 3, 2)))
        self.acoes.lp = 501
        self.assertFalse(self.consumiveis.preparar())
        self.acoes.observar(pacote_recargas((0, 3000)))
        self.assertTrue(self.consumiveis.preparar())
        self.acoes.lp = 450
        self.assertFalse(self.consumiveis.preparar())
        self.assertFalse(self.sessao.enviados)

    def test_recuperacao_natural_libera_treino_sem_gastar_pocao_em_recarga(self):
        self.acoes.observar(pacote_bolsa((41, 18011, 1, 3, 2)))
        self.acoes.observar(pacote_recargas((0, 3000)))
        self.acoes.lp = 450
        self.sessao.recebidos.append(Quadro(GU_LP, pack("<IIii", 31, 0, 530, 1000)))
        self.assertTrue(self.consumiveis.preparar())
        self.assertFalse(self.sessao.enviados)
        self.log.assert_any_call("LP recuperado naturalmente", lp=530, lp_max=1000)

    def test_aguarda_recarga_liberar_e_usa_uma_pocao(self):
        self.acoes.observar(pacote_bolsa((41, 18011, 1, 3, 2)))
        self.acoes.observar(pacote_recargas((0, 3000)))
        self.acoes.lp = 450
        self.sessao.recebidos.extend([
            pacote_recargas(), Quadro(GU_LP, pack("<IIii", 31, 503, 1000, 1000)), efeito_item(18011, 503),
            Quadro(GU_ITEM_STACK_UPDATE, pack("<IB?", 41, 1, False)), resposta_uso(18011, 3),
        ])
        self.assertTrue(self.consumiveis.preparar())
        self.assertEqual([op for op, _ in self.sessao.enviados], [UG_ITEM_USE])

    def test_queda_de_lp_na_espera_interrompe_antes_do_proximo_combate(self):
        self.acoes.observar(pacote_bolsa((41, 18011, 1, 3, 2)))
        self.acoes.observar(pacote_recargas((0, 3000)))
        self.acoes.lp = 450
        self.sessao.recebidos.extend([Quadro(GU_LP, pack("<IIii", 31, 0, 440, 1000)), pacote_recargas()])
        self.assertFalse(self.consumiveis.preparar())
        self.assertFalse(self.sessao.enviados)
        self.assertEqual(len(self.sessao.recebidos), 1)

    def test_preparo_le_maximos_do_calculo_do_servidor_depois_do_perfil_zerado(self):
        self.acoes.lp_max = self.acoes.ep_max = 0
        atributos = bytearray(365)
        pack_into("<IB", atributos, 0, 31, 104)
        atributos[5:18] = b"\xff" * 13
        pack_into("<iH", atributos, 30, 1200, 500)
        pack_into("<H2xH", atributos, 64, 44, 24)
        self.sessao.recebidos.extend([
            pacote_bolsa((41, 18011, 1, 3, 2)), pacote_recargas(), Quadro(5002, bytes(atributos)),
        ])

        self.assertTrue(self.consumiveis.preparar())
        self.assertEqual((self.acoes.lp_max, self.acoes.ep_max), (1200, 500))
        self.assertEqual(self.acoes.ataque, (44, 24))
        self.assertFalse(self.sessao.enviados)

    def test_estoque_inicial_bloqueia_sem_lp_e_permite_combate_sem_ep(self):
        self.sessao.recebidos.extend([pacote_bolsa((51, 18021, 1, 5, 2)), pacote_recargas()])
        self.assertFalse(self.consumiveis.conferir_estoque())
        self.log.assert_any_call("estoque de poções confirmado", lp=0, ep=2, recarga_lp_ms=0, recarga_ep_ms=0)
        self.acoes.observar(pacote_bolsa((41, 18011, 1, 3, 2)))
        self.acoes.ep = 0
        self.assertTrue(self.consumiveis.preparar())
        self.assertFalse(self.sessao.enviados)

    def test_pagina_truncada_nao_confirma_estoque(self):
        completa = pacote_bolsa((41, 18011, 1, 3, 5))
        self.acoes.observar(Quadro(GU_ITEM_INFO, completa.corpo[:126]))
        self.acoes.observar(pacote_recargas())
        self.assertFalse(self.consumiveis.conferir_estoque())
        self.assertFalse(self.sessao.enviados)

    def test_criacao_e_atualizacao_distinguem_identificacao_do_slot(self):
        corpo = bytearray(137)
        pack_into("<I8xI4xBBB2x?", corpo, 0, 41, 18011, 2, 3, 4, False)
        self.acoes.observar(Quadro(GU_ITEM_CREATE, bytes(corpo)))
        self.assertTrue(self.acoes.bolsa.pilhas[2, 3].identificada)
        corpo[25] = 1
        self.acoes.observar(Quadro(GU_ITEM_UPDATE, bytes(corpo[:136])))
        self.assertFalse(self.acoes.bolsa.pilhas[2, 3].identificada)

    def test_ack_sozinho_mantem_consumo_pendente_e_nao_repete(self):
        self.acoes.observar(pacote_bolsa((41, 18011, 1, 3, 2)))
        self.acoes.observar(pacote_recargas())
        self.acoes.lp = 300
        self.sessao.recebidos.extend([
            resposta_uso(18011, 3),
            efeito_item(18011, 503),
            Quadro(GU_ITEM_STACK_UPDATE, pack("<IB?", 41, 1, False)),
            Quadro(GU_LP, pack("<IIii", 31, 504, 500, 1000)),
        ])

        self.assertFalse(self.consumiveis.preparar())
        self.assertFalse(self.consumiveis.preparar())
        self.assertEqual(len(self.sessao.enviados), 1)

    def test_baixa_de_outra_pilha_do_mesmo_item_nao_confirma_consumo(self):
        self.acoes.observar(pacote_bolsa((41, 18011, 1, 3, 2), (42, 18011, 1, 4, 2)))
        self.acoes.observar(pacote_recargas())
        self.acoes.lp = 300
        self.sessao.recebidos.extend([
            Quadro(GU_LP, pack("<IIii", 31, 501, 1000, 1000)),
            efeito_item(18011, 501),
            Quadro(GU_ITEM_STACK_UPDATE, pack("<IB?", 42, 1, False)),
            resposta_uso(18011, 3),
        ])
        self.assertFalse(self.consumiveis.preparar())
        self.assertEqual(self.acoes.bolsa.contar(18011), 3)
        self.assertEqual(len(self.sessao.enviados), 1)

    def test_uma_recusa_do_servidor_nao_vira_consumo_nem_rajada_de_ep(self):
        self.acoes.observar(pacote_bolsa((51, 18021, 1, 5, 2), (41, 18011, 1, 3, 2)))
        self.acoes.observar(pacote_recargas())
        self.acoes.ep = 10
        self.sessao.recebidos.append(resposta_uso(18021, 5, codigo=802))

        self.assertTrue(self.consumiveis.preparar())
        self.assertTrue(self.consumiveis.preparar())
        self.assertEqual(self.acoes.bolsa.contar(18021), 2)
        self.assertEqual(len(self.sessao.enviados), 1)

    def test_ataque_para_com_lp_critico_ainda_sem_evento_de_ataque(self):
        mob = ObjetoDBO(71, "mob", 100, (1.0, 0.0, 3.0), lp=100, estado=2)
        self.acoes.objetos = {mob.handle: mob}
        self.sessao.recebidos.append(Quadro(GU_LP, pack("<IIii", 31, 50, 219, 1000)))
        with patch.object(self.acoes, "selecionar"), self.assertRaises(ErroConsumivel):
            self.acoes.atacar(mob, verificar_risco=self.consumiveis.verificar_risco)
        self.assertEqual([op for op, _ in self.sessao.enviados],
                         [UG_FIGHT_MODE, UG_ATTACK_BEGIN, UG_ATTACK_END, UG_FIGHT_MODE])
