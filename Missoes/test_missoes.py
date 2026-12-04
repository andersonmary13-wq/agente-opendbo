"""Testes da interpretação de missões com dados de entrada explícitos."""

from struct import pack
import unittest

from .dados import tabela_textos
from .missoes import Catalogo, escolher_proxima, ler_trigger, listar_missoes
from .tutorial import RoteiroTutorial, ler_acoes_tqs, ler_gatilho_tutorial, ler_grupos_tl, planejar_tutorial


def npc(idx, mapa, mundo=1):
    return {"id": idx, "nome": f"NPC {idx}", "posicoes": [{
        "x": 10.0, "y": 2.0, "z": 19.0, "world_id": mundo, "map_id": mapa,
        "mapa": f"Área {mapa}",
    }]}


def missao(idx, depende=None, mapa=200101011, fim=None, repetivel=False):
    return {
        "id": idx, "nome": f"Missão {idx}", "npc_inicio": [npc(1000 + idx, mapa)],
        "npc_entrega": [npc(2000 + idx, fim or mapa)], "condicoes": [
            {"tipo": "CDboTSCheckLvl", "minlvl": 2, "maxlvl": 100},
            {"tipo": "CDboTSCheckPCRace", "raceflg": 2},
            {"tipo": "CDboTSCheckPCCls", "clsflg": 4},
            *([{"tipo": "CDboTSCheckClrQst", "and": f"{depende};"}] if depende else []),
        ],
        "variantes_inicio": 1, "repetivel": repetivel,
        "objetivos": [
            {"tipo": "matar", "id": 4911100, "quantidade": 3, "monstros": [4911101, 4911102]},
        ],
        "marcadores": [],
    }


def estado(**diario):
    return {
        "nivel": 5, "classe_flag": 4, "raca_flag": 2,
        "mundo_id": 1, "mapa_id": 200101011,
        "posicao": {"x": 0, "z": 0},
        "missoes": dict({"conhecidas": True, "entregues": [], "ativas": [], "disponiveis": []}, **diario),
    }


