from pathlib import Path
from struct import pack
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from acoes_dbo import DeslocamentoInterrompido, ErroAcao, GU_COLLISION, ObjetoDBO
from rotas_nativas import ConsultaPathEngine, ErroRota, MemoriaRota, MundoMalha, RotaNativa, _ProcessoMalha, _proximo, ler_malha


class MalhaDeTeste:
    def __init__(self, trilha):
        self.trilha = trilha
        self.recusados = set()

    def planejar(self, mundo, origem, destino):
        return self.trilha

    def validar_trecho(self, mundo, origem, destino):
        return "colisao_estatica" if (origem, destino) in self.recusados else "ok"

    def assinatura(self, mundo, origem):
        return "malha-de-teste"


class AcoesDeTeste:
    def __init__(self, posicao):
        self.posicao = posicao
        self.mundo_tabela = 1
        self.mundo_id = 2
        self.estado = None
        self.sequencia = 0
        self.handle = 21
        self.eventos = []
        self.movimentos = []
        self.falha = None

    def mover(self, destino, **kwargs):
        self.movimentos.append(destino)
        self.sequencia += 1
        if self.falha == "colisão":
            self.falha = None
            quadro = SimpleNamespace(opcode=GU_COLLISION, corpo=pack("<I28x", self.handle))
            self.eventos.append((self.sequencia, quadro))
            raise ErroAcao("O servidor confirmou colisão.")
        if self.falha == "conexão":
            raise ErroAcao("O servidor não respondeu.")
        self.posicao = destino
        return self.posicao


