from pathlib import Path
from struct import pack
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from acoes_dbo import AcoesDBO, ErroAcao, GU_ATRIBUTOS_AVATAR, GU_ITEM_INFO, ObjetoDBO
from Missoes.missoes import No, escolher_proxima
from missoes_nativas import MissaoPendente, MotorMissoes
from recompensas_dbo import EscolhaDePremio, ItemDePremio, RecompensasDbo
from rodar_missoes import Observacao
from sessao_dbo import Quadro


class TestePedraEVisor(TestCase):
    def montar_acoes(self, vinculo):
        sessao = SimpleNamespace(handle=7, posicao=(100.0, 0.0, 100.0),
                                 mundo_tabela=1, mundo_id=1, ponto_retorno=vinculo, enviar=Mock())
        return AcoesDBO(sessao), sessao

    def test_reconcilia_vinculo_da_ficha_dentro_do_alcance(self):
        acoes, sessao = self.montar_acoes((1, 1, 6))
        with self.assertRaises(ErroAcao):
            acoes.registrar_pedra(6, (110, 0, 100))
        self.assertEqual(acoes.registrar_pedra(6, (101, 0, 100)), "vínculo confirmado na ficha")
        sessao.enviar.assert_not_called()

    def test_confirma_novo_vinculo_com_resposta_5058(self):
        acoes, sessao = self.montar_acoes((1, 1, 5))
        resposta = Quadro(5058, pack("<HBII", 500, 1, 1, 6))
        with patch.object(acoes, "resposta", return_value=resposta) as receber:
            self.assertEqual(acoes.registrar_pedra(6, (101, 0, 100)), "registro confirmado pelo servidor")
        sessao.enviar.assert_called_once_with(4016, pack("<I", 6))
        opcode, sequencia, corresponde = receber.call_args.args
        self.assertEqual((opcode, sequencia), (5058, 0))
        self.assertFalse(corresponde(pack("<HBII", 500, 1, 1, 5)))
        self.assertEqual(sessao.ponto_retorno, (1, 1, 6))

    def test_bolsa_descarta_dados_de_item_truncados(self):
        acoes, _ = self.montar_acoes(None)
        bolsa = b"\x00\x01" + pack("<4xIBB114x", 6003020, 1, 4)
        for incompleto in (b"\x00", bolsa[:-1]):
            acoes.observar(Quadro(GU_ITEM_INFO, incompleto))
        self.assertFalse(acoes.itens)
        acoes.observar(Quadro(GU_ITEM_INFO, bolsa))
        self.assertEqual(acoes.itens, {(1, 4): 6003020})

    def test_ataque_do_proprio_avatar_exige_mapa_completo_de_atributos(self):
        acoes, _ = self.montar_acoes(None)
        valores = pack("<IB", 7, 104) + b"\xff" * 13 + pack("<46xH2xH295x", 77, 63)
        acoes.observar(Quadro(GU_ATRIBUTOS_AVATAR, valores[:5] + b"\x00" + valores[6:]))
        self.assertIsNone(acoes.ataque)
        acoes.observar(Quadro(GU_ATRIBUTOS_AVATAR, pack("<I", 8) + valores[4:]))
        self.assertIsNone(acoes.ataque)
        acoes.observar(Quadro(GU_ATRIBUTOS_AVATAR, valores))
        self.assertEqual(acoes.ataque, (77, 63))

    def test_visor_volta_a_publicar_depois_de_falha_de_compartilhamento(self):
        visor = Observacao(Path("estado.json"), lambda *args: (42, "Kokkara Village"))
        acoes, sessao = self.montar_acoes(None)
        sessao.personagem = SimpleNamespace(nome="AgenteTeste2")
        motor = SimpleNamespace(acoes=acoes, sessao=sessao, missao=189, nome="Popo Stone",
                                diario=SimpleNamespace(snapshot=lambda: {"ativas": []}))
        with patch("rodar_missoes.substituir", side_effect=[PermissionError("arquivo aberto"), None]) as salvar:
            visor.atualizar(motor, forcar=True)
            self.assertEqual(visor.falhas_de_publicacao, 1)
            visor.atualizar(forcar=True)
            self.assertEqual(visor.falhas_de_publicacao, 0)
        self.assertEqual(salvar.call_count, 2)


