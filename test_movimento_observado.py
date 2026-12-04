from struct import pack
from time import monotonic
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from acoes_dbo import (AcoesDBO, DEST_MOVE, FAINTING, STANDING, DeslocamentoInterrompido, ErroAcao,
                       UG_DEST_MOVE, compactar_posicao)
from movimento_observado import GU_POSICAO_AGENTE, UG_CHAR_MOVE, MovimentoObservado, PosicaoObservada, _RESPOSTA
from sessao_dbo import Quadro


class TesteMovimentoObservado(TestCase):
    def setUp(self):
        self.sessao = SimpleNamespace(handle=7, posicao=(10.0, 4.0, 8.0), mundo_tabela=1, mundo_id=2,
                                     enviar=Mock())
        self.acoes = AcoesDBO(self.sessao)
        self.movimento = MovimentoObservado(self.acoes)

    def test_amostra_aceita_so_identidade_instancia_e_pedido_em_aberto(self):
        self.movimento.pedido = 9
        self.movimento.aguardando = True

        def resposta(nonce=9, handle=7, instancia=2, mundo=1):
            return Quadro(GU_POSICAO_AGENTE, _RESPOSTA.pack(nonce, handle, instancia, mundo, DEST_MOVE, 0, 0,
                                                          11.0, 4.2, 9.0, 1.0, 0.0, 0.0))

        for invalido in (resposta(nonce=1), resposta(handle=8), resposta(instancia=4), resposta(mundo=7)):
            self.movimento.observar(invalido)
        self.assertIsNone(self.movimento.ultima)
        self.movimento.observar(resposta())
        self.assertAlmostEqual(self.acoes.posicao[1], 4.2, places=6)
        self.assertEqual(self.acoes.posicao[0], 11)

    def test_marcha_com_observacao_envia_destino_sem_trocar_postura(self):
        destino = (20.0, 4.0, 8.0)
        self.acoes.estado = STANDING
        self.acoes.movimento_observado = SimpleNamespace(amostrar=Mock(), destinos_tentados=0,
                                                        esperar_destino=Mock(return_value=destino))
        self.acoes.resposta = Mock()
        self.assertEqual(self.acoes.mover(destino, origem_validada=self.sessao.posicao), destino)
        self.acoes.movimento_observado.amostrar.assert_not_called()
        (opcode, dados), = [c.args for c in self.sessao.enviar.call_args_list]
        self.assertEqual(opcode, UG_DEST_MOVE)
        self.assertEqual(dados[1:13], compactar_posicao(self.sessao.posicao))
        self.assertEqual(dados[13:25], compactar_posicao(destino))
        confirma = self.acoes.resposta.call_args.args[2]
        cabecalho = pack("<IB", self.acoes.handle, DEST_MOVE) + bytes(66) + b"\1"
        self.assertFalse(confirma(cabecalho + pack("<fff", 18, 4, 8)))
        self.assertTrue(confirma(cabecalho + pack("<fff", *destino)))

    def test_nao_envia_da_posicao_que_mudou_apos_validacao(self):
        self.acoes.estado = STANDING
        self.acoes.movimento_observado = self.movimento
        with self.assertRaises(DeslocamentoInterrompido):
            self.acoes.mover((20, 4, 8), origem_validada=(9, 4, 8))
        self.sessao.enviar.assert_not_called()

    def test_nao_emenda_curva_antes_de_chegar_ao_ponto(self):
        destino = (20, 4, 8)
        self.movimento.amostrar = Mock(side_effect=[PosicaoObservada(DEST_MOVE, False, False,
                                                                    (19.5, 4, 8), (1, 0, 0)),
                                                   PosicaoObservada(DEST_MOVE, False, True, destino, (1, 0, 0))])
        self.assertEqual(self.movimento.esperar_destino(destino, 0.9, monotonic() + 3), destino)
        self.assertEqual(self.movimento.amostrar.call_count, 2)

    def test_caido_nao_e_parada_confirmada_e_nao_envia_pacote(self):
        self.movimento.amostrar = Mock(return_value=PosicaoObservada(FAINTING, False, False,
                                                                     (12, 4, 9), (1, 0, 0)))
        with self.assertRaises(ErroAcao):
            self.movimento.parar(monotonic() + 3)
        self.sessao.enviar.assert_not_called()

    def test_parada_usa_ultima_posicao_do_servidor(self):
        posicao = (12.0, 4.0, 9.0)
        self.movimento.amostrar = Mock(return_value=PosicaoObservada(DEST_MOVE, False, True, posicao, (1, 0, 0)))
        self.acoes.resposta = Mock()
        self.movimento.parar(monotonic() + 3)
        (opcode, dados), = [c.args for c in self.sessao.enviar.call_args_list]
        self.assertEqual(opcode, UG_CHAR_MOVE)
        self.assertEqual(dados[:20], b"\0" + compactar_posicao(posicao) + pack("<hhhB", 10000, 0, 0, 0))

    def test_termino_reportado_fora_da_tolerancia_gera_interrupcao(self):
        self.movimento.amostrar = Mock(return_value=PosicaoObservada(DEST_MOVE, False, True,
                                                                     (13, 4, 9), (1, 0, 0)))
        with self.assertRaises(DeslocamentoInterrompido):
            self.movimento.esperar_destino((20, 4, 9), 0.9, monotonic() + 3)
