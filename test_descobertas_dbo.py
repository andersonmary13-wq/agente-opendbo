from struct import pack
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from acoes_dbo import AcoesDBO, ObjetoDBO
from monumentos_dbo import Monumento, MonumentosDBO
from portais_dbo import DestinoPortal, PortaisDBO, Teletransportador, ViagemRecusada
from sessao_dbo import Quadro


def avatar():
    sessao = SimpleNamespace(handle=7, posicao=(0, 0, 0), mundo_tabela=1, mundo_id=5, enviar=Mock(),
                              zeni_inicial=80, deslocamento_objetos=200)
    return AcoesDBO(sessao)


class TesteDescobertas(TestCase):
    def test_teletransportador_registra_uma_vez_e_ignora_origem_errada(self):
        acoes = avatar()
        acoes.objetos[20] = ObjetoDBO(20, "npc", 8512101, (1, 0, 0))
        origem = Teletransportador(8512101, 1, 1, (1, 0, 0), 42)
        destino = DestinoPortal(1, 1, (1, 0, 0), (), ())
        portais = PortaisDBO(acoes, {1: destino}, (origem,))
        portais.observar(Quadro(5500, bytes(101)))
        with self.assertRaises(ViagemRecusada):
            portais.registrar(origem, instancia=4)
        acoes.sessao.enviar.assert_not_called()

        resposta = Quadro(5501, pack("<HIB", 500, 20, 1))
        acoes.resposta = Mock(return_value=resposta)
        self.assertTrue(portais.registrar(origem, instancia=5))
        self.assertFalse(portais.registrar(origem, instancia=5))
        acoes.sessao.enviar.assert_called_once_with(4120, pack("<I", 20))

    def test_portal_usa_saldo_observado_e_reserva_antes_de_enviar(self):
        acoes = avatar()
        origem = Teletransportador(8512101, 1, 1, (1, 0, 0), 42)
        destino = DestinoPortal(2, 1, (20, 0, 0), (1, 0), (25, 0))
        saida = DestinoPortal(1, 1, (0, 0, 0), (0, 2), (0, 31))
        p = PortaisDBO(acoes, {1: saida, 2: destino}, (origem,))
        p.observar(Quadro(5500, bytes((1, 2)).ljust(101, b"\x00")))
        p.observar(Quadro(5125, pack("<IIBB", 8, 90000, 0, 19)))
        with self.assertRaisesRegex(ViagemRecusada, "Zeni"):
            p.viajar(origem, 2, 50, instancia=5)
        acoes.sessao.enviar.assert_not_called()

    def test_monumento_usa_mapa_da_sessao_e_confirma_uma_vez(self):
        acoes = avatar()
        mapa = MonumentosDBO(acoes, ())
        ponto = Monumento(25, 17, 22, 1, (1, 0, 0), 42)
        mapa.observar(Quadro(5503, bytes(10)))
        acoes.resposta = Mock(return_value=Quadro(5504, pack("<HI", 500, 217)))
        self.assertTrue(mapa.revelar(ponto, instancia=5))
        self.assertFalse(mapa.revelar(ponto, instancia=5))
        acoes.sessao.enviar.assert_called_once_with(4143, pack("<I", 217))
