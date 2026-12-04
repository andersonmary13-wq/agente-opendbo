import unittest
from copy import deepcopy

from .economia import resumo_zeni
from .politicas import classificar_saque, decidir, decidir_combate, decidir_comercio, decidir_saque


def personagem():
    return {"id": 17, "classe_id": 7, "perfil": "dbo", "nivel": 32,
            "lp": 1000, "lp_max": 1000, "ep": 400, "ep_max": 500, "zeni": 650}


def pilha(id_item, quantidade=1, **flags):
    return {"id_pilha": id_item * 100, "id_item": id_item, "quantidade": quantidade,
            "protecoes_confirmadas": True, "classificacao_confirmada": True,
            "vendavel": True, "preco_venda_unit": 50, **flags}


class Saque(unittest.TestCase):
    def test_minha_classe_mais_lendarios(self):
        char = personagem()
        comum_proprio = {"tipo": "equipamento", "qualidade": 1, "classes_permitidas": [7], "nivel_minimo": 40}
        lendario_alheio = {"tipo": "equipamento", "qualidade": 5, "compativel_classe": False}
        comum_alheio = {**lendario_alheio, "qualidade": 1}
        filtro = {"filtro": "minha_classe_mais_qualidades", "qualidades": [5], "zeni": False}
        self.assertEqual(classificar_saque(comum_proprio, char, filtro)[0], "recolher")
        self.assertIn("nível 40", classificar_saque(comum_proprio, char, filtro)[1])
        self.assertEqual(classificar_saque(lendario_alheio, char, filtro)[0], "recolher")
        self.assertEqual(classificar_saque(comum_alheio, char, filtro)[0], "ignorar")
        self.assertEqual(classificar_saque({"tipo": "zeni"}, char, filtro)[0], "ignorar")
        filtro.update(filtro="qualidades", zeni=True)
        self.assertEqual(classificar_saque(comum_proprio, char, filtro)[0], "ignorar")
        self.assertEqual(classificar_saque(lendario_alheio, char, filtro)[0], "recolher")
        self.assertEqual(classificar_saque({"tipo": "zeni"}, char, filtro)[0], "recolher")

    def test_mascara_nativa_heranca_e_universal(self):
        char = personagem()
        equipamento = {"tipo": "equipamento", "dominio": "dbo", "mascara_classe_dbo": 1}
        filtro = {"filtro": "minha_classe"}
        self.assertEqual(classificar_saque(equipamento, char, filtro)[0], "recolher")
        self.assertEqual(classificar_saque({**equipamento, "mascara_classe_dbo": 2}, char, filtro)[0], "ignorar")
        self.assertEqual(classificar_saque({**equipamento, "mascara_classe_dbo": 127}, char, filtro)[0], "recolher")
        ro = {**char, "perfil": "ragnarok"}
        self.assertEqual(classificar_saque({**equipamento, "raca_especial": 0}, ro, filtro)[0], "recolher")
        self.assertEqual(classificar_saque({**equipamento, "raca_especial": 2}, ro, filtro)[0], "ignorar")

    def test_dado_incerto_e_missao(self):
        char = personagem()
        falta_dado = {"tipo": "equipamento", "identificado": False}
        filtro = {"filtro": "minha_classe", "identificar_incerto": False}
        self.assertEqual(classificar_saque(falta_dado, char, filtro)[0], "ignorar")
        filtro["identificar_incerto"] = True
        self.assertEqual(classificar_saque(falta_dado, char, filtro)[0], "identificar")
        self.assertEqual(classificar_saque(
            {"id_item": 810, "tipo": "material"}, char, filtro, modo="missoes", itens_missao=[810]
        )[0], "recolher")

    def test_sem_bolsa_so_dinheiro_e_rota_confirmada(self):
        snap = {"personagem": personagem(), "saque": [
            {"id": 1, "tipo": "zeni", "disponivel": True, "na_area": True, "alcancavel": False},
            {"id": 2, "tipo": "equipamento", "id_item": 321, "qualidade": 5,
             "disponivel": True, "na_area": True, "alcancavel": True},
            {"id": 3, "tipo": "zeni", "disponivel": True, "na_area": True, "alcancavel": True},
        ]}
        config = {"modo": "farm_equipamentos", "saque": {"filtro": "todos", "zeni": True}}
        self.assertEqual(decidir_saque(snap, config)["argumentos"]["drop_id"], 3)
        config["saque"]["zeni"] = False
        self.assertIsNone(decidir_saque(snap, config))


