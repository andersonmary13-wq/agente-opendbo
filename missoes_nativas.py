"""Planejamento e execução de gatilhos reconhecidos da versão local do DBO."""

from dataclasses import dataclass
from math import dist
from pathlib import Path
import struct

from acoes_dbo import (AcaoSemConfirmacao, AcoesDBO, AlvoForaDoAlcance, DerrotaSemConfirmacao, EQUIPAMENTO,
                       GU_ATTACK, GU_EXP, GU_ZENI, SLOT_SCOUTER, distancia_horizontal)
from diario_dbo import DiarioDBO, GU_AVATAR_QUEST_COMPLETE_INFO, GU_AVATAR_QUEST_PROGRESS_INFO
from Missoes.missoes import (Catalogo, escolher_proxima, ids, ids_npc, ler_trigger, listar_missoes,
                             nivel_minimo_missao, selecionar_grupo)
from portais_dbo import ViagemRecusada
from sessao_dbo import ErroSessao
from triggers_dbo import ABERTURA_DE_DIALOGO, CLIQUE_NPC, GatilhosDBO, QUEST, SEM_EVENTO, USO_SCOUTER


ACOES_DESCRITIVAS = {"CDboTSActRegQInfo", "CDboTSActOpenWindow", "CDboTSActNPCConv", "CDboTSActPCConv",
                   "CDboTSActOutMsg"}
CONDICOES_DE_OFERTA = {"CDboTSClickNPC", "CDboTSCheckLvl", "CDboTSCheckPCCls", "CDboTSCheckPCRace",
                       "CDboTSCheckClrQst"}
BIND_STONE = 13
TELEPORTE = 16
INDICES_DE_ITEM_VAZIOS = {-1, 0xFFFFFFFF}
GU_ITEM_CREATE = 5103
TAMANHO_GU_ITEM_CREATE = 137
GU_TS_PC_DIALOG_NFY = 5194
TIPO_DIALOGO_MAQUINA_MASCOTE = 1


class MissaoPendente(ErroSessao):
    """A versão ainda depende de uma condição ou ação sem implementação confirmada."""


@dataclass(frozen=True)
class PedraDeRetorno:
    tabela: int
    mundo: int
    posicao: tuple[float, float, float]


def _verificacao_de_item_sem_requisito(passo):
    props = passo.props
    return (passo.tipo == "CDboTSCheckQItem" and props.get("iidx") in INDICES_DE_ITEM_VAZIOS
            and props.get("icnt") == 0 and props.get("ct") in (0, 1))


def _remocao_sem_itens(passo):
    props = passo.props
    return (passo.tipo == "CDboTSActQItem" and props.get("type") == 1
            and all(props.get(f"iidx{i}", -1) in INDICES_DE_ITEM_VAZIOS for i in range(3)))


