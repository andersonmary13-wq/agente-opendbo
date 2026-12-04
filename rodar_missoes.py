"""Execução e prova de missões pela sessão nativa do OpenDBO de teste."""

import argparse
from contextlib import ExitStack, closing
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from getpass import getpass
import json
from math import dist
import os
from pathlib import Path
import struct
import sys
from time import monotonic

from Missoes.dados import (CamposDoMundo, PacoteLocal, chave_empacotador, digest, ler_maquinas_mascote, ler_mundos,
                           ler_raios_npc, registros, spawn_de_mundos, texto_utf16)
from Missoes.missoes import carregar_catalogo, nivel_minimo_missao
from missoes_nativas import MotorMissoes, PedraDeRetorno
from monumentos_dbo import MonumentosDBO, carregar_monumentos
from movimento_observado import MovimentoObservado
from ponte import substituir
from portais_dbo import PortaisDBO, carregar_portais
from recompensas_dbo import RecompensasDbo
from rotas_nativas import ConsultaPathEngine, MemoriaRota, RotaNativa
from sessao_dbo import ErroSessao, PERSONAGENS_DE_PROVA, SessaoDBO
from trajeto_missao import TrajetoMissao


def leitor_de_pedras(tabelas: Path):
    cache = {}
    mundos = (tabelas / "Table_World_Data.rdf").read_bytes()
    tabelas_objetos = {struct.unpack_from("<I", row)[0]: texto_utf16(row[384:514])
                       for row in registros(mundos, 1108)}

    def encontrar(mundo, quest):
        if mundo not in cache:
            nome = tabelas_objetos.get(mundo, "")
            nome_arquivo = Path(nome).with_suffix(".rdf").name if nome else None
            cache[mundo] = []
            if nome_arquivo and (caminho := tabelas / nome_arquivo).is_file():
                for row in registros(caminho.read_bytes(), 868):
                    tabela, _, funcao = struct.unpack_from("<III", row)
                    if funcao & 4:
                        cache[mundo].append(PedraDeRetorno(tabela, mundo, struct.unpack_from("<fff", row, 36)))
        marcadores = [(m["x"], m["y"], m["z"]) for m in quest["marcadores"] if m["world_id"] == mundo]
        candidatas = [(dist(p.posicao, marca), p) for p in cache[mundo] for marca in marcadores
                      if dist(p.posicao, marca) <= 6]
        return min(candidatas, key=lambda c: c[0])[1] if candidatas else None

    return encontrar


