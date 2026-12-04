from pathlib import Path
from struct import pack, pack_into
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from acoes_dbo import AcaoSemConfirmacao, GU_ATTACK, GU_EXP, GU_SKILL_ACTION, ObjetoDBO
from rotas_nativas import ErroRota
from sessao_dbo import Quadro
from treino_dbo import TreinoDBO


def registro_exp(nivel, acumulada, limite):
    return pack("<III40x", nivel, acumulada, limite)


def registro_monstro(id_, *, nivel=6, ai=1, premio=100, grau=0):
    dados = bytearray(584)
    pack_into("<II", dados, 0, id_, 240)
    dados[60] = 1
    dados[183:185] = bytes((nivel, grau))
    pack_into("<I", dados, 188, ai)
    pack_into("<I", dados, 444, id_ + 10000)
    pack_into("<I", dados, 460, premio)
    return dados


def tabelas_de_habilidade(tabelas):
    habilidade = bytearray(348)
    pack_into("<I", habilidade, 0, 10311)
    habilidade[90] = habilidade[98] = 1
    habilidade[108:112] = bytes((1, 1, 1, 0))
    pack_into("<II2B2x2d", habilidade, 116, 100, 100, 0, 1, 36, 61)
    habilidade[216:218] = b"\xff\xff"
    pack_into("<H", habilidade, 256, 19)
    pack_into("<I", habilidade, 272, 3000)
    pack_into("<f", habilidade, 296, 3)
    pack_into("<I", habilidade, 312, 1000)
    efeito = bytearray(172)
    pack_into("<I", efeito, 0, 100)
    nome = "ACTIVE_DIRECT_DAMAGE".encode("utf-16-le")
    efeito[4:4 + len(nome)] = nome
    pack_into("<I", efeito, 168, 42)
    (tabelas / "Table_Skill_Data.rdf").write_bytes(b"\x01" + habilidade)
    (tabelas / "Table_System_Effect_Data.rdf").write_bytes(b"\x01" + efeito)


def spawn(area, x, z):
    return {"world_id": 1, "map_id": area, "x": x, "y": -50, "z": z}