class Combate(unittest.TestCase):
    def setUp(self):
        self.personagem = {**personagem(), "lp": 500}
        self.pocao = {"id": 30, "recurso": "lp", "estoque": 5, "efeito": "imediato", "restaura": 500,
                      "grupo_recarga": 1, "recarga_restante_ms": 0, "recarga_base_ms": 20_000,
                      "habilitado": True}
        self.snap = {"personagem": self.personagem, "consumiveis": [self.pocao],
                     "recargas_consumiveis": {"1": 0},
                     "combate": {"lp_perda_s": 20, "lp_natural_s": 24, "atacantes": 1}}

    def test_economia_dano_compartilhamento_e_recuo(self):
        self.assertIsNone(decidir_combate(self.snap, {}))
        self.snap["combate"]["lp_natural_s"] = 2
        self.assertEqual(decidir_combate(self.snap, {})["acao"], "usar_pocao")
        self.snap["recargas_consumiveis"]["1"] = 3000
        self.assertIsNone(decidir_combate(self.snap, {}))
        self.personagem["lp"] = 100
        self.snap["combate"].update(atacantes=3, lp_perda_s=150)
        self.assertEqual(decidir_combate(self.snap, {})["acao"], "recuar")

    def test_ep_independente_do_lp(self):
        self.personagem["ep"] = 90
        self.snap["combate"].update(ep_perda_s=15, ep_natural_s=3)
        self.snap["consumiveis"].append({**self.pocao, "id": 31, "recurso": "ep", "restaura": 400, "grupo_recarga": 2})
        self.snap["recargas_consumiveis"]["2"] = 0
        self.snap["recargas_consumiveis"]["1"] = 3500
        self.assertEqual(decidir_combate(self.snap, {})["argumentos"]["recurso"], "ep")

    def test_buff_dura_mais_que_a_recarga(self):
        self.snap["habilidades"] = [{"id": 68, "papel": "buff", "alvo": "si", "efeito_id": 688,
                                    "custo_ep": 14, "habilitada": True, "recarga_restante_ms": 0}]
        self.snap["combate"]["atacantes"] = 0
        self.snap["efeitos"] = [{"id": 688, "ativo": True, "restante_ms": 150_000}]
        self.assertIsNone(decidir_combate(self.snap, {}))
        self.snap["efeitos"] = []
        plano = decidir_combate(self.snap, {})
        self.assertEqual(plano["acao"], "usar_habilidade")
        self.assertEqual(plano["argumentos"]["efeito_esperado"], 688)
        self.snap["habilidades"][0]["tentativas_esgotadas"] = True
        self.assertIsNone(decidir_combate(self.snap, {}))

    def test_alvo_e_justificativa_sem_ataque_atraves_de_parede(self):
        campo = {"hostil": True, "vivo": True, "na_area": True, "alcancavel": True,
                 "distancia": 5, "em_alcance_basico": False}
        self.snap["alvos"] = [
            {**campo, "id": 23, "alcancavel": False, "distancia": 2},
            {**campo, "id": 24, "distancia": 7, "origem_chance": "tabela_local", "chance_documentada": 0.2},
            {**campo, "id": 25, "distancia": 4},
        ]
        escolha = decidir_combate(self.snap, {"modo": "farm_equipamentos"})
        self.assertEqual(escolha["acao"], "aproximar_alvo")
        self.assertEqual(escolha["argumentos"]["alvo_id"], 24)


