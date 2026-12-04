import copy
import tempfile
import unittest
from pathlib import Path

from agente import Acao, Agente, PADRAO
from navegacao import Area, Memoria, caminho
from ponte import Estado, agora_ms


class ClienteSimulado:
    def __init__(self):
        self.data = {"schema": 1, "session": "local", "timestamp_ms": agora_ms(),
                     "world_id": 7, "world_table_id": 1, "map_id": 200101011, "focused": True,
                     "character": {"id": 17, "name": "Fighter", "lp": 400, "ep": 200, "zeni": 500,
                                   "lp_max": 400, "ep_max": 200, "x": 0, "z": 0}}
        self.comandos = []

    def ler(self):
        self.data["timestamp_ms"] = agora_ms()
        return Estado(copy.deepcopy(self.data))

    def enviar(self, estado, acao, *args):
        self.comandos.append((acao, *args))
        return len(self.comandos)


class ControladorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.pc = ClienteSimulado()
        self.raiz = Path(self.tmp.name)
        self.agente = Agente(self.pc, self.raiz)

    def tearDown(self):
        self.agente.fechar()
        self.tmp.cleanup()

    def test_perde_foco_e_so_retorna_se_solicitado(self):
        self.assertTrue(self.agente.iniciar(PADRAO, teste=(12, 0)))
        self.agente.atualizar()
        self.assertEqual(self.pc.comandos[-1][0], "move")
        self.pc.data["focused"] = False
        self.agente.atualizar()
        self.assertEqual(self.pc.comandos[-1], ("stop",))
        self.pc.data["focused"] = True
        self.agente.atualizar()
        self.assertEqual(self.agente.fase, "pausado")
        self.assertTrue(self.agente.retomar())
        self.agente.atualizar()
        self.assertEqual(self.pc.comandos[-1][0], "move")

    def test_destino_fora_do_raio_recusado_antes_do_movimento(self):
        self.assertFalse(self.agente.iniciar(PADRAO, teste=(90, 0)))
        self.assertEqual(self.pc.comandos, [])

    def test_aceite_repetivel_depende_de_avanco_do_diario(self):
        self.agente.acao = Acao(8, "dialog_confirm", (1, 42), "", 0,
                              {"quest_id": 42, "tipo": "aceitar_missao", "entregue_antes": True})
        self.pc.data["completed_quests"] = [42]
        self.assertFalse(42 in self.agente.entregues_sessao)
        self.agente._acompanhar_acao(self.pc.ler())
        self.assertFalse(42 in self.agente.entregues_sessao)

    def test_transacao_de_outro_personagem_nao_libera_acao(self):
        self.agente.resolver = {"acao": "shop_buy", "seq": 17, "sessao": "outra", "personagem": 19}
        self.pc.data["transaction"] = {"seq": 17, "status": "confirmed", "gastos": 200}
        self.assertFalse(self.agente._conciliar(self.pc.ler()))
        self.assertEqual(self.agente.estatisticas["gastos"], 0)
        self.assertEqual(self.pc.comandos, [])

    def test_reinicio_replaneja_aresta_bloqueada_e_passagem_atualiza(self):
        area = Area((0, 0), 25)
        bd = self.raiz / "memoria-teste.sqlite3"
        memoria = Memoria(bd)
        for _ in range(2):
            memoria.registrar("v", "area", "pe", (0, 0), (5, 0), False, "colisao_geometrica")
        memoria.close()
        atual = Memoria(bd)
        try:
            rota = caminho(area, (0, 0), (20, 0), atual.custo("v", "area", "pe"))
            self.assertTrue(rota)
            self.assertNotEqual(rota[0], (5, 0))
            self.assertTrue(all(area.contem(p) for p in rota))
            atual.registrar("v", "area", "pe", (0, 0), (5, 0), True, "chegada_observada")
            self.assertEqual(caminho(area, (0, 0), (20, 0), atual.custo("v", "area", "pe"))[0], (5, 0))
        finally:
            atual.close()


if __name__ == "__main__":
    unittest.main()