class RegrasMissoes(unittest.TestCase):
    def test_tpl_estrutura_preserva_pontos_e_fechamento(self):
        trigger = ler_trigger(b'CNtlTSTrigger { tid = 41; CNtlTSGroup { gid = 0; '
                              b'CDboTSContStart { cid = 0; CDboTSClickNPC { npcidx = "1;2;"; } } } }')
        self.assertEqual(trigger.props["tid"], 41)
        self.assertEqual(next(trigger.todos("CDboTSClickNPC")).props["npcidx"], "1;2;")
        with self.assertRaises(ValueError):
            ler_trigger(b"CNtlTSTrigger { tid = 1;")

    def test_leitura_de_tabela_textos_detecta_truncamento(self):
        item = pack("<IH", 7, 3) + "NPC".encode("utf-16le")
        self.assertEqual(tabela_textos(b"\x01" + item), {7: "NPC"})
        with self.assertRaises(ValueError):
            tabela_textos(b"\x01" + item[:-1])

    def test_entregue_pronta_desbloqueio_e_fora_do_mapa(self):
        catalogo = Catalogo({
            1: missao(1), 2: missao(2, depende=1, fim=200101100), 3: missao(3, depende=2),
        })
        before = estado(entregues=[1], ativas=[{"id": 2, "estado": "pronta"}])
        lines = listar_missoes(catalogo, before, 200101011)
        self.assertEqual([line["estado"] for line in lines], ["entregue", "pronta", "bloqueada"])
        self.assertIsNone(lines[1]["proxima_acao"])
        self.assertIn("sair", lines[1]["motivo"])
        lines = listar_missoes(catalogo, before, 200101011, sair_do_mapa=True)
        self.assertEqual(escolher_proxima(lines, before)["id"], 2)
        self.assertEqual(lines[1]["proxima_acao"]["alvo"]["map_id"], 200101100)
        lines = listar_missoes(catalogo, estado(entregues=[1, 2], disponiveis=[3]), 100101011)
        self.assertEqual(lines[2]["estado"], "disponivel")
        self.assertEqual(lines[2]["proxima_acao"]["tipo"], "aceitar_missao")

    def test_pre_requisito_nivel_raca_classe_e_selecao(self):
        catalogo = Catalogo({1: missao(1), 2: missao(2, depende=1)})
        observed = estado(disponiveis=[1, 2])
        lines = listar_missoes(catalogo, observed, 200101011, selecionadas=[2])
        self.assertIsNone(lines[0]["proxima_acao"])
        self.assertIn("fora da seleção", lines[1]["motivo"])
        observed.update(nivel=1, raca_flag=4, classe_flag=2)
        lines = listar_missoes(catalogo, observed, 200101011)
        self.assertIn("Exige nível", lines[0]["motivo"])
        self.assertIn("Classe incompatível", lines[0]["motivo"])
        self.assertIn("Raça incompatível", lines[0]["motivo"])

    def test_repeticao_limitada_na_sessao(self):
        catalogo = Catalogo({1: missao(1, repetivel=True)})
        observed = estado(entregues=[1], disponiveis=[1])
        first = listar_missoes(catalogo, observed, 200101011)[0]
        after = listar_missoes(catalogo, observed, 200101011, repetidas=[1])[0]
        self.assertEqual(first["estado"], "disponivel")
        self.assertEqual(after["estado"], "entregue")
        self.assertIsNone(after["proxima_acao"])

    def test_pode_consultar_oferta_sem_assumir_aceite_e_evitar_repetir(self):
        catalogo = Catalogo({1: missao(1)})
        observed = estado()
        first = listar_missoes(catalogo, observed, 200101011)[0]
        self.assertEqual(first["estado"], "pendente")
        self.assertEqual(first["proxima_acao"]["tipo"], "consultar_npc")
        after = listar_missoes(catalogo, observed, 200101011, ofertas_consultadas=[1])[0]
        self.assertIsNone(after["proxima_acao"])

    def test_objetivo_usa_grupo_e_nao_inventa_pronta(self):
        catalogo = Catalogo({1: missao(1)})
        action = {"tipo": "matar", "id": 4911100, "quantidade": 3, "atual": 2}
        observed = estado(ativas=[{"id": 1, "estado": "em_andamento", "objetivos": [action]}])
        line = listar_missoes(catalogo, observed, 200101011)[0]
        self.assertEqual(line["proxima_acao"]["table_ids"], [4911101, 4911102])
        action["atual"] = 3
        line = listar_missoes(catalogo, observed, 200101011)[0]
        self.assertEqual(line["estado"], "em_andamento")
        self.assertIsNone(line["proxima_acao"])

    def test_snapshot_nativo_associa_progresso_a_acao_do_mesmo_container(self):
        mission = missao(2)
        mission["objetivos"][0].update(container_id=3, action_id=8, slot=1)
        catalogo = Catalogo({2: mission})
        raw = {"id": 2, "state": "in_progress", "event_container": 3, "event_action": 8,
               "event_values": [0, 2, 0, 0]}
        observed = estado(ativas=[raw])
        line = listar_missoes(catalogo, observed, 200101011)[0]
        self.assertEqual(line["progresso"][0]["atual"], 2)
        self.assertEqual(line["proxima_acao"]["table_ids"], [4911101, 4911102])
        raw["event_action"] = 9
        line = listar_missoes(catalogo, observed, 200101011)[0]
        self.assertIsNone(line["proxima_acao"])
        raw["state"] = "ready"
        line = listar_missoes(catalogo, observed, 200101011)[0]
        self.assertEqual(line["proxima_acao"]["tipo"], "entregar_missao")
        raw["state"] = "failed"
        line = listar_missoes(catalogo, observed, 200101011)[0]
        self.assertEqual(line["estado"], "bloqueada")
        self.assertIsNone(line["proxima_acao"])

    def test_scouter_requer_conteiner_ativo_da_missao(self):
        mission = missao(1)
        mission["objetivos"] = [{"tipo": "scouter", "id": 3221202, "item_id": 60000000,
                                 "scouter_tipo": 1, "container_id": 3, "quantidade": 1}]
        mission["npc_intermediario"] = [npc(3221202, 200101011)]
        catalogo = Catalogo({1: mission})
        raw = {"id": 1, "state": "in_progress", "event_container": 3}
        observed = estado(ativas=[raw])
        line = listar_missoes(catalogo, observed, 200101011)[0]
        self.assertIsNone(line["proxima_acao"])
        raw["container_id"] = 3
        action = listar_missoes(catalogo, observed, 200101011)[0]["proxima_acao"]
        self.assertEqual(action["tipo"], "analisar_scouter")
        self.assertEqual(action["alvo"]["npc_id"], 3221202)
        self.assertEqual(action["item_id"], 60000000)
        raw["container_id"] = 4
        line = listar_missoes(catalogo, observed, 200101011)[0]
        self.assertIsNone(line["proxima_acao"])

    def test_entrega_oferece_recompensa_do_conteiner_correto(self):
        mission = missao(1)
        reward = {"container_id": 100, "zeni_base": 2, "exp_base": 52}
        mission["recompensas"] = [reward, {"container_id": 101, "zeni_base": 4, "exp_base": 52}]
        raw = {"id": 1, "state": "ready", "container_id": 100}
        catalogo = Catalogo({1: mission})
        line = listar_missoes(catalogo, estado(ativas=[raw]), 200101011)[0]
        self.assertEqual(line["proxima_acao"]["recompensa"], reward)
        raw["container_id"] = 102
        line = listar_missoes(catalogo, estado(ativas=[raw]), 200101011)[0]
        self.assertIsNone(line["proxima_acao"])
        self.assertIn("contêiner de entrega", line["motivo"])
        mission["recompensas"] = [reward]
        line = listar_missoes(catalogo, estado(ativas=[raw]), 200101011)[0]
        self.assertIsNone(line["proxima_acao"])

    def test_snapshot_incompleto_nao_inventa_historico(self):
        catalogo = Catalogo({1: missao(1), 2: missao(2, depende=1)})
        observed = estado(conhecidas=False, disponiveis=[])
        lines = listar_missoes(catalogo, observed, 200101011)
        self.assertEqual(lines[1]["estado"], "pendente")
        self.assertIn("Histórico", lines[1]["motivo"])
        self.assertIsNone(lines[1]["proxima_acao"])