class MotorMissoes:
    def __init__(self, sessao, catalogo: Catalogo, pasta_triggers: Path, criar_rota, registrar,
                 *, observar=None, permitir_viagem=False, buscar_pedra=None, escolher_premio=None,
                 maquinas_mascote=None, treinar=None):
        self.sessao, self.catalogo, self.pasta_triggers = sessao, catalogo, pasta_triggers
        self.registrar, self.observar = registrar, observar
        self.permitir_viagem, self.buscar_pedra = permitir_viagem, buscar_pedra
        self.escolher_premio = escolher_premio
        self.maquinas_mascote = maquinas_mascote or {}
        self.treinar = treinar
        self.diario = DiarioDBO()
        self.acoes = AcoesDBO(sessao, observador=self._observar)
        self.gatilhos = GatilhosDBO(sessao, registrar, self.acoes)
        self.rota = criar_rota(self.acoes)
        self.roteiros = {}
        self.repetidas = set()
        self.pendentes = {}
        self.missao = None
        self.nome = ""
        self.mapa = None
        for opcode in (GU_AVATAR_QUEST_COMPLETE_INFO, GU_AVATAR_QUEST_PROGRESS_INFO):
            self.acoes.observar(sessao.aguardar(opcode))

    def _observar(self, quadro):
        self.diario.observar(quadro)
        if self.observar:
            self.observar(self)

    def _entrada_catalogo(self, quest_id):
        try:
            return self.catalogo.missoes[quest_id]
        except KeyError as exc:
            raise MissaoPendente(f"Missão {quest_id} indisponível no catálogo da instalação.") from exc

    def _roteiro(self, quest_id):
        if quest_id not in self.roteiros:
            ficha = self._entrada_catalogo(quest_id)
            root = ler_trigger((self.pasta_triggers / ficha["fonte"]).read_bytes())
            grupo = selecionar_grupo(root)
            pares = [(p.props.get("cid"), p) for p in grupo.filhos if "cid" in p.props]
            passos = dict(pares)
            if root.props.get("tid") != quest_id or len(passos) != len(pares) or 0 not in passos:
                raise MissaoPendente(f"O grafo {quest_id} tem identidade ou contêineres ambíguos.")
            self.diario.registrar_roteiro(root)
            self.roteiros[quest_id] = passos
        return self.roteiros[quest_id]

    def _estado(self):
        ficha = self.sessao.personagem
        x, y, z = self.acoes.posicao
        return {
            "nivel": self.acoes.nivel or ficha.nivel, "raca_flag": 1 << ficha.raca, "classe_flag": 1 << ficha.classe,
            "mundo_id": self.acoes.mundo_tabela, "posicao": {"x": x, "y": y, "z": z},
            "missoes": self.diario.snapshot(),
        }

    def executar(self, selecionadas, *, mapa=None):
        self.mapa = mapa
        for quest_id in selecionadas or ():
            self._roteiro(quest_id)
        while True:
            estado = self._estado()
            linhas = listar_missoes(self.catalogo, estado, mapa, selecionadas, self.permitir_viagem,
                                    self.repetidas)
            # Um objetivo pronto pode exigir conversar antes que o servidor crie a oferta de prêmio.
            candidatas = []
            for linha in linhas:
                if not linha["selecionada"] or linha["id"] in self.pendentes:
                    continue
                ativa = next((q for q in estado["missoes"]["ativas"] if q["id"] == linha["id"]), None)
                reconhecida = ativa is not None and linha["estado"] in ("pronta", "em_andamento")
                if reconhecida and not linha["proxima_acao"]:
                    linha = {**linha, "proxima_acao": {"tipo": "reler_etapa_nativa"}}
                candidatas.append(linha)
            seguinte = escolher_proxima(candidatas, estado, por_nivel=selecionadas is None)
            if seguinte is None:
                if selecionadas is None and self.treinar:
                    nivel_alvo = self._faixa_que_falta(linhas, estado)
                    if nivel_alvo is not None and self.treinar(self, nivel_alvo):
                        continue
                return linhas
            if selecionadas is None:
                nivel = nivel_minimo_missao(seguinte)
                pendentes_antes = [linha for linha in linhas
                                   if linha["selecionada"] and nivel_minimo_missao(linha) < nivel
                                   and linha["estado"] in {"pendente", "disponivel", "em_andamento", "pronta"}]
                if pendentes_antes:
                    self.registrar("cronograma aguardando missões de nível inferior", nivel=nivel,
                                   pendentes=[{"id": linha["id"], "nivel": nivel_minimo_missao(linha),
                                               "motivo": self.pendentes.get(linha["id"], linha["motivo"])}
                                              for linha in pendentes_antes])
                    return linhas
            try:
                self.executar_missao(seguinte["id"])
            except MissaoPendente as erro:
                self.pendentes[seguinte["id"]] = str(erro)
                self.registrar("missão pendente", missao=seguinte["id"], motivo=str(erro))

    def _faixa_que_falta(self, linhas, estado):
        fila = [linha for linha in linhas if linha["selecionada"]]
        if any(linha["estado"] in {"pendente", "disponivel", "em_andamento", "pronta"} for linha in fila):
            return None
        bloqueadas = {linha["id"]: nivel_minimo_missao(linha) for linha in fila
                      if linha["estado"] == "bloqueada" and nivel_minimo_missao(linha) > estado["nivel"]}
        for nivel in sorted(set(bloqueadas.values())):
            futuras = listar_missoes(self.catalogo, {**estado, "nivel": nivel}, self.mapa,
                                     None, self.permitir_viagem, self.repetidas)
            if any(bloqueadas.get(linha["id"]) == nivel and linha["estado"] in {"pendente", "disponivel"}
                   and linha["proxima_acao"] is not None for linha in futuras):
                return nivel
        return None

    def _npc(self, passo):
        permitido = ids_npc([passo])
        if not permitido:
            return None
        for npcs in ("npc_inicio", "npc_entrega", "npc_intermediario"):
            referencias = self._entrada_catalogo(self.missao)[npcs]
            locais = [(npc["id"], p) for npc in referencias if npc["id"] in permitido
                      for p in npc["posicoes"] if p["world_id"] == self.acoes.mundo_tabela
                      and (self.permitir_viagem or self.mapa is None or p["map_id"] == self.mapa)]
            if locais:
                break
        if not locais:
            raise MissaoPendente("O catálogo não localizou o NPC deste contêiner na área permitida.")
        return self._alcancar_npc(locais)

    def _alcancar_npc(self, locais):
        def ponto(posicao):
            return posicao["x"], posicao["y"], posicao["z"]

        ids_locais = {id_npc for id_npc, _ in locais}

        def observado():
            return min((o for o in self.acoes.objetos.values()
                        if o.tipo == "npc" and o.tblidx in ids_locais and o.vivo),
                       key=lambda o: distancia_horizontal(self.acoes.posicao, o.posicao), default=None)

        self.acoes.aguardar(lambda: observado() is not None, timeout=0.25)
        npc = observado()
        if npc is None:
            id_npc, lugar = min(locais, key=lambda item: dist(self.acoes.posicao, ponto(item[1])))
            self.registrar("indo ao NPC", missao=self.missao, npc=id_npc, alvo=ponto(lugar),
                           fonte="posição de aparição do emulador")
            self.rota.aproximar_npc(ponto(lugar), id_npc)
            if not self.acoes.aguardar(lambda: observado() is not None, timeout=10):
                raise MissaoPendente("O servidor ainda não mostrou o NPC na área alcançada.")
            npc = observado()

        for _ in range(3):
            if npc is None:
                break
            if not self.rota.esta_ao_lado_do_npc(npc.posicao, npc.tblidx):
                self.registrar("indo ao NPC", missao=self.missao, npc=npc.tblidx, alvo=npc.posicao,
                               fonte="posição observada no servidor")
            self.rota.aproximar_npc(npc.posicao, npc.tblidx)
            npc = observado()
            if npc is not None and self.rota.esta_ao_lado_do_npc(npc.posicao, npc.tblidx):
                break
        if npc is None or not self.rota.esta_ao_lado_do_npc(npc.posicao, npc.tblidx):
            raise MissaoPendente("O NPC saiu da área observada ou permaneceu fora do alcance.")
        self.acoes.selecionar(npc)
        self.registrar("NPC observado ao alcance", missao=self.missao, npc=npc.tblidx, posicao=self.acoes.posicao,
                       posicao_npc=npc.posicao, distancia=round(dist(self.acoes.posicao, npc.posicao), 2))
        return npc

    def _ativos(self):
        return {row["id"]: row for row in self.diario.snapshot()["ativas"]}

    def _combate(self, objetivo):
        ids_monstros = set(objetivo.get("monstros", ()))
        esperado = objetivo["slot"]
        if not ids_monstros or not 0 <= esperado < 4:
            raise MissaoPendente("O grupo de monstros ou o contador deste objetivo é desconhecido.")
        def atual():
            row = self._ativos().get(self.missao, {})
            if row.get("container_id") == 100 and not row.get("event_values"):
                return objetivo["quantidade"]
            if (row.get("event_container"), row.get("event_action")) != (objetivo["container_id"],
                                                                          objetivo["action_id"]):
                return None
            return row["event_values"][esperado]
        if not self.acoes.aguardar(lambda: atual() is not None, timeout=8):
            raise MissaoPendente("O servidor ainda não registrou o contador da missão.")
        excluidos = set()
        regioes = [p for p in self._entrada_catalogo(self.missao)["marcadores"]
                   if p["world_id"] == self.acoes.mundo_tabela
                   and (self.permitir_viagem or self.mapa is None or p["map_id"] == self.mapa)]
        regioes.sort(key=lambda p: (p["x"] - self.acoes.posicao[0]) ** 2 + (p["z"] - self.acoes.posicao[2]) ** 2)
        while atual() < objetivo["quantidade"]:
            alvos = [o for o in self.acoes.objetos.values() if o.tipo == "mob" and o.vivo
                     and o.tblidx in ids_monstros and o.handle not in excluidos and o.estado not in (0, 1)]
            if not alvos:
                if not regioes:
                    raise MissaoPendente("Nenhum monstro do objetivo foi observado nas regiões disponíveis.")
                alvo = regioes.pop(0)
                self.registrar("buscando monstros no marcador do emulador", missao=self.missao, alvo=alvo)
                self.rota.chegar((alvo["x"], None, alvo["z"]), tolerancia=2.5)
                self.acoes.atualizar(timeout=5)
                continue
            mob = min(alvos, key=lambda o: dist(o.posicao, self.acoes.posicao))
            antes = atual()
            derrotou = self._perseguir_alvo(mob.handle)
            excluidos.add(mob.handle)
            if not derrotou:
                continue
            if not self.acoes.aguardar(lambda: atual() is not None and atual() > antes, timeout=8):
                raise ErroSessao("A derrota observada não avançou o contador do servidor.")
            self.registrar("abate confirmado no diário", missao=self.missao, alvo=mob.tblidx,
                           atual=atual(), total=objetivo["quantidade"])

    def _perseguir_alvo(self, handle, *, verificar_risco=None, antes_de_atacar=None, pode_perseguir=None):
        def alvo_permitido():
            alvo = self.acoes.objetos.get(handle)
            if alvo is None or not alvo.vivo:
                return None
            pode_ir = getattr(self.rota, "permite_posicao", None)
            if pode_ir is not None and not pode_ir(alvo.posicao):
                return None
            if pode_perseguir is not None and not pode_perseguir(alvo):
                self.registrar("perseguição encerrada no limite de treino", alvo=alvo.tblidx, posicao=alvo.posicao)
                return None
            return alvo

        for _ in range(3):
            mob = alvo_permitido()
            if mob is None:
                return False
            if verificar_risco:
                verificar_risco()
            alcance = getattr(self.acoes, "alcance_ataque", None) if verificar_risco else None
            limite = min(3.0, alcance + 0.45) if alcance is not None else 3.0
            if dist(self.acoes.posicao, mob.posicao) > limite:
                chegar = getattr(self.rota, "perseguir", self.rota.chegar)
                chegar(mob.posicao, tolerancia=min(1.0, alcance) if alcance is not None else 2.2)
                if alvo_permitido() is None:
                    return False
            try:
                opcoes = {"verificar_risco": verificar_risco} if verificar_risco else {}
                if antes_de_atacar and antes_de_atacar(handle):
                    return True
                self.acoes.atacar(handle, ate_derrotar=True, timeout_inicio=7, **opcoes)
            except AlvoForaDoAlcance:
                self.registrar("alvo mudou de posição, recalculando aproximação", missao=self.missao,
                               alvo=mob.tblidx)
                continue
            except AcaoSemConfirmacao as erro:
                if erro.opcode != GU_ATTACK:
                    raise
                self.registrar("ataque sem confirmação, reavaliando alvos", missao=self.missao,
                               alvo=mob.tblidx, motivo=str(erro))
                return False
            except DerrotaSemConfirmacao as erro:
                self.registrar("derrota sem confirmação, reavaliando alvos", missao=self.missao,
                               alvo=mob.tblidx, motivo=str(erro))
                return False
            return True
        return False

    def _cumprir_abates(self):
        objetivos = self._entrada_catalogo(self.missao)["objetivos"]
        if not objetivos or any(o["tipo"] != "matar" for o in objetivos):
            raise MissaoPendente("A condição de evento exige um objetivo ainda não suportado.")
        for objetivo in objetivos:
            self._combate(objetivo)

    def _abrir_dialogo_mascote(self):
        mundo = self.acoes.mundo_tabela
        area, _ = self.rota.localizar(mundo, self.acoes.posicao)
        locais = [(id_, p) for id_, (_, posicoes) in self.maquinas_mascote.items() for p in posicoes
                  if p["world_id"] == mundo and p["map_id"] == area]
        if area is None or not locais:
            raise MissaoPendente("Não há máquina de mascote em Zeni carregada para esta área.")
        npc = self._alcancar_npc(locais)
        if dist(self.acoes.posicao, npc.posicao) > 3.0 or self.rota.localizar(mundo, npc.posicao)[0] != area:
            raise MissaoPendente("A máquina de mascote está fora do alcance do diálogo.")
        tarifa, _ = self.maquinas_mascote[npc.tblidx]
        self.registrar("menu da máquina de mascote aberto na sessão sem janela", missao=self.missao, npc=npc.tblidx,
                       opcoes=["Sortear", "Sair"], escolha="Sair", preco_sorteio=tarifa,
                       zeni_saldo=self.rota.portais.zeni)
        return ABERTURA_DE_DIALOGO, TIPO_DIALOGO_MAQUINA_MASCOTE

    def _condicao(self, passo, npc_inicial):
        for evento in passo.filhos:
            if _verificacao_de_item_sem_requisito(evento):
                continue
            if evento.tipo == "CDboTSCheckSToCEvt":
                self._cumprir_abates()
            elif evento.tipo == "CDboTSScouterUse":
                if npc_inicial not in self.acoes.objetos:
                    raise MissaoPendente("O alvo do Scouter deixou de ser observado.")
                item = self.acoes.itens.get((EQUIPAMENTO, SLOT_SCOUTER))
                poder = self.acoes.scouter(npc_inicial)
                self.registrar("análise Scouter aceita", missao=self.missao, poder=poder)
                return USO_SCOUTER, item
            elif evento.tipo == "CDboTSBindStone" and self.buscar_pedra:
                pedra = self.buscar_pedra(self.acoes.mundo_tabela, self._entrada_catalogo(self.missao))
                if pedra is None:
                    raise MissaoPendente("O marcador da missão não corresponde a uma Pedra de Popo.")
                self.rota.chegar(pedra.posicao, tolerancia=2.0)
                confirmacao = self.acoes.registrar_pedra(pedra.tabela, pedra.posicao)
                self.registrar("Pedra de Popo registrada", missao=self.missao, pedra=pedra.tabela,
                               posicao=self.acoes.posicao, confirmacao=confirmacao)
                return BIND_STONE, 0xFFFFFFFF
            elif evento.tipo == "CDboTSTeleport":
                origens = {npc["id"] for npc in self._entrada_catalogo(self.missao)["npc_inicio"]}
                try:
                    self.rota.exercitar_teletransporte(origens)
                except ViagemRecusada as erro:
                    raise MissaoPendente(str(erro)) from erro
                return TELEPORTE, 0xFFFFFFFF
            elif evento.tipo == "CDboTSDialogOpen" and evento.props.get("dotype") == TIPO_DIALOGO_MAQUINA_MASCOTE:
                return self._abrir_dialogo_mascote()
            else:
                raise MissaoPendente(f"Condição ainda não implementada: {evento.tipo}.")
        return SEM_EVENTO, 0xFFFFFFFF

    def _transicao(self, passo, npc_inicial, *, escolha=None):
        tipo = passo.tipo
        evento, dado = SEM_EVENTO, 0xFFFFFFFF
        portal = None
        if tipo == "CDboTSContStart":
            if any(cond.tipo not in CONDICOES_DE_OFERTA for cond in passo.filhos):
                raise MissaoPendente("A oferta exige uma condição inicial ainda não suportada.")
            npc = self._npc(passo)
            if npc is None:
                raise MissaoPendente("O início do gatilho precisa de um evento além de falar com NPC.")
            evento, dado, npc_inicial = CLIQUE_NPC, npc.tblidx, npc.handle
            destino = passo.props.get("yeslnk")
        elif tipo == "CDboTSContProposal":
            if passo.props.get("ds") == 1:
                self.registrar("proposta do roteiro sem janela", missao=self.missao)
            destino = passo.props.get("oklnk")
        elif tipo == "CDboTSContUnifiedNarration" and passo.props.get("oklnk") == passo.props.get("cancellnk"):
            self.registrar("narração com uma única saída", missao=self.missao)
            destino = passo.props.get("oklnk")
        elif tipo == "CDboTSContGAct":
            for acao in passo.filhos:
                if acao.tipo == "CDboTSActPortal":
                    if not self.permitir_viagem:
                        raise MissaoPendente("A missão pede teleporte e a opção de viagem está desativada.")
                    portal = acao.props
                elif acao.tipo == "CDboTSActSToCEvt":
                    if acao.props.get("etype") not in (0, 1):
                        raise MissaoPendente("O roteiro usa um evento de servidor ainda não suportado.")
                elif acao.tipo not in ACOES_DESCRITIVAS and not _remocao_sem_itens(acao):
                    raise MissaoPendente(f"Ação de gatilho ainda não implementada: {acao.tipo}.")
            destino = passo.props.get("nextlnk")
        elif tipo == "CDboTSContGCond":
            evento, dado = self._condicao(passo, npc_inicial)
            destino = passo.props.get("yeslnk")
        elif tipo == "CDboTSContReward":
            premios = self._entrada_catalogo(self.missao)["recompensas"]
            premio = next((r for r in premios if r["container_id"] == passo.props["cid"]), None)
            if premio is None or (premio.get("opcoes") and escolha is None):
                raise MissaoPendente("A recompensa depende de uma seleção válida nas tabelas locais.")
            for condicao in passo.filhos:
                if condicao.tipo == "CDboTSClickNPC" or _verificacao_de_item_sem_requisito(condicao):
                    continue
                if condicao.tipo != "CDboTSCheckSToCEvt":
                    raise MissaoPendente(f"Condição de recompensa ainda não implementada: {condicao.tipo}.")
                self._cumprir_abates()
            npc = self._npc(passo)
            if npc is None:
                raise MissaoPendente("A oferta de recompensa não tem NPC verificável.")
            evento, dado = CLIQUE_NPC, npc.tblidx
            destino = passo.props.get("nextlnk")
        elif tipo == "CDboTSContEnd" and passo.props.get("type") == 1:
            destino = 255
        else:
            raise MissaoPendente(f"Contêiner ainda não suportado: {tipo}.")
        if not isinstance(destino, int):
            raise MissaoPendente(f"A próxima etapa do contêiner {passo.props['cid']} não é conhecida.")
        return destino, evento, dado, portal, npc_inicial

    def executar_missao(self, quest_id):
        passos = self._roteiro(quest_id)
        self.missao, self.nome = quest_id, self._entrada_catalogo(quest_id)["nome"]
        if quest_id in self.diario.snapshot()["entregues"] and not self._entrada_catalogo(quest_id)["repetivel"]:
            return
        estado = self.diario.snapshot()
        ativa = self._ativos().get(quest_id) or next(
            (q for q in estado["provisorias"] if q["id"] == quest_id), {})
        cid = ativa.get("container_id", 0)
        self.registrar("retomada da missão pelo diário", missao=quest_id, nome=self.nome, container=cid,
                       posicao=self.acoes.posicao, estado=ativa)
        visitados = set()
        npc_inicial = antes_premio = premio = escolha_premio = None
        while cid != 255:
            if cid in visitados or cid not in passos:
                raise MissaoPendente(f"O caminho em {cid} está ausente ou precisa de uma regra de repetição.")
            visitados.add(cid)
            passo = passos[cid]
            parametros = (0xFFFFFFFF,) * 4
            escolha = None
            if passo.tipo == "CDboTSContReward":
                premio = next((r for r in self._entrada_catalogo(self.missao)["recompensas"]
                               if r["container_id"] == cid), None)
                if premio is not None and premio.get("opcoes") and self.escolher_premio:
                    ficha = self.sessao.personagem
                    ataque = self.acoes.ataque
                    nivel = self.acoes.nivel or ficha.nivel
                    escolha, opcoes = self.escolher_premio(quest_id, premio, ficha.classe, nivel, ataque)
                    if escolha is None:
                        opcoes_legiveis = ", ".join(map(str, opcoes)) or "nenhuma opção reconhecida"
                        raise MissaoPendente(f"A recompensa aguarda uma escolha de item. Opções: {opcoes_legiveis}.")
                    escolha_premio = escolha
                    parametros = escolha.parametros()
                    self.registrar("escolha de recompensa", missao=quest_id, item=escolha.item,
                                   classe=ficha.classe, nivel=nivel, ataque_observado=ataque, motivo=escolha.motivo)
            proximo, evento, dado, portal, npc_inicial = self._transicao(passo, npc_inicial, escolha=escolha)
            if proximo != 255 and proximo not in passos:
                raise MissaoPendente(f"O roteiro não descreve o destino {proximo}.")
            antes = self.acoes.sequencia
            if passo.tipo == "CDboTSContReward":
                antes_premio = antes
            self.gatilhos.confirmar(QUEST, quest_id, cid, proximo, evento, dado, parametros)
            for acao in passo.filhos:
                if acao.tipo == "CDboTSActOutMsg":
                    mensagem = acao.props["idx"]
                    texto_id = struct.pack("<I", mensagem)
                    self.acoes.resposta(GU_TS_PC_DIALOG_NFY, antes, lambda c: c == texto_id)
                    self.registrar("mensagem de missão confirmada", missao=quest_id, texto=mensagem)
            if portal:
                destino = tuple(float(portal[k]) for k in ("px", "py", "pz"))
                chegada = self.acoes.confirmar_teleporte(antes, int(portal["widx"]), destino)
                self.registrar("teleporte confirmado", missao=quest_id, destino=chegada)
            cid = proximo
        self.repetidas.add(quest_id)
        if premio is not None:
            self._confirmar_recompensa(quest_id, antes_premio, premio, escolha_premio)
        self.registrar("missão concluída no protocolo", missao=quest_id, nome=self.nome)

    def _confirmar_recompensa(self, quest_id, antes, dados, escolha=None):
        handle = struct.pack("<I", self.acoes.handle)
        premio = {}
        for opcode, campo, offset, minimo in ((GU_EXP, "exp_adquirida", 12, 16),
                                              (GU_ZENI, "zeni_saldo", 4, 8)):
            chave = "exp_base" if opcode == GU_EXP else "zeni_base"
            if dados.get(chave):
                quadro = self.acoes.resposta(opcode, antes, lambda c: len(c) >= minimo and c[:4] == handle,
                                            timeout=12)
                premio[campo] = struct.unpack_from("<I", quadro.corpo, offset)[0]
        if escolha is not None:
            char_id = self.sessao.personagem.id
            self.acoes.resposta(GU_ITEM_CREATE, antes, lambda corpo: len(corpo) == TAMANHO_GU_ITEM_CREATE
                                and struct.unpack_from("<II", corpo, 12) == (escolha.item, char_id)
                                and corpo[22] == escolha.quantidade)
            premio.update(item=escolha.item, quantidade=escolha.quantidade)
        self.registrar("recompensa recebida", missao=quest_id, **premio)