class TesteRotasNativas(TestCase):
    def test_aproximacao_sai_do_centro_se_outro_npc_esta_ao_lado_e_replaneja_angulo(self):
        origem, centro = (0, 1, 0), (3, 1, 0)
        acoes = AcoesDeTeste(origem)
        acoes.objetos = {1: ObjetoDBO(1, "npc", 21, origem), 2: ObjetoDBO(2, "npc", 22, centro)}
        recursos = MalhaDeTeste([])
        recursos.planejar = lambda _, inicio, ponto: [inicio, (ponto[0], 1, ponto[2])]
        rota = RotaNativa(acoes, recursos=recursos, raios_npc={22: 1.15})
        tentativas = []

        def deslocar(ponto, **_):
            tentativas.append(ponto)
            if len(tentativas) == 1:
                raise ErroRota("A primeira lateral ficou bloqueada.")
            return acoes.mover(ponto)

        self.assertFalse(rota.esta_ao_lado_do_npc(centro, 22))
        rota.aproximar_npc(centro, 22, movimentar=deslocar)
        self.assertTrue(rota.esta_ao_lado_do_npc(centro, 22))
        self.assertEqual(len(tentativas), 2)
        self.assertGreater(abs(acoes.posicao[2]), 1.5)

    def test_npc_em_outro_piso_nao_impede_parada(self):
        origem, centro = (0, 1, 0), (2, 1, 0)
        acoes = AcoesDeTeste(origem)
        acoes.objetos = {1: ObjetoDBO(1, "npc", 21, (0, 8, 0))}
        rota = RotaNativa(acoes, recursos=MalhaDeTeste([]))
        self.assertEqual(rota.aproximar_npc(centro), origem)
        self.assertFalse(acoes.movimentos)

    def test_desvio_usa_rota_interna_e_retoma_o_destino_original(self):
        origem, meio, portal, destino = (0, 1, 0), (10, 1, 0), (10, 1, 4), (30, 1, 0)
        acoes = AcoesDeTeste(origem)
        recursos = MalhaDeTeste([])
        planos = []
        paradas = []

        def planejar(mundo, inicio, fim):
            planos.append((mundo, inicio, fim))
            if fim == portal:
                return [inicio, fim]
            return [inicio, meio, (20, 1, 0), fim] if inicio == origem else [inicio, (20, 1, 2), fim]

        recursos.planejar = planejar
        rota = RotaNativa(acoes, recursos=recursos)

        def parar(mundo, instancia, atual, fim, restante):
            self.assertEqual((mundo, instancia, fim), (1, 2, destino))
            self.assertGreater(restante, 0)
            paradas.append(atual)
            if atual != meio:
                return False
            self.assertEqual(rota.chegar(portal, timeout=restante), portal)
            return True

        self.assertEqual(rota.chegar(destino, ao_avancar=parar), destino)
        self.assertEqual(planos, [(1, origem, destino), (1, meio, portal), (1, portal, destino)])
        self.assertEqual(acoes.movimentos, [meio, portal, (20, 1, 2), destino])
        self.assertEqual(paradas, [origem, meio, (20, 1, 2), destino])

    def test_parada_que_esgota_prazo_nao_emite_movimento(self):
        origem, destino = (0, 1, 0), (10, 1, 0)
        acoes = AcoesDeTeste(origem)
        rota = RotaNativa(acoes, recursos=MalhaDeTeste([origem, destino]))
        tempo = 100.0

        def demorar(mundo, instancia, atual, fim, restante):
            nonlocal tempo
            self.assertEqual(restante, 2)
            tempo += 3
            return False

        with patch("rotas_nativas.monotonic", side_effect=lambda: tempo):
            with self.assertRaisesRegex(ErroRota, "Prazo de navegação esgotado durante"):
                rota.chegar(destino, timeout=2, ao_avancar=demorar)
        self.assertFalse(acoes.movimentos)

    def test_parada_confere_area_e_instancia_depois_da_acao(self):
        origem, destino = (0, 1, 0), (10, 1, 0)
        for campo, valor, erro in (("mundo_id", 3, "instância mudou"),
                                  ("posicao", (12, 1, 0), "saiu da área")):
            with self.subTest(campo=campo):
                acoes = AcoesDeTeste(origem)
                rota = RotaNativa(acoes, recursos=MalhaDeTeste([origem, destino]),
                                 permitir=lambda _, __, p: p[0] <= 11)

                def sair(*_):
                    setattr(acoes, campo, valor)
                    return True

                with self.assertRaisesRegex(ErroRota, erro):
                    rota.chegar(destino, ao_avancar=sair)
                self.assertFalse(acoes.movimentos)

    def test_replaneja_desvio_ainda_que_callback_retorne_falso_e_preserva_colisoes(self):
        origem, meio, deslocado, destino = (0, 1, 0), (5, 1, 0), (5, 1, 1), (10, 1, 0)

        class AcoesComColisoes(AcoesDeTeste):
            def mover(self, destino, **kwargs):
                if len(self.movimentos) != 1:
                    self.falha = "colisão"
                return super().mover(destino, **kwargs)

        acoes = AcoesComColisoes(origem)
        recursos = MalhaDeTeste([])
        recursos.planejar = lambda _, inicio, fim: [inicio, meio if inicio == origem else (7.5, 1, 0.5), fim]
        memoria = MemoriaRota()
        self.addCleanup(memoria.close)
        rota = RotaNativa(acoes, recursos=recursos, memoria=memoria)
        chamadas = []

        def parar(mundo, instancia, atual, fim, restante):
            chamadas.append(atual)
            if atual == meio:
                acoes.posicao = deslocado
            return False

        with self.assertRaisesRegex(ErroRota, "colisão confirmada pelo servidor"):
            rota.chegar(destino, ao_avancar=parar)
        self.assertEqual(chamadas, [origem, meio])
        self.assertEqual(acoes.movimentos, [destino, meio, destino, (7.5, 1, 0.5)])
        self.assertTrue(memoria.bloqueado("malha-de-teste", 1, 2, deslocado, destino))

    def test_processo_reutilizado_confere_coordenadas_de_cada_pedido(self):
        fake = """import sys
print('pathengine-pipe-1', flush=True)
for pedido in sys.stdin:
    _, *pontos, margem = pedido.split()
    print('ok 2', ' '.join(pontos[:3]), ' '.join(pontos[3:]), sep='\\n', flush=True)
"""
        leitor = _ProcessoMalha([sys.executable, "-u", "-c", fake], None)
        self.addCleanup(leitor.close)
        self.assertEqual(leitor.consultar(("linha", 1, 2, 3, 7, 8, 9, 2.5)), ["ok", "1 2 3", "7 8 9"])
        self.assertEqual(leitor.consultar(("linha", -1, -2, -3, 7, 8, 9, 2.5)), ["ok", "-1 -2 -3", "7 8 9"])
        leitor.close()
        self.assertEqual(leitor.processo.poll(), 0)

    def test_processo_rejeita_fim_antes_de_confirmar_todos_os_pontos(self):
        fake = "import sys; print('pathengine-pipe-1'); sys.stdin.readline(); print('ok 2\\n1 2 3')"
        leitor = _ProcessoMalha([sys.executable, "-u", "-c", fake], None)
        self.addCleanup(leitor.close)
        with self.assertRaises(ErroRota):
            leitor.consultar(("linha", 1, 2, 3, 7, 8, 9, 2.5))

    def test_auxiliar_anterior_usa_consulta_avulsa(self):
        with TemporaryDirectory() as pasta:
            pasta = Path(pasta)
            dados = pasta / "resource/server_data/table/rdf"
            dados.mkdir(parents=True)
            (dados / "Table_World_Data.rdf").write_bytes(b"\x01" + bytes(1108))
            exe = pasta / "auxiliar.exe"
            exe.touch()
            with ConsultaPathEngine(exe, pasta, dll=exe) as consulta:
                execucoes = []

                def avulsa(parametros, **_):
                    execucoes.append(parametros)
                    if "--protocolo" in parametros:
                        return SimpleNamespace(returncode=2, stdout="", stderr="uso: dll malha...")
                    return SimpleNamespace(returncode=0, stdout="ok\n1 2 3\n7 8 9\n", stderr="")

                consulta._avulsa = avulsa
                mundo = MundoMalha(0, pasta, 0, 0, 10, 10, 10, 1, (30,))
                for _ in range(2):
                    self.assertEqual(consulta._consulta(mundo, 0, (1, 2, 3), (7, 8, 9), "linha")[0], "ok")
                self.assertEqual(sum("--protocolo" in argv for argv in execucoes), 1)
                self.assertEqual(sum("linha" in argv for argv in execucoes), 2)

    def test_ler_limites_de_recurso_e_calc_grupo(self):
        with TemporaryDirectory() as pasta:
            dados = Path(pasta) / "worldinfo.dat"
            dados.write_bytes(b"NVWI" + pack("<IBII", 0, 0, 14, 5) + b"Mundo" +
                              pack("<ffffIffffIf", -20, -20, 20, 20, 2, 0.3, 1, 2, 5, 4, 2))
            mundo = ler_malha(Path(pasta), 14)
            self.assertEqual(mundo.raios, (30, 100))
            self.assertEqual(mundo.grupo((-1, 7, 1)), 2)
            self.assertEqual(mundo.grupo((1, 7, 1)), 3)
            with self.assertRaises(ErroRota):
                mundo.grupo((20, 0, 20))
            dados.write_bytes(b"NVWI")
            with self.assertRaises(ErroRota):
                ler_malha(Path(pasta), 14)

    def test_preserva_curva_e_piso_em_xyz(self):
        origem = (0, 0, 0)
        sem_dados = lambda a, b: False
        self.assertEqual(_proximo([(3, 2, 0), (6, 2, 3)], origem, sem_dados), 0)
        self.assertEqual(_proximo([(3, 3, 0), (6, 0, 0)], origem, sem_dados), 0)
        self.assertEqual(_proximo([(3, 0, 0), (17, 0, 0), (19, 0, 0)], origem, sem_dados), 1)

    def test_reduz_trecho_recusado_e_confirma_chegada(self):
        trilha = [(0, 1, 0), (4, 1, 0), (10, 1, 0), (17, 1, 0)]
        acoes = AcoesDeTeste(trilha[0])
        recursos = MalhaDeTeste(trilha)
        recursos.recusados.add((trilha[0], trilha[-1]))
        eventos = []
        rota = RotaNativa(acoes, lambda evento, **dados: eventos.append((evento, dados)), recursos=recursos)
        self.assertEqual(rota.chegar((17, None, 0)), trilha[-1])
        self.assertEqual(acoes.movimentos, trilha[-2:])
        self.assertEqual(eventos[-1][0], "chegada confirmada")
        trechos = [dados for nome, dados in eventos if nome == "trecho confirmado"]
        self.assertEqual([(t["origem"], t["posicao"]) for t in trechos],
                         list(zip(trilha[:1] + acoes.movimentos[:-1], acoes.movimentos)))

    def test_nao_move_sem_confirmar_geometria(self):
        trilha = [(0, 1, 0), (4, 1, 0)]
        acoes = AcoesDeTeste(trilha[0])
        recursos = MalhaDeTeste(trilha)
        recursos.recusados.add(tuple(trilha))
        rota = RotaNativa(acoes, recursos=recursos)
        with self.assertRaises(ErroRota):
            rota.chegar(trilha[1])
        self.assertFalse(acoes.movimentos)

    def test_nao_move_quando_destino_fica_fora_da_area(self):
        trilha = [(0, 1, 0), (4, 1, 0)]
        acoes = AcoesDeTeste(trilha[0])
        rota = RotaNativa(acoes, recursos=MalhaDeTeste(trilha), permitir=lambda _, __, p: p[0] <= 2)
        with self.assertRaises(ErroRota):
            rota.chegar(trilha[1])
        self.assertFalse(acoes.movimentos)

    def test_nao_confirma_trecho_quando_a_posicao_observada_sai_da_area(self):
        trilha = [(0, 1, 0), (3.5, 1, 0)]
        acoes = AcoesDeTeste(trilha[0])
        eventos = []
        mover = acoes.mover
        rota = RotaNativa(acoes, lambda evento, **_: eventos.append(evento), recursos=MalhaDeTeste(trilha),
                          permitir=lambda _, __, p: p[0] <= 3.6)

        with patch.object(acoes, "mover", side_effect=lambda *_a, **_kw: mover((3.9, 1, 0))):
            with self.assertRaisesRegex(ErroRota, "saiu da área autorizada"):
                rota.chegar(trilha[-1])

        self.assertNotIn("trecho confirmado", eventos)
        self.assertNotIn("chegada confirmada", eventos)

    def test_replaneja_avanco_parcial_mesmo_com_quadro_de_colisao_truncado(self):
        origem, parcial, destino = (0, 1, 0), (2, 1, 0), (4, 1, 0)
        acoes = AcoesDeTeste(origem)
        mover = acoes.mover
        recursos = MalhaDeTeste([origem, destino])
        memoria = MemoriaRota()
        self.addCleanup(memoria.close)
        eventos = []
        rota = RotaNativa(acoes, lambda evento, **dados: eventos.append((evento, dados)),
                          recursos=recursos, memoria=memoria)

        def interromper_uma_vez(alvo, **kw):
            if acoes.posicao != origem:
                return mover(alvo, **kw)
            mover(parcial)
            quadro = SimpleNamespace(opcode=GU_COLLISION, corpo=pack("<I", acoes.handle))
            acoes.eventos.append((acoes.sequencia, quadro))
            recursos.trilha = [parcial, destino]
            raise DeslocamentoInterrompido("Servidor parou antes do fim.")

        with patch.object(acoes, "mover", side_effect=interromper_uma_vez):
            self.assertEqual(rota.chegar(destino), destino)

        self.assertTrue(any(nome.startswith("avance parcial") and dados["posicao"] == parcial
                            for nome, dados in eventos))
        self.assertFalse(memoria.bloqueado("malha-de-teste", 1, 2, origem, destino))

    def test_perda_de_estado_nao_gera_bloqueio_nem_reenvio(self):
        trilha = [(0, 1, 0), (4, 1, 0)]
        acoes = AcoesDeTeste(trilha[0])
        acoes.falha = "conexão"
        memoria = MemoriaRota()
        self.addCleanup(memoria.close)
        rota = RotaNativa(acoes, recursos=MalhaDeTeste(trilha), memoria=memoria)
        with self.assertRaises(ErroAcao):
            rota.chegar(trilha[1])
        self.assertFalse(memoria.bloqueado("malha-de-teste", 1, 2, *trilha))
        self.assertEqual(acoes.movimentos, trilha[1:])

    def test_colisao_provada_tem_direcao_piso_e_instancia(self):
        trilha = [(0, 1, 0), (4, 1, 0), (8, 1, 0)]
        acoes = AcoesDeTeste(trilha[0])
        acoes.falha = "colisão"
        memoria = MemoriaRota()
        self.addCleanup(memoria.close)
        rota = RotaNativa(acoes, recursos=MalhaDeTeste(trilha), memoria=memoria)
        self.assertEqual(rota.chegar(trilha[2]), trilha[-1])
        self.assertEqual(acoes.movimentos, [trilha[2], trilha[1], trilha[2]])
        self.assertTrue(memoria.bloqueado("malha-de-teste", 1, 2, trilha[0], trilha[2]))
        self.assertFalse(memoria.bloqueado("malha-de-teste", 1, 2, trilha[2], trilha[0]))
        self.assertFalse(memoria.bloqueado("malha-de-teste", 1, 3, trilha[0], trilha[2]))
        self.assertFalse(memoria.bloqueado("malha-de-teste", 1, 2, (0, 9, 0), (8, 9, 0)))