class RegrasTutorial(unittest.TestCase):
    def test_timeline_e_gatilhos_sem_pular(self):
        groups = ler_grupos_tl(
            b"TLDefaultSkin()\nTLSyncGroup()\nTLCheckPoint(-97, 50, -156)\n"
            b"TLCondition(ETL_CONDITION_TYPE_IN_CHECK_POINT, 0)\n"
            b"TLSyncGroup()\nTLExcuteQuest(11000)\n"
            b"TLSyncGroup()\nTLCondition(ETL_CONDITION_TYPE_QUEST_FINISH, 11000)\n"
        )
        self.assertEqual(len(groups), 4)
        self.assertEqual(groups[2]["gatilho_do_cliente"], 11000)
        result = planejar_tutorial(RoteiroTutorial(groups, {}, []), {
            "tutorial": {"active": True, "script_id": 100, "grupo_tl": 3, "condicoes_pendentes": [
                {"tipo": "QUEST_FINISH", "valor": 11000},
            ]}
        })
        self.assertEqual(result["estado"], "em_andamento")
        self.assertIsNone(result["acao"])

    def test_movimento_requer_etapa_e_permissao_atuais(self):
        groups = ler_grupos_tl(b"TLSyncGroup()\nTLCheckPoint(-97, 50, -156);\n"
                              b"TLCondition(ETL_CONDITION_TYPE_IN_CHECK_POINT, 0);\n")
        roteiro = RoteiroTutorial(groups, {}, [])
        snapshot = {"active": True, "script_id": 100, "grupo_tl": 1,
                    "condicoes_pendentes": [{"tipo": "IN_CHECK_POINT", "valor": 0}]}
        self.assertIsNone(planejar_tutorial(roteiro, {"tutorial": snapshot})["acao"])
        snapshot["movement_allowed"] = True
        self.assertEqual(planejar_tutorial(roteiro, {"tutorial": snapshot})["acao"],
                         {"tipo": "move", "x": -97.0, "y": 50.0, "z": -156.0})

    def test_tutorial_dbo_nao_decide_pela_aparencia_ou_mapa(self):
        tutorial = RoteiroTutorial([], {}, [])
        self.assertEqual(planejar_tutorial(tutorial, {"tutorial": {"active": True, "script_id": 900100}})["estado"],
                         "inativo")
        self.assertEqual(planejar_tutorial(tutorial, {"tutorial": {"active": True}})["estado"], "pendente")
        self.assertEqual(planejar_tutorial(tutorial, {"world_table_id": 10005,
                                                     "tutorial": {"active": True, "script_id": 100}})["estado"], "pendente")
        state = {"tutorial": {"concluido": True}, "world_id": 1, "map_id": 200101100}
        self.assertEqual(planejar_tutorial(tutorial, state)["estado"], "inativo")
        state["map_id"] = 200101011
        self.assertEqual(planejar_tutorial(tutorial, state)["estado"], "concluido")

    def test_tqs_preserva_posicao_dos_npcs_e_eventos_esperados(self):
        npcs, events = ler_acoes_tqs(b'Action("wait")\nCondition("recv ts event")\nParam("event id", 1020304)\n'
                                    b'Action("add npc")\nParam("index", 123)\nParam("loc x", -14.25)\n'
                                    b'Param("loc z", 18.7)\nAction("send ts event")\nParam("event id", 7020)\n')
        self.assertEqual(events, (1020304,))
        self.assertEqual(npcs, {123: {"table_id": 123, "x": -14.25, "z": 18.7}})

    def test_narracao_escolhe_apenas_opcao_observada_com_saida_valida(self):
        trigger = ler_gatilho_tutorial(b'''CNtlTSTrigger { tid = 11007; CNtlTSGroup { gid = 0;
            CDboTSContStart { cid = 0; yeslnk = 1; CDboTSClickNPC { npcidx = 7611104; } }
            CDboTSContNarration { cid = 1; dg = 50; oklnk = 2; }
            CDboTSContUsrSel { cid = 2; nid0 = 3; ndesc0 = 51; nid1 = 4; ndesc1 = 52; }
            CDboTSContEnd { cid = 3; type = 0; } CDboTSContEnd { cid = 4; type = 1; }
        } }''')
        groups = ler_grupos_tl(b"TLCondition(ETL_CONDITION_TYPE_QUEST_FINISH, 11007)\n")
        groups[0]["condicoes"][0]["npc_id"] = trigger["npcs"][0]
        roteiro = RoteiroTutorial(groups, {}, [], {11007: trigger})
        snapshot = {"tutorial": {"active": True, "script_id": 100, "grupo_tl": 0,
                                 "condicoes_pendentes": [{"tipo": "QUEST_FINISH", "valor": 11007}]}, "dialog": None}
        self.assertEqual(planejar_tutorial(roteiro, snapshot)["acao"]["tipo"], "npc")
        snapshot["dialog"] = {"kind": "narration", "quest_id": 11007, "container_id": 1,
                               "epoch": 10, "can_confirm": True}
        self.assertEqual(planejar_tutorial(roteiro, snapshot)["acao"]["next_container_id"], 2)
        options = [{"index": 0, "enabled": True, "text_id": 51}, {"index": 1, "enabled": True, "text_id": 53}]
        snapshot["dialog"].update(kind="narration_choice", container_id=2, epoch=11, options=options)
        self.assertIsNone(planejar_tutorial(roteiro, snapshot)["acao"])
        options[1]["text_id"] = 52
        options[1]["next_container_id"] = 3
        self.assertIsNone(planejar_tutorial(roteiro, snapshot)["acao"])
        options[1]["next_container_id"] = 4
        action = planejar_tutorial(roteiro, snapshot)["acao"]
        self.assertEqual((action["tipo"], action["index"], action["next_container_id"]), ("narration_choose", 1, 4))

    def test_bate_no_monstro_de_treino_e_recolhe_o_handle_do_item(self):
        groups = ler_grupos_tl(b"TLCondition(ETL_CONDITION_TYPE_LOOT_ITEM, 0);\n")
        groups[0]["condicoes"][0]["monstro"] = {"table_id": 7211113, "x": -83.46, "z": -157.59}
        roteiro = RoteiroTutorial(groups, {}, [])
        tutorial = {"active": True, "script_id": 100, "grupo_tl": 0, "basic_attack_allowed": True,
                    "condicoes_pendentes": [{"tipo": "LOOT_ITEM", "valor": 0}]}
        mob = {"id": 400, "kind": "monster", "table_id": 7211113, "dead": False}
        snapshot = {"tutorial": tutorial, "entities": [mob]}
        action = planejar_tutorial(roteiro, snapshot)["acao"]
        self.assertEqual((action["tipo"], action["table_id"]), ("attack", 7211113))
        mob["dead"] = True
        self.assertIsNone(planejar_tutorial(roteiro, snapshot)["acao"])
        tutorial["item_de_treino"] = {"id": 946}
        self.assertIsNone(planejar_tutorial(roteiro, snapshot)["acao"])
        snapshot["entities"].append({"id": 946, "kind": "drop", "table_id": 552, "x": 10, "z": 12})
        tutorial["item_de_treino"].update(world_id=10005, table_id=552)
        snapshot["world_id"] = 10000
        self.assertIsNone(planejar_tutorial(roteiro, snapshot)["acao"])
        tutorial["item_de_treino"]["world_id"] = 10000
        self.assertEqual(planejar_tutorial(roteiro, snapshot)["acao"],
                         {"tipo": "loot", "id": 946, "local": {"x": 10, "z": 12}})

    def test_habilidade_do_kit_precisa_estar_aprendida_e_na_barra(self):
        groups = ler_grupos_tl(b"TLCondition(ETL_CONDITION_TYPE_QUICK_SLOT_1_REG_SKILL, 0)\n"
                              b"TLSyncGroup()\nTLCondition(ETL_CONDITION_TYPE_MOB_SKILL_ATTACK, 0)\n")
        groups[1]["condicoes"][0]["monstro"] = {"table_id": 4911110}
        kit = {"habilidades": [{"id": 10311}]}
        roteiro = RoteiroTutorial(groups, {}, [], kits={(0, 0): kit})
        tutorial = {"active": True, "script_id": 100, "grupo_tl": 0,
                    "condicoes_pendentes": [{"tipo": "QUICK_SLOT_1_REG_SKILL"}], "habilidades_aprendidas": [20091]}
        snapshot = {"tutorial": tutorial, "character": {"race_id": 0, "class_id": 0}}
        self.assertIsNone(planejar_tutorial(roteiro, snapshot)["acao"])
        tutorial["habilidades_aprendidas"] = None
        self.assertIsNone(planejar_tutorial(roteiro, snapshot)["acao"])
        tutorial["habilidades_aprendidas"] = [20091]
        tutorial["habilidades_aprendidas"].append(10311)
        self.assertEqual(planejar_tutorial(roteiro, snapshot)["acao"]["table_id"], 10311)
        tutorial.update(grupo_tl=1, condicoes_pendentes=[{"tipo": "MOB_SKILL_ATTACK"}], atalho_1=10311)
        self.assertIsNone(planejar_tutorial(roteiro, snapshot)["acao"])
        tutorial["skill_attack_allowed"] = True
        self.assertEqual(planejar_tutorial(roteiro, snapshot)["acao"]["skill_id"], 10311)


if __name__ == "__main__":
    unittest.main()