class TesteDestinoDoNpc(TestCase):
    def test_npc_visivel_evita_ir_ate_a_aparicao_do_catalogo(self):
        motor = MotorMissoes.__new__(MotorMissoes)
        motor.missao = 17
        motor.permitir_viagem = False
        motor.mapa = None
        motor.registrar = Mock()
        aparicao = {"world_id": 1, "x": 90, "y": 0, "z": 0}
        motor._entrada_catalogo = lambda _: {"npc_inicio": [{"id": 2801101, "posicoes": [aparicao]}]}
        npc = ObjetoDBO(12, "npc", 2801101, (8, 0, 0))
        outro = ObjetoDBO(13, "npc", 2413101, (1, 0, 0))
        motor.acoes = SimpleNamespace(posicao=(0, 0, 0), mundo_tabela=1, objetos={13: outro}, selecionar=Mock())

        def observar(condicao, *, timeout):
            motor.acoes.objetos[12] = npc
            return condicao()

        motor.acoes.aguardar = observar
        def aproximar(posicao, _id_npc):
            motor.acoes.posicao = (posicao[0] - 2.55, *posicao[1:])

        motor.rota = SimpleNamespace(aproximar_npc=Mock(side_effect=aproximar),
                                     esta_ao_lado_do_npc=lambda p, _: abs(p[0] - motor.acoes.posicao[0]) <= 3)
        passo = No("CDboTSContStart", filhos=[No("CDboTSClickNPC", {"npcidx": "2801101;"})])
        self.assertIs(motor._npc(passo), npc)
        motor.rota.aproximar_npc.assert_called_once_with((8, 0, 0), 2801101)
        motor.acoes.selecionar.assert_called_once_with(npc)


class TestePerseguicao(TestCase):
    def test_alvo_que_sai_da_area_nao_recebe_ataque_nem_nova_aproximacao(self):
        motor = MotorMissoes.__new__(MotorMissoes)
        motor.registrar = Mock()
        inicial = ObjetoDBO(12, "mob", 1411101, (8, 0, 0))
        distante = ObjetoDBO(12, "mob", 1411101, (50, 0, 0))
        motor.acoes = SimpleNamespace(posicao=(0, 0, 0), objetos={12: inicial}, atacar=Mock())

        def andar(*args, **kwargs):
            motor.acoes.objetos[12] = distante

        motor.rota = SimpleNamespace(chegar=Mock(side_effect=andar), permite_posicao=lambda ponto: True)
        self.assertFalse(motor._perseguir_alvo(12, pode_perseguir=lambda alvo: alvo.posicao[0] < 30))
        motor.rota.chegar.assert_called_once()
        motor.acoes.atacar.assert_not_called()


