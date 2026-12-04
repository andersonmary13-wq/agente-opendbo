"""Controle do diário sem autenticação, com quadros sintéticos do protocolo x64."""

from struct import pack, pack_into
import unittest

from diario_dbo import DiarioDBO, ErroDiario
from Missoes.missoes import ler_trigger
from sessao_dbo import Quadro


_ROTEIRO = b"""
CNtlTSTrigger {
  tid = 1924; rq = 0;
  CNtlTSGroup {
    gid = 0;
    CDboTSContStart { cid = 0; yeslnk = 1; nolnk = 253; }
    CDboTSContProposal { cid = 1; oklnk = 2; cancellnk = 253; }
    CDboTSContGAct {
      cid = 2; nextlnk = 3; elnk = 255;
      CDboTSActSToCEvt { taid = 3; etype = 0; eitype = 0; }
    }
    CDboTSContGCond { cid = 3; yeslnk = 100; nolnk = 255; }
    CDboTSContReward { cid = 100; nextlnk = 101; canclnk = 255; }
    CDboTSContGAct { cid = 101; nextlnk = 254; elnk = 255; }
    CDboTSContEnd { cid = 253; type = 0; }
    CDboTSContEnd { cid = 254; type = 1; }
  }
}
"""
_ATIVAS = 2551