class TestTreinoDBO(TestCase):
    def setUp(self):
        temporaria = TemporaryDirectory()
        self.addCleanup(temporaria.cleanup)
        tabelas = Path(temporaria.name)
        (tabelas / "table_exp_data.rdf").write_bytes(b"\x01" + registro_exp(6, 13300, 7700)
                                                    + registro_exp(7, 21000, 10120))
        (tabelas / "Table_PC_Data.rdf").write_bytes(b"\x01" + bytes(248))
        (tabelas / "Table_MOB_Data.rdf").write_bytes(b"\x01" + registro_monstro(100)
            + registro_monstro(101, ai=4) + registro_monstro(102, grau=1) + registro_monstro(103, premio=0)
            + registro_monstro(104, premio=120))
        tabelas_de_habilidade(tabelas)
        self.treino = TreinoDBO(tabelas, {100: [spawn(10, 20, 1), spawn(20, 85, 1), spawn(20, 202, 1)],
                                       101: [spawn(10, 10, 1)]})
        self.acoes = SimpleNamespace(nivel=6, handle=42, mundo_tabela=1, mundo_id=1, estado=2,
                                     posicao=(0, -50, 0), objetos={}, ataque=(30, 20), habilidades={10311: 0},
                                     ep=None, modificacao_ep=0.0, modificacao_recarga=0.0, recarga_ate={10311: 0},
                                     velocidade_corrida=7.0, eventos=[], sequencia=55, itens={(6, 0): 660001},
                                     usar_habilidade=Mock(), derrota_confirmada=Mock(return_value=False),
                                     aguardar=Mock(side_effect=lambda predicado, timeout: predicado()),
                                     resposta=Mock(side_effect=self._resposta))
        self.rota = SimpleNamespace(localizar=lambda _, ponto: (10 if ponto[0] < 55 else 20, "Região"),
                                    permite_posicao=Mock(return_value=True), chegar=Mock(side_effect=self._chegar))
        self.motor = SimpleNamespace(acoes=self.acoes, mapa=10, rota=self.rota, permitir_viagem=False,
                                     sessao=SimpleNamespace(exp_inicial=7650, personagem=SimpleNamespace(raca=0, classe=0)),
                                     _perseguir_alvo=Mock(), registrar=Mock())
        self.consumiveis = SimpleNamespace(preparar=Mock(return_value=True), verificar_risco=Mock())

    def _chegar(self, destino, **opcoes):
        self.acoes.posicao = destino

    def _resposta(self, opcode, desde, filtro, **opcoes):
        for seq, quadro in self.acoes.eventos:
            if seq > desde and quadro.opcode == opcode and filtro(quadro.corpo):
                return quadro
        raise AcaoSemConfirmacao(opcode)

    def _exp(self, handle, atual, ganho, base=None, bonus=0):
        self.acoes.sequencia += 1
        quadro = Quadro(GU_EXP, pack("<5I", handle, atual, ganho, ganho if base is None else base, bonus))
        self.acoes.eventos.append((self.acoes.sequencia, quadro))

    def _ataque(self, handle):
        self.acoes.sequencia += 1
        self.acoes.eventos.append((self.acoes.sequencia, Quadro(GU_ATTACK, pack("<II", 42, handle))))

    def _recibo_habilidade(self, alvo, *, alvo_resultado=None):
        dados = bytearray(123)
        pack_into("<IHIIBI", dados, 0, 42, 500, 5, 10311, 255, alvo)
        dados[32] = 1
        pack_into("<I", dados, 33, alvo if alvo_resultado is None else alvo_resultado)
        pack_into("<If", dados, 38, 2, 88.0)
        pack_into("<If", dados, 66, 2, 170.0)
        quadro = Quadro(GU_SKILL_ACTION, bytes(dados))
        self.acoes.sequencia += 1
        self.acoes.eventos.append((self.acoes.sequencia, quadro))
        return quadro

    def _mob(self, handle, id_=100, x=5):
        self.acoes.objetos[handle] = ObjetoDBO(handle, "mob", id_, (x, -50, 1), lp=240, estado=2)

    def _resultado(self, etapa):
        return [chamada.kwargs for chamada in self.motor.registrar.call_args_list if chamada.args[0] == etapa]

    def test_tabela_filtra_agressivos_especiais_e_sem_exp(self):
        self.assertEqual(set(self.treino.monstros), {100, 104})
        self.assertEqual(self.treino.faixas[6], (13300, 7700))
        self.assertEqual(self.treino._faltam(6, 7700, 7), 1)

    def test_treino_sem_politica_ou_sem_lp_interrompe_antes_de_atacar(self):
        self._mob(7)
        self.assertFalse(self.treino.executar(self.motor, 7, consumiveis=None))
        self.consumiveis.preparar.return_value = False
        self.assertFalse(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis))
        self.motor._perseguir_alvo.assert_not_called()
        self.rota.chegar.assert_not_called()

    def test_exp_e_nivel_confirmados_retomam_missoes(self):
        self._mob(7)

        def subir(handle, *, verificar_risco):
            verificar_risco()
            self._ataque(handle)
            self._exp(42, 50, 100, base=90, bonus=10)
            self.acoes.nivel = 7
            return True

        self.motor._perseguir_alvo.side_effect = subir
        self.assertTrue(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis))
        self.motor._perseguir_alvo.assert_called_once_with(7, verificar_risco=self.consumiveis.verificar_risco)
        self.assertEqual(self._resultado("EXP confirmada após abate")[0]["ganho"], 100)
        self.assertEqual(self._resultado("EXP confirmada após abate")[0]["exp_atual"], 50)
        self.assertEqual(self._resultado("treino de EXP iniciado")[0]["tipo_ataque_normal"], "físico")
        self.assertFalse(self._resultado("treino de EXP iniciado")[0]["habilidades_na_estimativa"])
        self.assertEqual(self._resultado("nível de treino confirmado")[0]["nivel"], 7)

    def test_exp_antiga_ou_de_outra_ficha_nao_confirma_derrota(self):
        self._mob(7)
        self._exp(42, 7680, 30)

        def xp_alheia(handle, **kwargs):
            self._exp(42, 7690, 10)  # Notificação durante a aproximação, antes do ataque.
            self._ataque(handle)
            self._exp(101, 1, 50)
            return True

        self.motor._perseguir_alvo.side_effect = xp_alheia
        self.assertFalse(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis, limite_abates=1))
        self.assertEqual(len(self._resultado("derrota observada sem ganho de EXP verificável")), 1)
        self.assertFalse(self._resultado("EXP confirmada após abate"))

    def test_setores_e_alvos_foraneos_exigem_opcao_de_viagem(self):
        self._mob(7, x=85)
        self.assertFalse(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis))
        self.motor._perseguir_alvo.assert_not_called()
        self.assertEqual([chamada.args[0][0] for chamada in self.rota.chegar.call_args_list], [20])

    def test_recalcula_setor_se_primeira_rota_falhar(self):
        self.motor.permitir_viagem = True
        self.rota.chegar.side_effect = [ErroRota("ponte sem rota confirmada"), None, None]
        self.assertFalse(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis))
        self.assertEqual({chamada.args[0][0] for chamada in self.rota.chegar.call_args_list}, {20, 85, 202})
        self.assertTrue(self._resultado("setor de treino inacessível nesta tentativa"))

    def test_criterio_usa_ganho_e_nao_confunde_limite_com_nivel_alcancado(self):
        self._mob(7)

        def atingir_exatamente_limite(handle, **kwargs):
            self._ataque(handle)
            self._exp(42, 7700, 50)
            return True

        self.motor._perseguir_alvo.side_effect = atingir_exatamente_limite
        self.assertFalse(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis, limite_abates=1))
        self.assertEqual(self._resultado("EXP confirmada após abate")[0]["exp_faltante"], 1)

    def test_apos_duas_falhas_no_setor_escolhe_regiao_real_alternativa(self):
        self._mob(7, x=5)
        self._mob(8, x=6)
        self._mob(9, x=7)
        self.motor.permitir_viagem = True

        def chegar_alternativa(destino, **opcoes):
            self._chegar(destino, **opcoes)
            self._mob(15, id_=104, x=86)

        def experimentar(handle, **opcoes):
            if handle != 15:
                return False
            self._ataque(handle)
            self._exp(42, 1050, 1100)
            self.acoes.nivel = 7
            return True

        self.rota.chegar.side_effect = chegar_alternativa
        self.motor._perseguir_alvo.side_effect = experimentar
        self.assertTrue(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis))
        self.assertEqual([chamada.args[0] for chamada in self.motor._perseguir_alvo.call_args_list], [7, 8, 15])
        self.assertEqual(self.rota.chegar.call_args.args[0][0], 85)
        self.assertTrue(self._resultado("setor de treino adiado"))

    def test_compara_exp_catalogo_calibrada_com_observacao_da_sessao(self):
        mesmo_ponto = self.acoes.posicao
        observacoes = {(100, 6): (1, 1100, 16.0)}
        antigo = self.treino._avaliar(self.treino.monstros[100], mesmo_ponto, 1, self.acoes, observacoes, 0, 11)
        competidor = self.treino._avaliar(self.treino.monstros[104], mesmo_ponto, 1, self.acoes,
                                          observacoes, 0, 11)
        self.assertGreater(competidor, antigo)

    def test_exige_continuidade_entre_nivel_exp_e_ganho(self):
        self._mob(7)
        self.acoes.exp_atual = 7660

        def exp_incoerente(handle, **opcoes):
            self._ataque(handle)
            self._exp(42, 900000, 1)
            return True

        self.motor._perseguir_alvo.side_effect = exp_incoerente
        self.assertFalse(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis))
        self.assertEqual(self._resultado("treino de EXP pendente")[0]["exp_anterior"], 7660)
        self.assertFalse(self._resultado("EXP confirmada após abate"))

    def test_habilidade_conhecida_exige_ep_e_recarga_efetivos(self):
        criatura = self.treino.monstros[100]
        self.acoes.modificacao_ep = 10.0
        self.acoes.modificacao_recarga = 20.0
        self.acoes.ep = 19
        _, sem_energia = self.treino._plano_de_combate(criatura, self.acoes, 0)
        self.assertIsNone(sem_energia)
        self.acoes.ep = 20
        _, pronta = self.treino._plano_de_combate(criatura, self.acoes, 0)
        habilidade, dano, custo, recarga = pronta
        self.assertEqual((habilidade.id, custo, recarga), (10311, 20, 3.6))
        self.assertAlmostEqual(dano, 84.3)
        self.acoes.recarga_ate[10311] = float("inf")
        self.assertIsNone(self.treino._plano_de_combate(criatura, self.acoes, 0)[1])

    def test_derrota_usando_skill_exige_recibo_nativo_e_exp_posterior(self):
        self._mob(7, x=2)
        self.acoes.ep = 100
        self.acoes.derrota_confirmada.return_value = True

        def habilidade(id_, alvo, **opcoes):
            quadro = self._recibo_habilidade(alvo)
            self._exp(42, 50, 100)
            self.acoes.nivel = 7
            return quadro

        self.acoes.usar_habilidade.side_effect = habilidade
        self.motor._perseguir_alvo.side_effect = lambda handle, antes_de_atacar, **_: antes_de_atacar(handle)
        self.assertTrue(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis))
        self.acoes.usar_habilidade.assert_called_once_with(10311, 7, timeout=4,
                                                          verificar_risco=self.consumiveis.verificar_risco)
        self.assertEqual(self._resultado("habilidade confirmada pelo servidor")[0]["dano_informado"], 258)
        self.assertEqual(self._resultado("EXP confirmada após abate")[0]["habilidade_confirmada"], 10311)
        self.assertFalse(self.treino._opcoes_habilidade(self.acoes))

    def test_recibo_da_habilidade_para_outro_alvo_nao_confirma_exp(self):
        self._mob(7, x=2)
        self.acoes.ep = 100
        self.acoes.usar_habilidade.side_effect = lambda _, alvo, **kw: self._recibo_habilidade(alvo, alvo_resultado=10)
        self.motor._perseguir_alvo.side_effect = lambda handle, antes_de_atacar, **_: antes_de_atacar(handle)
        self.assertFalse(self.treino.executar(self.motor, 7, consumiveis=self.consumiveis))
        self.assertTrue(self._resultado("treino de EXP pendente"))
        self.assertFalse(self._resultado("habilidade confirmada pelo servidor"))
        self.assertFalse(self._resultado("EXP confirmada após abate"))