class TesteGatilhosDeItemVazios(TestCase):
    def test_quest_item_vazio_em_condicao_e_acao(self):
        motor = MotorMissoes.__new__(MotorMissoes)
        condicao = No("CDboTSCheckQItem", {"ct": 1, "icnt": 0, "iidx": -1})
        acao = No("CDboTSActQItem", {"type": 1})
        etapa = No("CDboTSContGCond", {"cid": 102, "yeslnk": 103}, [condicao])
        remover = No("CDboTSContGAct", {"cid": 103, "nextlnk": 254}, [acao])
        self.assertEqual(motor._transicao(etapa, None)[:2], (103, 255))
        self.assertEqual(motor._transicao(remover, None)[:2], (254, 255))
        condicao.props["iidx"] = 123
        with self.assertRaises(MissaoPendente):
            motor._transicao(etapa, None)
        acao.props["iidx0"] = 123
        with self.assertRaises(MissaoPendente):
            motor._transicao(remover, None)

    def test_ordem_por_nivel_antes_do_estado_e_depois_por_distancia(self):
        def linha(id_, nivel, distancia, estado):
            return {"id": id_, "condicoes": [{"tipo": "CDboTSCheckLvl", "minlvl": nivel}], "estado": estado,
                    "distancia": distancia, "proxima_acao": {"tipo": "consultar_npc"}}

        missoes = [linha(17, 3, 0, "pronta"), linha(5, 2, 30, "disponivel"), linha(6, 2, 8, "disponivel")]
        self.assertEqual(escolher_proxima(missoes, {"nivel": 3}, por_nivel=True)["id"], 6)

    def test_recompensa_escolhida_preserva_os_indices_das_tabelas(self):
        premios = RecompensasDbo.__new__(RecompensasDbo)
        premios.itens = {660001: ItemDePremio(0x6B, (0, 0, 1), 3, 255, 27, 20),
                         665001: ItemDePremio(0x6B, (0, 0, 1), 3, 255, 20, 27)}
        premios.opcoes = {1102: [(0, 660001, 1), (1, 665001, 1)]}
        premio = {"opcoes": [{"tipo": 11, "id": 1102, "slot": 2}]}
        self.assertEqual(premios.escolher(premio, 0), (None, (660001, 665001)))
        escolhida, _ = premios.escolher(premio, 0, preferido=665001)
        self.assertEqual(escolhida.parametros(), (0xFFFFFFFF, 0xFFFFFFFF, 1, 0xFFFFFFFF))
        self.assertIsNone(premios.escolher(premio, 0, preferido=42)[0])
        self.assertEqual(premios.escolher(premio, 0, nivel=6)[0].item, 660001)
        self.assertEqual(premios.escolher(premio, 1, nivel=6)[0].item, 665001)
        self.assertIsNone(premios.escolher(premio, 2, nivel=6)[0])
        self.assertEqual(premios.escolher(premio, 3, nivel=6, ataque=(60, 80))[0].item, 665001)
        self.assertIsNone(premios.escolher(premio, 0, nivel=2)[0])

    def test_recompensa_nao_compara_sentinelas_de_consumiveis_nem_escolhe_arma_acima_do_nivel(self):
        premios = RecompensasDbo.__new__(RecompensasDbo)
        premios.itens = {
            18031: ItemDePremio(0xFFFFFFFF, (79, 255, 0), 0, 255, 0xFFFF, 0xFFFF),
            18041: ItemDePremio(0xFFFFFFFF, (79, 255, 0), 0, 255, 0xFFFF, 0xFFFF),
            661004: ItemDePremio(0x6B, (0, 0, 1), 7, 255, 36, 30),
        }
        premios.opcoes = {12: [(0, 18031, 5), (1, 18041, 5)], 13: [(0, 661004, 1)]}
        consumiveis = {"opcoes": [{"tipo": 11, "id": 12, "slot": 0}]}
        arma = {"opcoes": [{"tipo": 11, "id": 13, "slot": 0}]}
        self.assertIsNone(premios.escolher(consumiveis, 0, nivel=5)[0])
        self.assertEqual(premios.escolher(consumiveis, 0, 18031, nivel=5)[0].item, 18031)
        self.assertIsNone(premios.escolher(arma, 0, nivel=5)[0])
        self.assertEqual(premios.escolher(arma, 0, nivel=7)[0].item, 661004)

    def test_recibo_de_recompensa_exige_corpo_completo_e_item_da_ficha(self):
        motor = MotorMissoes.__new__(MotorMissoes)
        motor.acoes = SimpleNamespace(handle=7, resposta=Mock())
        motor.sessao = SimpleNamespace(personagem=SimpleNamespace(id=700002))
        motor.registrar = Mock()

        motor._confirmar_recompensa(11, 40, {}, EscolhaDePremio(0, 1, 665001, 1))

        opcode, desde, corresponde = motor.acoes.resposta.call_args.args
        self.assertEqual((opcode, desde), (5103, 40))
        correto = pack("<12xII2xB114x", 665001, 700002, 1)
        self.assertTrue(corresponde(correto))
        self.assertFalse(corresponde(correto[:23]))
        self.assertFalse(corresponde(pack("<12xII2xB114x", 665001, 900023, 1)))
        motor.registrar.assert_called_once_with("recompensa recebida", missao=11, item=665001, quantidade=1)


class TesteDialogoDeMascote(TestCase):
    def montar_motor(self):
        motor = MotorMissoes.__new__(MotorMissoes)
        motor.missao = 2001
        motor.acoes = SimpleNamespace(mundo_tabela=1, posicao=(4, 1, 4))
        motor.rota = SimpleNamespace(localizar=lambda *_: (8, "Kokkara Village"),
                                     portais=SimpleNamespace(zeni=543))
        perto = {"world_id": 1, "map_id": 8, "x": 6.0, "y": 1.0, "z": 4.0}
        fora = {**perto, "map_id": 9}
        motor.maquinas_mascote = {2531108: (150000, [perto, fora])}
        motor._alcancar_npc = Mock(return_value=ObjetoDBO(12, "npc", 2531108, (6, 1, 4)))
        motor.registrar = Mock()
        return motor, perto

    def test_abre_menu_em_alcance_e_sai_sem_exigir_zeni_de_sorteio(self):
        motor, perto = self.montar_motor()
        passo = No("CDboTSContGCond", filhos=[No("CDboTSDialogOpen", {"dotype": 1})])
        self.assertEqual(motor._condicao(passo, None), (29, 1))
        motor._alcancar_npc.assert_called_once_with([(2531108, perto)])
        motor.registrar.assert_called_once_with("menu da máquina de mascote aberto na sessão sem janela", missao=2001,
                                                npc=2531108, opcoes=["Sortear", "Sair"], escolha="Sair",
                                                preco_sorteio=150000, zeni_saldo=543)

    def test_sem_evento_quando_a_maquina_observada_fica_fora_do_alcance(self):
        motor, _ = self.montar_motor()
        motor._alcancar_npc.return_value = ObjetoDBO(12, "npc", 2531108, (6, 4, 4))
        passo = No("CDboTSContGCond", filhos=[No("CDboTSDialogOpen", {"dotype": 1})])
        with self.assertRaisesRegex(MissaoPendente, "fora do alcance"):
            motor._condicao(passo, None)
        motor.registrar.assert_not_called()