def _historico(*ids):
    corpo = bytearray(1750)
    for id_ in ids:
        corpo[id_ // 8] |= 1 << (id_ % 8)
    return Quadro(5010, bytes(corpo))


def _entrada_em_recompensa():
    # GU_AVATAR_QUEST_PROGRESS_INFO contém a contagem e 30 registros de 85 bytes.
    corpo = bytearray(_ATIVAS)
    corpo[0] = 1
    # sPROGRESS_QUEST_INFO v0: versão, missão, slot, estado, passo atual e anterior.
    pack_into("<BHBHBB", corpo, 1, 0, 1924, 0, 0, 100, 3)
    # Quatro timers e oito posições de memória ausentes, como na inicialização nativa.
    for posicao in range(9, 33, 6):
        pack_into("<BBI", corpo, posicao, 255, 255, 0xFFFFFFFF)
    pack_into("<8I", corpo, 33, *([0xFFFFFFFF] * 8))
    # sSTOC_EVT_DB_DATA: passo, ação e quatro contadores de progresso.
    pack_into("<BB4I", corpo, 65, 2, 3, 3, 0, 0, 0)
    # Grupo e identificadores da ação informativa, ausentes neste cenário.
    pack_into("<3B", corpo, 83, 255, 255, 255)
    return Quadro(5011, bytes(corpo))


def _passo(atual, proximo, resultado=0, id_=1924, tipo=0):
    return Quadro(5187, pack("<BHHBBI", tipo, resultado, id_, atual, proximo, 0))


def _contador(valor, *, id_=1924, tc=2, acao=3, tipo=0, slot=0):
    return Quadro(5169, pack("<HBBBBi", id_, tc, acao, tipo, slot, valor))


class TesteDiarioDBO(unittest.TestCase):
    def setUp(self):
        self.diario = DiarioDBO()
        self.diario.registrar_roteiro(ler_trigger(_ROTEIRO))

    def test_bitmap_e_relog_em_recompensa_com_pacote_sintetico(self):
        self.assertFalse(self.diario.snapshot()["conhecidas"])
        self.diario.observar(_historico(1923, 13999))
        self.assertTrue(self.diario.snapshot()["entregues_conhecidas"])
        self.assertFalse(self.diario.snapshot()["ativas_conhecidas"])
        self.diario.observar(_entrada_em_recompensa())
        snapshot = self.diario.snapshot()
        self.assertTrue(snapshot["conhecidas"])
        self.assertEqual(snapshot["entregues_no_login"], [1923, 13999])
        row, = snapshot["ativas"]
        self.assertEqual((row["id"], row["container_id"], row["container_anterior"]), (1924, 100, 3))
        self.assertEqual((row["event_container"], row["event_action"], row["event_values"]), (2, 3, [3, 0, 0, 0]))
        self.assertEqual(row["estado"], "pronta")

    def test_recompensa_e_final_de_grafo_sao_confirmacoes_distintas(self):
        self.diario.observar(_historico(1923))
        self.diario.observar(_entrada_em_recompensa())
        for quadro in (_passo(100, 254), _passo(254, 255), _passo(100, 101, 4), _passo(100, 101, tipo=1)):
            self.diario.observar(quadro)
        self.assertEqual(self.diario.snapshot()["ativas"][0]["container_id"], 100)
        self.diario.observar(_passo(100, 101))
        self.assertEqual(self.diario.snapshot()["entregues"], [1923])
        self.diario.observar(_passo(101, 254))
        self.diario.observar(_passo(254, 255, 4))
        self.assertEqual(self.diario.snapshot()["entregues"], [1923])
        self.diario.observar(_passo(254, 255))
        self.assertEqual(self.diario.snapshot()["entregues"], [1923, 1924])
        self.assertEqual(self.diario.snapshot()["entregues_no_login"], [1923])
        self.assertEqual(self.diario.snapshot()["ativas"], [])

    def test_proposta_recusada_nao_e_aceite_e_caminho_correto_e_aceite(self):
        self.diario.observar(_passo(0, 1))
        self.assertEqual(self.diario.snapshot()["provisorias"][0]["container_id"], 1)
        self.diario.observar(_passo(1, 253))
        self.diario.observar(_passo(253, 255))
        self.assertEqual(self.diario.snapshot()["encerradas"], {1924: "cancelada"})
        self.assertEqual(self.diario.snapshot()["entregues"], [])
        self.diario.observar(_passo(0, 1))
        self.diario.observar(_passo(1, 2))
        self.assertTrue(self.diario.snapshot()["ativas"][0]["aceita"])

    def test_contador_absoluto_exige_a_mesma_quest_acao_e_slot(self):
        for quadro in (_passo(0, 1), _passo(1, 2), Quadro(5167, pack("<HBB", 1924, 2, 3)), _passo(2, 3)):
            self.diario.observar(quadro)
        self.assertEqual(self.diario.snapshot()["ativas"][0]["event_values"], [0, 0, 0, None])
        for quadro in (_contador(1), _contador(2, id_=1925), _contador(2, tc=3), _contador(2, acao=4),
                       _contador(2, slot=3), _contador(1), _contador(2), _contador(3, tipo=1), _contador(-3)):
            self.diario.observar(quadro)
        self.assertEqual(self.diario.snapshot()["ativas"][0]["event_values"], [2, 0, 0, None])
        self.diario.observar(Quadro(5168, pack("<HBB", 1924, 2, 3)))
        self.diario.observar(_contador(3))
        row = self.diario.snapshot()["ativas"][0]
        self.assertFalse(row["event_active"])
        self.assertEqual(row["event_values"][0], 2)
        self.diario.observar(Quadro(5167, pack("<HBB", 1924, 2, 3)))
        self.assertEqual(self.diario.snapshot()["ativas"][0]["event_values"], [0, 0, 0, None])

    def test_visita_le_o_booleano_do_union(self):
        diario = DiarioDBO()
        diario.observar(_entrada_em_recompensa())
        corpo = pack("<HBBBB", 1924, 2, 3, 6, 0) + b"\x01\xff\xff\xff"
        diario.observar(Quadro(5169, corpo))
        self.assertEqual(diario.snapshot()["ativas"][0]["event_values"][0], 1)

    def test_flags_falha_abandono_e_reset(self):
        self.diario.observar(_historico(1923, 1925))
        self.diario.observar(_entrada_em_recompensa())
        for operacao, estado in ((0, "falhou"), (1, "pronta")):
            self.diario.observar(Quadro(5189, pack("<BHBHI", 0, 1924, operacao, 2, 0)))
            self.assertEqual(self.diario.snapshot()["ativas"][0]["estado"], estado)
        self.diario.observar(Quadro(5170, pack("<HH", 1924, 4)))
        self.assertEqual(len(self.diario.snapshot()["ativas"]), 1)
        self.diario.observar(Quadro(5170, pack("<HH", 1924, 0)))
        self.assertEqual(self.diario.snapshot()["encerradas"], {1924: "abandonada"})
        self.diario.observar(Quadro(5172, pack("<HH", 1923, 1925)))
        self.assertEqual(self.diario.snapshot()["entregues"], [1925])
        self.assertEqual(self.diario.snapshot()["encerradas"], {})

    def test_observacoes_incompletas_nao_apagam_um_diario_valido(self):
        self.diario.observar(_entrada_em_recompensa())
        antes = self.diario.snapshot()
        self.assertFalse(self.diario.observar(Quadro(5190, b"")))
        progresso = bytearray(_ATIVAS)
        progresso[0] = 1
        pack_into("<BHBHBB", progresso, 1, 1, 1924, 0, 0, 100, 3)
        for quadro in (Quadro(5010, b""), Quadro(5011, b"\0"), Quadro(5011, bytes(progresso)), Quadro(5187, b"\0")):
            with self.assertRaises(ErroDiario):
                self.diario.observar(quadro)
        self.assertEqual(self.diario.snapshot(), antes)

    def test_notificacao_forcada_altera_marca_sem_inventar_fim_da_execucao(self):
        self.diario.observar(_entrada_em_recompensa())
        self.diario.observar(Quadro(5174, pack("<HB", 1924, 1)))
        self.assertIn(1924, self.diario.snapshot()["entregues"])
        self.assertEqual(self.diario.snapshot()["entregues_no_login"], [])
        self.assertEqual(self.diario.snapshot()["ativas"][0]["container_id"], 100)
        self.diario.observar(Quadro(5174, pack("<HB", 1924, 0)))
        self.assertNotIn(1924, self.diario.snapshot()["entregues"])

    def test_destino_ausente_do_grafo_esta_sinalizado_sem_trocar_cursor(self):
        self.diario.observar(_entrada_em_recompensa())
        self.diario.observar(_passo(100, 197))
        self.diario.observar(_passo(100, 101, id_=1925))
        snapshot = self.diario.snapshot()
        self.assertEqual(snapshot["ativas"][0]["container_id"], 100)
        self.assertIs(snapshot["ultimos_passos"][1924]["destino_conhecido"], False)
        self.assertIsNone(snapshot["ultimos_passos"][1925]["destino_conhecido"])


if __name__ == "__main__":
    unittest.main()
