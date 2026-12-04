import struct
import unittest
from collections import deque
from types import SimpleNamespace

from acoes_dbo import GU_STATE, GU_WORLD, ErroAcao
from provar_tutorial import GU_TELEPORTE, MUNDO_TUTORIAL, ProvaTutorial, UG_PEDIR_TELEPORTE
from sessao_dbo import (ErroSessao, GU_ENTER_WORLD_COMPLETE, Quadro, UG_CHAR_READY,
                       UG_CHAR_READY_TO_SPAWN, UG_ENTER_WORLD, UG_LOADING_COMPLETE_NFY)


PARTIDA = (4975.625, -48.875, 4012.625)
HANDLE = 1234


class SessaoDeTeste:
    def __init__(self, mensagens):
        self.handle = HANDLE
        self.posicao = (0, 0, 0)
        self.mundo_tabela = MUNDO_TUTORIAL
        self.mundo_id = 100
        self.mensagens = deque(mensagens)
        self.envios = []

    def receber(self, *, timeout):
        if self.mensagens:
            return self.mensagens.popleft()
        raise TimeoutError

    def enviar(self, opcode, corpo=b""):
        self.envios.append((opcode, corpo))


def despawn(handle, tipo=0):
    corpo = bytearray(57)
    struct.pack_into("<IB", corpo, 0, handle, 1)
    corpo[56] = tipo
    return Quadro(GU_STATE, bytes(corpo))


def teleporte(destino=PARTIDA):
    corpo = bytearray(40)
    struct.pack_into("<Hfff", corpo, 0, 500, *destino)
    struct.pack_into("<II", corpo, 32, 1, 1)
    return Quadro(GU_TELEPORTE, bytes(corpo))


def mundo():
    return Quadro(GU_WORLD, struct.pack("<6fII", *PARTIDA, 0, 0, 1, 1, 1))


class SaidaNativaTest(unittest.TestCase):
    def prova(self, *mensagens):
        sessao = SessaoDeTeste(mensagens)
        origem = dict(zip(("x", "y", "z"), PARTIDA))
        roteiro = SimpleNamespace(kits={(0, 0): {"local_exterior": origem}})
        prova = ProvaTutorial(sessao, roteiro, lambda *args, **campos: None)
        prova.antes_da_saida = 0
        return prova

    def test_termino_do_tutorial_exige_teleporte_e_entrada_confirmada(self):
        prova = self.prova(despawn(HANDLE), teleporte(), mundo(),
                           Quadro(GU_ENTER_WORLD_COMPLETE, b""))
        prova.sair_pelo_roteiro()
        self.assertEqual(prova.acoes.posicao, PARTIDA)
        self.assertEqual(prova.sessao.envios, [(UG_PEDIR_TELEPORTE, b""), (UG_ENTER_WORLD, b""),
                                              (UG_LOADING_COMPLETE_NFY, b""), (UG_CHAR_READY_TO_SPAWN, b""),
                                              (UG_CHAR_READY, b"\x00")])

    def test_estado_velho_de_outro_avatar_ou_de_outro_tipo_nao_dispara_teleporte(self):
        prova = self.prova(despawn(HANDLE + 1), despawn(HANDLE, tipo=5))
        prova.acoes.observar(despawn(HANDLE))
        prova.antes_da_saida = prova.acoes.sequencia
        with self.assertRaises(ErroAcao):
            prova.sair_pelo_roteiro()
        self.assertEqual(prova.sessao.envios, [])

    def test_destino_invalido_nao_dispara_entrada(self):
        prova = self.prova(despawn(HANDLE), teleporte((float("nan"), 0, 0)))
        with self.assertRaises(ErroSessao):
            prova.sair_pelo_roteiro()
        self.assertEqual(prova.sessao.envios, [(UG_PEDIR_TELEPORTE, b"")])