class Comercio(unittest.TestCase):
    def setUp(self):
        self.config = {"modo": "farm_zeni", "comercio": {"vender_ids": [101, 102, 103, 104, 105],
                       "reserva_zeni": 500, "pocoes": {"lp": {"id_item": 104, "minimo": 4, "alvo": 6}}}}
        self.snap = {
            "em_foco": True, "personagem": personagem(), "sessao": "jogo1", "observacao_id": 10,
            "itens_missao": [102],
            "bolsa": {"completa": True, "vagas": 1, "itens": [
                pilha(101, 2), pilha(102), pilha(103, favorito=True), pilha(104, 2),
                {**pilha(105), "classificacao_confirmada": False},
            ]},
            "comercio": {"sincronizado": True, "mercador": {"id": 500, "autorizado": True,
                         "na_area": True, "aberto": True,
                         "ofertas": [{"id_item": 104, "id_oferta": 12, "preco_unit": 60,
                                     "cabe_quantidade": 50, "disponivel": True}]}},
        }

    def test_vende_tralha_compra_com_reserva_e_pausa_sem_duplicar(self):
        venda = decidir_comercio(self.snap, self.config)
        self.assertEqual(venda["acao"], "vender")
        transacao = venda["argumentos"]["transacao"]
        self.assertEqual(transacao["id_item"], 101)
        self.assertEqual(transacao["saldo_esperado"], 750)
        self.snap["comercio"]["pendente"] = {**transacao, "id": "tx1"}
        self.snap["em_foco"] = False
        self.assertEqual(decidir(self.snap, self.config)["acao"], "pausar")
        self.snap["em_foco"] = True
        self.assertEqual(decidir(self.snap, self.config)["acao"], "aguardar_transacao")
        self.snap["personagem"]["zeni"] = 750
        self.assertEqual(decidir(self.snap, self.config)["acao"], "aguardar_transacao")
        self.snap["bolsa"]["itens"].pop(0)
        self.snap["bolsa"]["vagas"] = 2
        self.snap["sessao"] = "jogo2"
        self.assertEqual(decidir(self.snap, self.config)["acao"], "transacao_confirmada")
        del self.snap["comercio"]["pendente"]
        compra = decidir_comercio(self.snap, self.config)
        self.assertEqual(compra["acao"], "comprar")
        self.assertEqual(compra["argumentos"]["transacao"]["quantidade"], 4)
        self.assertEqual(compra["argumentos"]["transacao"]["saldo_esperado"], 510)

    def test_sem_venda_autorizada_e_mercador_fora_da_zona(self):
        copia = deepcopy(self.snap)
        copia["bolsa"]["itens"].pop(0)
        copia["bolsa"]["vagas"] = 0
        self.assertEqual(decidir_comercio(copia, self.config)["acao"], "pausar")
        self.snap["comercio"]["mercador"]["na_area"] = False
        self.assertIn("fora da área", decidir_comercio(self.snap, self.config)["motivo"])

    def test_recusa_nao_libera_reenvio(self):
        tx = decidir_comercio(self.snap, self.config)["argumentos"]["transacao"]
        self.snap["comercio"].update(pendente={**tx, "id": "tx1"}, recibo={"id": "tx1", "estado": "recusada"})
        self.assertEqual(decidir_comercio(self.snap, self.config)["acao"], "pausar")

    def test_equipamento_selecionado_pela_politica_e_protegido(self):
        self.config["modo"] = "farm_equipamentos"
        self.config["saque"] = {"filtro": "minha_classe_mais_qualidades", "qualidades": [5]}
        self.snap["bolsa"]["itens"][0].update(tipo="equipamento", qualidade=1, compativel_classe=True)
        self.snap["bolsa"]["vagas"] = 0
        self.assertEqual(decidir_comercio(self.snap, self.config)["acao"], "pausar")

    def test_zeni_confirmado_sem_contar_evento_duas_vezes(self):
        eventos = [
            {"id": "a", "tipo": "coleta", "zeni": 250, "confirmado": True},
            {"id": "a", "tipo": "coleta", "zeni": 250, "confirmado": True},
            {"id": "b", "tipo": "venda", "zeni": 100, "confirmado": True},
            {"id": "c", "tipo": "compra", "zeni": 120, "confirmado": True},
            {"id": "d", "tipo": "compra", "zeni": 80, "confirmado": False},
        ]
        resultado = resumo_zeni(eventos, 1000, 1240, 1_800_000)
        self.assertEqual(resultado["ganho_liquido"], 230)
        self.assertEqual(resultado["ganho_liquido_por_hora"], 460)
        self.assertEqual(resultado["variacao_sem_classificacao"], 10)


if __name__ == "__main__":
    unittest.main()
