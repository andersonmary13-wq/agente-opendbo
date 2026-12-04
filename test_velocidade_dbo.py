"""Testes de temporização e posição da rota sem abrir sessão no servidor."""

from collections import deque
from struct import pack, pack_into
from unittest import TestCase, main
from unittest.mock import patch

from acoes_dbo import (AcoesDBO, AlvoForaDoAlcance, DEST_MOVE, ErroAcao, GU_ATRIBUTOS_AVATAR,
                       GU_STATE, GU_VELOCIDADE, ObjetoDBO, SITTING, STANDING, UG_DEST_MOVE, UG_SIT_DOWN)
from sessao_dbo import Quadro


_HANDLE = 42
_DESTINO = (20.0, 10.0, 0.0)


def _estado(estado, posicao, handle=_HANDLE):
    corpo = bytearray(55)
    pack_into("<IB", corpo, 0, handle, estado)
    pack_into("<fff", corpo, 31, *posicao)
    return Quadro(GU_STATE, bytes(corpo))


def _atributos(velocidade, handle=_HANDLE):
    corpo = bytearray(365)
    pack_into("<IB", corpo, 0, handle, 104)
    corpo[5:18] = b"\xff" * 13
    pack_into("<f", corpo, 96, velocidade)
    return Quadro(GU_ATRIBUTOS_AVATAR, bytes(corpo))


def _velocidade(velocidade, handle=_HANDLE):
    return Quadro(GU_VELOCIDADE, pack("<I5f", handle, 3, velocidade, 7, 13, 21))


class _SessaoSimulada:
    handle = _HANDLE
    posicao = (0.0, 0.0, 0.0)
    mundo_id = mundo_tabela = 1

    def __init__(self, chegada=_DESTINO, *, ack_em=0.10, quadros=()):
        self.instante = 0.0
        self.enviados = []
        self.quadros = deque([(ack_em, _estado(DEST_MOVE, self.posicao)), *quadros])
        self.chegada = chegada

    def relogio(self):
        return self.instante

    def enviar(self, opcode, corpo):
        self.enviados.append((self.instante, opcode, corpo))
        if opcode == UG_SIT_DOWN:
            estado = SITTING if corpo == b"\x01" else STANDING
            self.quadros.appendleft((self.instante + 0.01, _estado(estado, self.chegada)))

    def receber(self, timeout):
        limite = self.instante + timeout
        if self.quadros and self.quadros[0][0] <= limite:
            self.instante, quadro = self.quadros.popleft()
            return quadro
        self.instante = limite
        raise TimeoutError


class TesteVelocidadeDBO(TestCase):
    def test_aceita_bitmap_completo_e_atualizacao_propria_rejeitando_dados_invalidos(self):
        acoes = AcoesDBO(_SessaoSimulada())
        inicial = _atributos(7)
        acoes.observar(inicial)
        self.assertEqual(acoes.velocidade_corrida, 7)
        parcial = bytearray(inicial.corpo)
        parcial[5] &= ~1
        for quadro in (_velocidade(99, handle=77), _atributos(99, handle=77), _velocidade(float("nan")),
                       _velocidade(float("inf")), _velocidade(-1), Quadro(GU_VELOCIDADE, _velocidade(99).corpo[:12]),
                       Quadro(GU_ATRIBUTOS_AVATAR, bytes(parcial))):
            acoes.observar(quadro)
        self.assertEqual(acoes.velocidade_corrida, 7)
        acoes.observar(_velocidade(9))
        self.assertEqual(acoes.velocidade_corrida, 9)
        acoes.observar(_velocidade(0))
        self.assertEqual(acoes.velocidade_corrida, 0)

    def test_agenda_por_distancia_horizontal_e_ainda_espera_posicao_do_servidor(self):
        sessao = _SessaoSimulada((20.0, 9.5, 0.0))
        acoes = AcoesDBO(sessao)
        acoes.observar(_atributos(8))
        with patch("acoes_dbo.monotonic", sessao.relogio):
            chegada = acoes.mover(_DESTINO)
        self.assertEqual(chegada, (20.0, 9.5, 0.0))
        self.assertEqual([op for _, op, _ in sessao.enviados], [UG_DEST_MOVE, UG_SIT_DOWN, UG_SIT_DOWN])
        self.assertAlmostEqual(sessao.enviados[1][0], 0.10 + 20 / 8 + 0.50)

    def test_usa_referencia_antiga_quando_velocidade_nao_foi_observada(self):
        sessao = _SessaoSimulada()
        with patch("acoes_dbo.monotonic", sessao.relogio):
            self.assertEqual(AcoesDBO(sessao).mover(_DESTINO), _DESTINO)
        self.assertAlmostEqual(sessao.enviados[1][0], 0.10 + (20**2 + 10**2)**0.5 / 4 + 0.25)

    def test_queda_da_velocidade_durante_o_trecho_reagenda_a_medicao(self):
        sessao = _SessaoSimulada(quadros=((1.0, _velocidade(4)),))
        acoes = AcoesDBO(sessao)
        acoes.observar(_atributos(8))
        with patch("acoes_dbo.monotonic", sessao.relogio):
            self.assertEqual(acoes.mover(_DESTINO), _DESTINO)
        self.assertAlmostEqual(sessao.enviados[1][0], 0.10 + 20 / 4 + 0.50)

    def test_imobilizacao_ou_timeout_mede_e_rejeita_chegada_fora_da_tolerancia(self):
        for quadros, timeout, stop_em in (
            (((0.8, _velocidade(0)),), 25, 0.8),
            (((0.8, _velocidade(1)),), 1, 1.0),
        ):
            with self.subTest(quadros=quadros):
                sessao = _SessaoSimulada((2.0, 1.0, 0.0), quadros=quadros)
                acoes = AcoesDBO(sessao)
                acoes.observar(_atributos(8))
                with patch("acoes_dbo.monotonic", sessao.relogio):
                    with self.assertRaisesRegex(ErroAcao, "parou a"):
                        acoes.mover(_DESTINO, timeout=timeout)
                self.assertEqual(acoes.posicao, (2.0, 1.0, 0.0))
                self.assertAlmostEqual(sessao.enviados[1][0], stop_em)

    def test_quadro_de_outro_avatar_nao_antecipa_a_medicao(self):
        sessao = _SessaoSimulada(quadros=((0.5, _estado(STANDING, _DESTINO, 77)),
                                         (1.5, _estado(DEST_MOVE, _DESTINO))))
        acoes = AcoesDBO(sessao)
        acoes.observar(_atributos(8))
        with patch("acoes_dbo.monotonic", sessao.relogio):
            self.assertEqual(acoes.mover(_DESTINO), _DESTINO)
        self.assertAlmostEqual(sessao.enviados[1][0], 1.5)

    def test_alvo_fora_de_alcance_emite_erro_especifico_sem_enviar(self):
        sessao = _SessaoSimulada()
        acoes = AcoesDBO(sessao)
        acoes.objetos[14] = ObjetoDBO(14, "mob", 2, (30.0, 0.0, 0.0))
        with self.assertRaises(AlvoForaDoAlcance):
            acoes.selecionar(14)
        with self.assertRaises(ErroAcao) as erro:
            acoes.selecionar(21)
        self.assertNotIsInstance(erro.exception, AlvoForaDoAlcance)
        self.assertEqual(sessao.enviados, [])


if __name__ == "__main__":
    main()