class Observacao:
    def __init__(self, saida, localizar):
        self.saida, self.localizar = saida, localizar
        self.decisao = "Lendo o diário recebido do GameServer."
        self.proxima_leitura = 0.0
        self.motor = None
        self.falhas_de_publicacao = 0
        self.treino = None

    def registrar_treino(self, etapa, dados):
        if etapa == "treino de EXP iniciado":
            self.treino = {}
        elif etapa == "retomada da missão pelo diário":
            self.treino = None
        if self.treino is None or etapa not in {
            "treino de EXP iniciado", "EXP confirmada após abate", "treino de EXP pendente", "nível de treino confirmado"
        }:
            return
        for campo in ("nivel", "nivel_alvo", "abates", "exp_faltante", "xp_por_minuto_observada",
                      "segundos_restantes_estimados"):
            if campo in dados:
                self.treino[campo] = dados[campo]

    def atualizar(self, motor=None, *, forcar=False):
        if motor is not None:
            self.motor = motor
        motor = self.motor
        if motor is None or not forcar and monotonic() < self.proxima_leitura:
            return
        mundo, posicao = motor.acoes.mundo_tabela, motor.acoes.posicao
        area, local = self.localizar(mundo, posicao)
        estado = {"utc": datetime.now(timezone.utc).isoformat(),
                  "personagem": motor.sessao.personagem.nome, "mundo": mundo, "area": area,
                  "local": local, "posicao": posicao, "missao": motor.missao,
                  "objetivo": motor.nome, "decisao": self.decisao,
                  "diario": motor.diario.snapshot()["ativas"], "treino": self.treino}
        self.proxima_leitura = monotonic() + .2
        try:
            substituir(self.saida, json.dumps(estado, ensure_ascii=False))
            self.falhas_de_publicacao = 0
        except OSError:
            # No Windows, a leitura do visor pode bloquear a troca do arquivo.
            # A próxima atualização publica a posição mais recente.
            self.falhas_de_publicacao += 1
            if self.falhas_de_publicacao == 5:
                print("Visor temporariamente indisponível. A sessão nativa continua.",
                      file=sys.stderr, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cliente", type=Path, required=True)
    parser.add_argument("--servidor", type=Path, required=True)
    parser.add_argument("--fonte", type=Path, required=True)
    parser.add_argument("--consulta", type=Path, required=True)
    parser.add_argument("--personagem", choices=PERSONAGENS_DE_PROVA, default="AgenteTeste2")
    parser.add_argument("--identidade", type=int, required=True)
    parser.add_argument("--prova", type=Path, required=True)
    parser.add_argument("--observacao", type=Path, required=True)
    parser.add_argument("--missoes", nargs="+", type=int)
    parser.add_argument("--todas-do-mapa", action="store_true")
    parser.add_argument("--treinar-para-missoes", action="store_true",
                        help="Ganhar a EXP necessária quando o nível for a única condição pendente")
    parser.add_argument("--limite-abates-treino", type=int,
                        help="Limite opcional para uma conferência curta do treino")
    parser.add_argument("--mapa", type=int, help="ID da área cuja lista de missões deve ser percorrida")
    parser.add_argument("--movimento-observado", action="store_true",
                        help="Usa confirmações de posição do GameServer compatível, sem medir sentando")
    parser.add_argument("--permitir-viagem", action="store_true")
    parser.add_argument("--reserva-zeni", type=int, default=0, help="Zeni mínimo que uma viagem deve preservar")
    parser.add_argument("--recompensa", action="append", default=[], metavar="MISSAO=ITEM",
                        help="ID do item escolhido para uma missão com recompensa selecionável")
    parser.add_argument("--conferir-persistencia", action="store_true")
    parser.add_argument("--conferir-item", type=int, action="append", default=[],
                        help="Confere a presença de um ID de item no login de verificação")
    parser.add_argument("--conferir-npc", type=int, action="append", default=[],
                        help="Testa a aproximação a um NPC da área carregada")
    parser.add_argument("--observar-rede-segundos", type=int, default=0,
                        help="Tempo de observação da rede após a conferência, sem ações de jogo")
    args = parser.parse_args()
    if not args.missoes and not args.todas_do_mapa:
        parser.error("informe --missoes ou --todas-do-mapa")
    if args.missoes and args.todas_do_mapa:
        parser.error("escolha apenas um modo de seleção de missões")
    if args.treinar_para_missoes and not args.todas_do_mapa:
        parser.error("--treinar-para-missoes exige --todas-do-mapa")
    if args.limite_abates_treino is not None and (not args.treinar_para_missoes or args.limite_abates_treino <= 0):
        parser.error("--limite-abates-treino exige treino habilitado e um limite positivo")
    if args.reserva_zeni < 0:
        parser.error("a reserva de Zeni deve ser não negativa")
    if args.conferir_item and not (args.conferir_persistencia and all(i > 0 for i in args.conferir_item)):
        parser.error("--conferir-item exige --conferir-persistencia e um ID positivo")
    if args.conferir_npc and not (args.conferir_persistencia and all(i > 0 for i in args.conferir_npc)):
        parser.error("--conferir-npc exige --conferir-persistencia e um ID positivo")
    if args.observar_rede_segundos and not (args.conferir_persistencia and args.observar_rede_segundos > 0):
        parser.error("--observar-rede-segundos exige --conferir-persistencia e um prazo positivo")
    escolhas = {}
    for escolha in args.recompensa:
        quest_id, _, item_id = escolha.partition("=")
        if not quest_id.isdecimal() or not item_id.isdecimal() or int(quest_id) <= 0 or int(item_id) <= 0:
            parser.error("especifique a recompensa como ID de missão=ID de item")
        if int(quest_id) in escolhas:
            parser.error("informe uma recompensa por missão")
        escolhas[int(quest_id)] = int(item_id)
    dados = args.servidor / "resource"
    tabelas = dados / "server_data/table/rdf"
    catalogo = carregar_catalogo(args.servidor, args.cliente, args.fonte)
    mundos = ler_mundos(tabelas / "Table_World_Data.rdf")
    campos = CamposDoMundo(PacoteLocal(args.cliente / "pack", "ter", chave_empacotador(args.fonte)))

    def localizar(mundo, posicao):
        area = campos.area(mundos[mundo], posicao[0], posicao[2]) if mundo in mundos else None
        return area, catalogo.mapas.get(area, {}).get("nome") or (f"Área {area}" if area else f"Mundo {mundo}")

    if args.mapa is not None and args.mapa not in catalogo.mapas:
        parser.error("o mapa solicitado está ausente do catálogo local")
    locais_npc = spawn_de_mundos(tabelas, mundos, campos, {}, "npc")
    raios_npc = ler_raios_npc(tabelas / "Table_NPC_Data.rdf")
    destinos, npcs_portal = carregar_portais(tabelas, locais_npc)
    premios = RecompensasDbo(tabelas)
    tabela_mercadores = tabelas / "Table_Merchant_Data.rdf"
    maquinas_mascote = {id_: (custo, locais_npc.get(id_, ())) for id_, custo in
                        ler_maquinas_mascote(tabelas / "Table_NPC_Data.rdf", tabela_mercadores).items()}
    fontes = {**catalogo.fontes, **premios.fontes, tabela_mercadores.name: digest(tabela_mercadores)}
    treinar = None
    if args.treinar_para_missoes:
        from consumiveis_dbo import ConsumiveisDBO
        from treino_dbo import TreinoDBO

        locais_mob = spawn_de_mundos(tabelas, mundos, campos, {}, "mob")
        treino = TreinoDBO(tabelas, locais_mob)

        def treinar(motor, nivel_alvo):
            consumiveis = ConsumiveisDBO(motor.acoes, motor.registrar)
            if not consumiveis.preparar():
                return False
            return treino.executar(motor, nivel_alvo, consumiveis=consumiveis, limite_abates=args.limite_abates_treino)
    pendencias_mapa = []
    pontos_mapa = carregar_monumentos(tabelas, localizar, pendencias=pendencias_mapa)
    observacao = Observacao(args.observacao, localizar)
    cred = os.environ.pop("AGENTE_DBO_CRED_TESTE", None)
    usuario, senha = cred.splitlines() if cred else (input("Conta do servidor de teste: "), getpass())
    with args.prova.open("x", encoding="utf-8") as saida:
        def registrar(etapa, **campos):
            registro = {"utc": datetime.now(timezone.utc).isoformat(), "etapa": etapa, **campos}
            saida.write(json.dumps(registro, ensure_ascii=False) + "\n")
            saida.flush()
            print(json.dumps(registro, ensure_ascii=True), flush=True)
            nome = observacao.motor.nome if observacao.motor else ""
            observacao.decisao = f"{nome} · {etapa}" if nome else etapa
            if "motivo" in campos:
                observacao.decisao += f". {campos['motivo']}"
            observacao.registrar_treino(etapa, campos)
            observacao.atualizar(forcar=True)

        sessao = None
        movimento = None
        try:
            if pendencias_mapa:
                registrar("catálogo de monumentos parcial", pendencias=pendencias_mapa)
            with SessaoDBO.de_cliente(args.cliente, timeout=20) as sessao, ExitStack() as recursos:
                sessao.autenticar(usuario, senha)
                ficha = sessao.entrar(args.personagem)
                if ficha.id != args.identidade or not ficha.tutorial_concluido:
                    raise ErroSessao("O lobby não confirmou a identidade ou o tutorial da ficha selecionada.")
                consulta = recursos.enter_context(
                    ConsultaPathEngine(args.consulta, args.servidor, manter_sessao=sessao.manter_jogo))
                memoria = recursos.enter_context(closing(MemoriaRota(args.prova.parent / "memoria-rota.sqlite")))
                area_atual, nome_area = localizar(sessao.mundo_tabela, sessao.posicao)
                area_selecionada = args.mapa if args.mapa is not None else area_atual

                def criar_rota(acoes):
                    def dentro_do_mapa(mundo, instancia, ponto):
                        return args.permitir_viagem or (area_selecionada is not None and
                                                       localizar(mundo, ponto)[0] == area_selecionada)

                    rota = RotaNativa(acoes, registrar, recursos=consulta, memoria=memoria, permitir=dentro_do_mapa,
                                     raios_npc=raios_npc)
                    portais = PortaisDBO(acoes, destinos, npcs_portal)
                    monumentos = MonumentosDBO(acoes, pontos_mapa)
                    observador_original = acoes.observador

                    def observar(quadro):
                        portais.observar(quadro)
                        monumentos.observar(quadro)
                        observador_original(quadro)

                    acoes.observador = observar
                    return TrajetoMissao(rota, portais, monumentos, localizar, registrar,
                                        permitir_viagem=args.permitir_viagem, reserva=args.reserva_zeni)

                motor = MotorMissoes(sessao, catalogo, dados / "ts/quests", criar_rota, registrar,
                                     observar=observacao.atualizar, permitir_viagem=args.permitir_viagem,
                                     buscar_pedra=leitor_de_pedras(tabelas),
                                     maquinas_mascote=maquinas_mascote,
                                     treinar=treinar,
                                     escolher_premio=lambda id_, premio, classe, nivel, ataque: premios.escolher(
                                         premio, classe, preferido=escolhas.get(id_), nivel=nivel, ataque=ataque))
                portais, monumentos = motor.rota.portais, motor.rota.monumentos
                if args.movimento_observado:
                    movimento = MovimentoObservado(motor.acoes)
                    motor.acoes.movimento_observado = movimento
                    amostra = movimento.amostrar(monotonic() + 3)
                    registrar("posição autoritativa disponível", posicao=amostra.posicao, estado=amostra.estado)
                motor.acoes.aguardar(lambda: portais.desbloqueados is not None and monumentos.reveladas is not None,
                                     timeout=0.75)
                registrar("entrada nativa confirmada", ficha=asdict(ficha), area=area_atual, local=nome_area,
                           origem_catalogo=fontes,
                           diario=motor.diario.snapshot()["ativas"],
                           ataque_observado=motor.acoes.ataque,
                           exp_atual=sessao.exp_inicial, exp_max=sessao.exp_max_inicial,
                           lp_atual=motor.acoes.lp, lp_max=motor.acoes.lp_max,
                           ep_atual=motor.acoes.ep, ep_max=motor.acoes.ep_max,
                           portais=sorted(portais.desbloqueados) if portais.desbloqueados is not None else None,
                           mapa_revelado=sorted(monumentos.reveladas) if monumentos.reveladas is not None else None)
                if args.conferir_persistencia:
                    concluidas = set(motor.diario.snapshot()["entregues_no_login"])
                    apuradas = [id_ for id_ in args.missoes or () if id_ in concluidas]
                    registrar("diário confirmado após novo login", missoes_entregues=apuradas)
                    if apuradas != args.missoes:
                        raise ErroSessao("Ainda há missão selecionada sem entrega persistida.")
                    if args.conferir_item:
                        itens = set(motor.acoes.itens.values())
                        encontrados = sorted(set(args.conferir_item) & itens)
                        registrar("itens confirmados após novo login", itens=encontrados)
                        if not set(args.conferir_item) <= itens:
                            raise ErroSessao("O servidor não carregou todos os itens solicitados na ficha.")
                    for id_npc in args.conferir_npc:
                        pontos = [(id_npc, p) for p in locais_npc.get(id_npc, ())
                                  if p["world_id"] == motor.acoes.mundo_tabela and p["map_id"] == area_atual]
                        if not pontos:
                            raise ErroSessao(f"O NPC {id_npc} não consta na área atual.")
                        registrar("conferindo aproximação ao NPC", npc=id_npc, origem=motor.acoes.posicao)
                        motor._alcancar_npc(pontos)
                    if args.observar_rede_segundos:
                        registrar("observando a conexão", duracao_segundos=args.observar_rede_segundos)
                        fim = monotonic() + args.observar_rede_segundos
                        while (restante := fim - monotonic()) > 0:
                            try:
                                motor.acoes.atualizar(restante)
                            except TimeoutError:
                                if monotonic() < fim:
                                    raise
                        registrar("observação da conexão concluída", duracao_segundos=args.observar_rede_segundos,
                                   lp_atual=motor.acoes.lp, lp_max=motor.acoes.lp_max,
                                   ep_atual=motor.acoes.ep, ep_max=motor.acoes.ep_max,
                                   ataque_observado=motor.acoes.ataque)
                else:
                    linhas = motor.executar(args.missoes, mapa=area_selecionada)
                    escolhas = [r for r in linhas if r["selecionada"]]
                    registrar("fim da sessão", entregues=sorted(motor.repetidas), pendentes=motor.pendentes,
                              missoes=[{"id": r["id"], "estado": r["estado"], "nivel": nivel_minimo_missao(r),
                                        "motivo": motor.pendentes.get(r["id"], r["motivo"])}
                                       for r in escolhas])
                    if args.missoes and not set(args.missoes) <= set(motor.diario.snapshot()["entregues"]):
                        raise ErroSessao("A sessão terminou com missões selecionadas em aberto.")
        except (OSError, ErroSessao, ValueError) as erro:
            registrar("sessão interrompida", motivo=str(erro))
            raise
        finally:
            if movimento is not None:
                saida.write(json.dumps({"utc": datetime.now(timezone.utc).isoformat(),
                                       "etapa": "medição da marcha",
                                       "amostras": movimento.amostras,
                                       "destinos_tentados": movimento.destinos_tentados,
                                       "paradas_confirmadas": movimento.paradas_confirmadas}, ensure_ascii=False) + "\n")
            if sessao is not None:
                utc, instante = datetime.now(timezone.utc), monotonic()
                for evento in sessao.telemetria_conexao():
                    ocorrido = utc - timedelta(seconds=instante - evento["instante_monotonico_ms"] / 1000)
                    saida.write(json.dumps({"utc": ocorrido.isoformat(), "etapa": "telemetria de rede", **evento},
                                           ensure_ascii=False) + "\n")


if __name__ == "__main__":
    main()
