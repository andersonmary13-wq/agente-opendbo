"""Planejamento por estado observado e controle da sessão do painel."""

from __future__ import annotations

import copy
import hashlib
import json
import math
import time
from dataclasses import dataclass
from pathlib import Path

from navegacao import Area, Memoria, Patrulha
from ponte import Estado, Ponte, substituir


PADRAO = {
    "modo": "farm_zeni",
    "raio": 32,
    "mapa": None,
    "missoes_todas": True,
    "selecionadas": [],
    "sair_do_mapa": False,
    "saque": {"filtro": "todos", "qualidades": [1, 2, 3, 4, 5], "zeni": True, "identificar_incerto": False},
    "comercio": {"sair_da_area": False, "vender_ids": [], "reserva_zeni": 0, "pocoes": {}},
}

ROTULOS_ESTADOS = {
    "disponivel": "Disponível",
    "em_andamento": "Em andamento",
    "pronta": "Pronta para entregar",
    "entregue": "Entregue",
    "bloqueada": "Bloqueada",
}


def posicao(entidade: dict) -> tuple[float, float]:
    return float(entidade["x"]), float(entidade["z"])


def ler_json(caminho: Path, padrao):
    try:
        return json.loads(caminho.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return padrao


class Perfis:
    def __init__(self, caminho: Path):
        self.caminho = caminho
        self.dados = ler_json(caminho, {})
        self.escopo = ""

    def _chave(self, cid: int) -> str:
        return f"{self.escopo}/{cid}" if self.escopo else str(cid)

    def carregar(self, cid: int) -> dict:
        base = copy.deepcopy(PADRAO)
        salvo = self.dados.get(self._chave(cid), {})
        for chave, valor in salvo.items():
            if isinstance(valor, dict) and isinstance(base.get(chave), dict):
                base[chave].update(valor)
            else:
                base[chave] = valor
        return base

    def salvar(self, cid: int, configuracao: dict) -> None:
        self.dados[self._chave(cid)] = copy.deepcopy(configuracao)
        substituir(self.caminho, json.dumps(self.dados, ensure_ascii=False, indent=2))


@dataclass
class Movimento:
    origem: tuple[float, float]
    destino: tuple[float, float]
    ultimo: tuple[float, float]
    progresso_em: float
    seq: int
    inicio: float


@dataclass
class Acao:
    seq: int
    nome: str
    args: tuple
    motivo: str
    instante: float
    base: dict


class Agente:
    def __init__(self, ponte: Ponte, pasta: Path):
        self.ponte = ponte
        self.pasta = pasta
        pasta.mkdir(parents=True, exist_ok=True)
        self.perfis = Perfis(pasta / "perfis.json")
        self.memoria = Memoria(pasta / "rotas.sqlite3")
        self.fase = "parado"
        self.frase = "Entre no mapa no cliente de teste."
        self.estado: Estado | None = None
        self.config = copy.deepcopy(PADRAO)
        self.contexto = None
        self.patrulha: Patrulha | None = None
        self.movimento: Movimento | None = None
        self.acao: Acao | None = None
        self.chave_servidor = "pc-teste"
        self.arquivo_transacao = pasta / "transacao-pendente.json"
        self.resolver = {} if hasattr(ponte, "listar_personagens") else ler_json(self.arquivo_transacao, {})
        self.objetivo_teste = None
        self.objetivo_nome = ""
        self.objetivos = []
        self.catalogo = None
        self.catalogo_itens = {}
        self.catalogo_usos = {}
        self.roteiro_tutorial = None
        self.menu_quest = None
        self.repetidas: set[int] = set()
        self.entregues_sessao: set[int] = set()
        self.entregues_base: set[int] = set()
        self.ignorados: dict[int, float] = {}
        self.saque_visto: set[tuple[int, str]] = set()
        self.falhas_rota = 0
        self.hora_inicio = 0.0
        self.tempo_ativo = 0.0
        self.iniciou_intervalo = None
        self.ultima_amostra_recursos = None
        self.estatisticas = {"chegadas": 0, "bloqueios": 0, "parado_s": 0.0,
                             "zeni": 0, "vendas": 0, "gastos": 0, "equipamentos": 0}

    def registrar(self, objetivo: str, observacao: dict, decisao: str, motivo: str, resultado="") -> None:
        if self.estado:
            _, cid, mundo, mapa, instante = self.estado.chave
        else:
            cid, mundo, mapa, instante = None, None, None, None
        registro = {
            "data": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "servidor": self.chave_servidor,
            "personagem_id": cid, "mundo": mundo, "mapa": mapa, "instancia": instante,
            "objetivo": objetivo, "observacao": observacao, "decisao": decisao,
            "motivo": motivo, "resultado": resultado,
        }
        with (self.pasta / "decisoes.jsonl").open("a", encoding="utf-8") as arquivo:
            arquivo.write(json.dumps(registro, ensure_ascii=False) + "\n")

    def vincular_instalacao(self, server_id: str) -> None:
        if self.fase in {"rodando", "armado"} and server_id != self.chave_servidor:
            raise RuntimeError("Pare a execução antes de trocar de servidor.")
        self.chave_servidor = server_id
        self.perfis.escopo = server_id
        chave = hashlib.sha256(server_id.encode("utf-8")).hexdigest()[:24]
        self.arquivo_transacao = self.pasta / f"transacao-{chave}.json"
        self.resolver = ler_json(self.arquivo_transacao, {})

    def informar(self, mensagem: str, acao: str = "", resultado="") -> None:
        if mensagem == self.frase:
            return
        self.frase = mensagem
        if acao:
            observacao = {"posicao": self.estado.ponto} if self.estado else {}
            self.registrar(self.objetivo_nome or self.config["modo"], observacao, acao, mensagem, resultado)

    def iniciar(self, config: dict, teste: tuple[float, float] | None = None) -> bool:
        estado = self.ponte.ler()
        if estado is None:
            self.informar("Aguardando um personagem no cliente de teste com a ponte ativa.")
            return False
        if self.fase in {"rodando", "armado"}:
            return False
        self.estado = estado
        self.config = copy.deepcopy(config)
        self.contexto = estado.chave
        if self.config.get("mapa") not in (None, estado.chave[3]):
            self.informar("Entre no mapa selecionado para marcar o centro da área.")
            return False
        centro = self.config.get("centro") if self.config.get("mapa") == estado.chave[3] else None
        if not centro:
            centro = list(estado.ponto)
        self.config.update(centro=centro, mapa=estado.chave[3])
        area = Area(tuple(centro), min(150, max(8, float(config["raio"]))))
        if not area.contem(estado.ponto):
            self.informar("O personagem está fora da área escolhida. Marque um novo centro ou volte à área.")
            return False
        if teste and not area.contem(teste):
            self.informar("O ponto de verificação fica fora do raio escolhido.")
            return False
        mundo_tabela = estado.dados.get("world_table_id", estado.chave[2])
        servidor_id = estado.dados.get("server_id", "pc-teste")
        self.patrulha = Patrulha(area, self.memoria, str(estado.dados.get("map_version", "opendbo-local-06")),
                                 f"{servidor_id}/{mundo_tabela}/{estado.chave[3]}")
        self.perfis.salvar(estado.chave[1], self.config)
        self.objetivo_teste = teste
        self.objetivo_nome = "Trajeto de verificação" if teste else ""
        self.movimento = self.acao = None
        self.falhas_rota = 0
        self.ignorados.clear()
        self.saque_visto.clear()
        self.repetidas.clear()
        self.entregues_sessao.clear()
        self.entregues_base = set(estado.dados.get("completed_quests") or ())
        self.hora_inicio = time.monotonic()
        self.tempo_ativo = 0.0
        self.iniciou_intervalo = None
        self.ultima_amostra_recursos = None
        self.estatisticas = dict.fromkeys(self.estatisticas, 0)
        self.fase = "armado"
        self.informar("Volte à janela do jogo para iniciar com o personagem verificado.", "iniciar")
        return True

    def _enviar_parada(self) -> None:
        if self.estado and self.estado.atualizado:
            try:
                self.ponte.enviar(self.estado, "stop")
            except (OSError, ValueError, RuntimeError):
                pass
        self.movimento = None
        if self.acao and not self.resolver:
            self.acao = None

    def pausar(self, motivo="Pausado pelo jogador. O controle foi liberado.") -> None:
        self._encerrar_intervalo()
        self._enviar_parada()
        self.fase = "pausado"
        self.informar(motivo, "pausar")

    def retomar(self) -> bool:
        atual = self.ponte.ler()
        if atual is None or not self.contexto:
            self.informar("Aguardando o cliente para reler personagem, mapa e transações.")
            return False
        if atual.chave[1:4] != self.contexto[1:4]:
            self.informar("O personagem ou mapa mudou. Inicie uma nova sessão nesta área.")
            return False
        self.estado, self.contexto = atual, atual.chave
        self.fase = "armado"
        self.informar("Estado relido. Volte à janela do jogo para retomar.", "retomar")
        return True

    def parar(self, motivo="Parado. O controle foi liberado.") -> None:
        self._encerrar_intervalo()
        self._enviar_parada()
        self.fase = "parado"
        self.informar(motivo, "parar")

    def atualizar(self) -> Estado | None:
        atual = self.ponte.ler()
        if atual:
            self.estado = atual
        if self.fase not in {"rodando", "armado"}:
            return atual
        if atual is None:
            if self.fase == "rodando":
                self.pausar("O estado do cliente ficou indisponível. Retome após a reconexão.")
            return atual
        if atual.chave != self.contexto:
            self.pausar("A sessão, personagem ou mapa mudou. Aguardando releitura antes de continuar.")
            return atual
        if not atual.focado:
            if self.fase == "rodando":
                self.pausar("O jogo perdeu o foco. O movimento foi interrompido.")
            return atual
        if self.fase == "armado":
            self.fase = "rodando"
            self.iniciou_intervalo = time.monotonic()
            self.informar("Personagem e mapa conferidos. Iniciando a busca.", "verificar", "confirmado")
        try:
            self._passo(atual)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as erro:
            self.pausar(f"A ação foi interrompida. {erro}")
        return atual

    def _encerrar_intervalo(self) -> None:
        if self.iniciou_intervalo is not None:
            self.tempo_ativo += time.monotonic() - self.iniciou_intervalo
            self.iniciou_intervalo = None

    def segundos_ativos(self) -> float:
        if self.iniciou_intervalo is None:
            return self.tempo_ativo
        return self.tempo_ativo + time.monotonic() - self.iniciou_intervalo

    def _passo(self, estado: Estado) -> None:
        if self.patrulha is None:
            return
        if self.resolver and not self._conciliar(estado):
            self.pausar("Há uma transação sem confirmação. Confira a bolsa e o saldo antes de retomar.")
            return
        self.patrulha.observar(estado.ponto)
        if not self.patrulha.area.contem(estado.ponto):
            self.pausar("O personagem saiu do raio. Volte para a área antes de retomar.")
            return
        if estado.personagem.get("lp", 1) == 0:
            self.pausar("O personagem está sem LP. Aguardando retorno ao mapa.")
            return
        if self.acao and self._acompanhar_acao(estado):
            return
        if self.movimento and self._acompanhar_movimento(estado):
            if self.objetivo_teste or self.config["modo"] == "missoes" or not self._alvo_proximo(estado):
                return
            self.movimento = None
        if self.fase != "rodando":
            return
        if self.objetivo_teste:
            if math.dist(self.objetivo_teste, estado.ponto) < 3:
                self.parar("Chegada confirmada pelas coordenadas do personagem.")
                return
            if not self._mover(estado, self.objetivo_teste, "Seguindo para o ponto escolhido dentro do raio."):
                self.pausar("Falta um trecho alcançável até o ponto de verificação.")
        elif self.config["modo"] == "missoes":
            if not (estado.dados.get("tutorial") or {}).get("active") or not self._tutorial(estado):
                self._missoes(estado)
        else:
            self._farm(estado)

    def _acompanhar_movimento(self, estado: Estado) -> bool:
        m = self.movimento
        agora = time.monotonic()
        resultado = estado.resultado
        if int(resultado.get("seq", 0)) == m.seq and resultado.get("status") in {"rejected", "blocked", "error"}:
            motivo = resultado.get("reason", "rota_recusada")
            if motivo in {"fora_de_foco", "expired", "not_focused", "window_not_focused", "focus_lost"}:
                self.pausar("O cliente interrompeu o movimento após a mudança de foco ou estado.")
                return True
            evidencia = "colisao_geometrica" if motivo in {
                "collision", "terrain_blocked", "collision_on_segment", "ground_too_steep",
            } else motivo
            self._falhou_movimento(m, evidencia)
            return False
        if math.dist(estado.ponto, m.destino) < 2.1 and math.dist(estado.ponto, m.origem) >= 1.2:
            self.patrulha.registrar(m.origem, m.destino, True, "chegada_observada")
            self.registrar(self.objetivo_nome, {"origem": m.origem, "destino": m.destino,
                           "posicao": estado.ponto, "segundos": round(agora - m.inicio, 2)},
                           "mover", "Chegada observada pelo cliente.", "confirmado")
            self.estatisticas["chegadas"] += 1
            self.falhas_rota = 0
            self.movimento = None
            return False
        if math.dist(estado.ponto, m.ultimo) > 0.7:
            m.ultimo, m.progresso_em = estado.ponto, agora
        if agora - m.progresso_em > 2.8:
            if estado.dados.get("loading") or estado.dados.get("in_combat"):
                m.progresso_em = agora
                return True
            self.estatisticas["parado_s"] += round(agora - m.progresso_em, 2)
            self._falhou_movimento(m, "sem_deslocamento")
            return False
        return True

    def _falhou_movimento(self, movimento: Movimento, motivo: str) -> None:
        self.patrulha.registrar(movimento.origem, movimento.destino, False, motivo)
        self.registrar(self.objetivo_nome, {"origem": movimento.origem, "destino": movimento.destino},
                       "replanejar", motivo, "trecho bloqueado temporariamente")
        self.estatisticas["bloqueios"] += 1
        self.movimento = None
        self.falhas_rota += 1
        if self.falhas_rota >= 6:
            self.pausar("Nenhum dos últimos trechos avançou. O registro da rota foi salvo.")

    def _mover(self, estado: Estado, destino: tuple[float, float], motivo: str) -> bool:
        if self.fase != "rodando":
            return False
        destino = self.patrulha.area.limitar(destino)
        rota = self.patrulha.rota(estado.ponto, destino)
        if not rota:
            return False
        proximo = rota[0]
        if math.dist(estado.ponto, proximo) < 2.1 and len(rota) > 1:
            proximo = rota[1]
        if math.dist(estado.ponto, proximo) < 0.8:
            return False
        seq = self.ponte.enviar(estado, "move", *proximo, *self._limites(estado))
        agora = time.monotonic()
        self.movimento = Movimento(estado.ponto, proximo, estado.ponto, agora, seq, agora)
        self.informar(motivo, "mover")
        return True

    def _limites(self, estado: Estado) -> tuple:
        return (*self.patrulha.area.centro, self.patrulha.area.raio, estado.chave[3])

    def _alvos(self, estado: Estado) -> list[dict]:
        agora = time.monotonic()
        candidatos = []
        for item in estado.dados.get("entities", []):
            if item.get("kind") != "monster" or item.get("dead") or item.get("lp", 0) <= 0:
                continue
            if self.ignorados.get(int(item["id"]), 0) > agora:
                continue
            if self.patrulha.area.contem(posicao(item)):
                candidatos.append(item)
        return sorted(candidatos, key=lambda item: math.dist(estado.ponto, posicao(item)))

    def _alvo_proximo(self, estado: Estado) -> bool:
        return any(math.dist(estado.ponto, posicao(item)) < 5 for item in self._alvos(estado))

    def _farm(self, estado: Estado) -> None:
        try:
            from Politicas.politicas import decidir
        except ImportError:
            decidir = None
        normal = self._normalizar(estado)
        politica = decidir(normal, self.config) if decidir else {}
        if politica and politica.get("acao") not in {"aguardar_estado", "explorar", "atacar", "aproximar_alvo"}:
            if self._politica(estado, politica):
                return
        if not self._alvo_proximo(estado) and self._buscar_saque(estado, normal):
            return
        alvos = self._alvos(estado)
        preferido = (politica.get("argumentos") or {}).get("alvo_id")
        if preferido is not None:
            alvos.sort(key=lambda item: item["id"] != preferido)
        for alvo in alvos:
            self.objetivo_nome = alvo.get("name") or f"Monstro {alvo.get('table_id', alvo['id'])}"
            distancia = math.dist(estado.ponto, posicao(alvo))
            alcance = float(alvo.get("attack_range", 2.5))
            if distancia > alcance:
                if self._mover(estado, posicao(alvo), f"Indo atrás de {self.objetivo_nome} dentro da área."):
                    return
                self.ignorados[int(alvo["id"])] = time.monotonic() + 30
                continue
            else:
                self._agir(estado, "attack", (int(alvo["id"]),),
                           f"Atacando {self.objetivo_nome} ao alcance.", {"alvo": int(alvo["id"]), "lp": alvo["lp"]})
            return
        setor = self.patrulha.explorar(estado.ponto)
        if setor is None:
            self.pausar("Os setores restantes estão sem uma rota conhecida na área atual.")
        else:
            self.objetivo_nome = "Exploração da área"
            self._mover(estado, setor, "Explorando um setor da área escolhida em busca de monstros.")

    def _normalizar(self, estado: Estado) -> dict:
        c = estado.personagem
        saida = {
            "personagem": {"id": c["id"], "classe_id": c.get("class_id"), "raca_id": c.get("race_id"),
                           "perfil": c.get("profile", "dbo"),
                           "nivel": c.get("level"), **{k:c.get(k) for k in ("lp","lp_max","ep","ep_max","zeni")}},
            "tempo_ms": estado.dados["timestamp_ms"], "sessao": estado.chave[0], "em_foco": estado.focado,
            "observacao_id": estado.dados["timestamp_ms"],
            "alvos": [
                {"id": m["id"], "id_tabela": m.get("table_id"), "lp": m.get("lp"),
                 "distancia": math.dist(estado.ponto, posicao(m)),
                 "na_area": True, "alcancavel": bool(self.patrulha.rota(estado.ponto, posicao(m))),
                 "linha_livre": m.get("line_of_sight") is True,
                 "em_alcance_basico": math.dist(estado.ponto, posicao(m)) <= m.get("attack_range", 2.5),
                 "hostil": True, "vivo": True} for m in self._alvos(estado)
            ],
        }
        bolsa = estado.dados.get("inventory")
        if isinstance(bolsa, list):
            saida["bolsa"] = {"completa": True, "vagas": estado.dados.get("free_slots"),
                              "itens": [self._item(i) for i in bolsa]}
            saida.update(self._consumiveis(bolsa))
        elif isinstance(bolsa, dict):
            saida["bolsa"] = bolsa
        saida["saque"] = self._drops(estado)
        if isinstance(estado.dados.get("buffs"), list):
            saida["efeitos"] = [{"id": b["id"], "ativo": b.get("active") is True,
                                "restante_ms": b.get("remaining_ms")} for b in estado.dados["buffs"]]
        if isinstance(estado.dados.get("skills"), list):
            saida["habilidades"] = [self._habilidade(i) for i in estado.dados["skills"]]
        saida["combate"] = self._combate(estado)
        if isinstance(estado.dados.get("shop"), dict):
            saida["comercio"] = self._lojista(estado, estado.dados["shop"])
        return saida

    def _item(self, item: dict) -> dict:
        id_tabela = item.get("table_id")
        ficha = self.catalogo_itens.get(id_tabela, {})
        return {**ficha, **item, "id_item": id_tabela, "id_tabela": id_tabela, "id_pilha": item.get("id"),
                "quantidade": item.get("quantity", 1), "qualidade": item.get("quality_id"),
                "equipado": item.get("equipped"), "identificado": item.get("identified"),
                "favorito": item.get("favorite"), "bloqueado": item.get("locked"),
                "missao": item.get("quest_item", ficha.get("tipo") == "missao"),
                "protecoes_confirmadas": item.get("protections_known") is True,
                "classificacao_confirmada": item.get("identified") is True and bool(ficha),
                "vendavel": item.get("sell_allowed") is True,
                "preco_venda_unit": item.get("sell_price")}

    def _habilidade(self, habilidade: dict) -> dict:
        tipo = habilidade.get("active_type")
        papel = "buff" if tipo == 5 else "dano" if tipo in (0, 1) else "outro"
        return {"id": habilidade["id"], "papel": papel, "habilitada": habilidade.get("ready") is True,
                "alvo": "proprio" if papel == "buff" else "inimigo",
                "efeito_id": habilidade["id"], "alcance": habilidade.get("range"),
                "custo_lp": habilidade.get("lp_cost"), "custo_ep": habilidade.get("ep_cost"),
                "recarga_restante_ms": habilidade.get("cooldown_ms"), "area": habilidade.get("max_targets", 1) > 1}

    def _consumiveis(self, bolsa) -> dict:
        p = []
        recargas = {}
        for i in bolsa:
            cd = i.get("cooldown_ms")
            grupo = i.get("shared_cooldown_flags")
            if isinstance(grupo, int) and isinstance(cd, int):
                recargas[grupo] = max(recargas.get(grupo, 0), cd)
            ficha = self.catalogo_itens.get(i.get("table_id")) or {}
            uso = self.catalogo_usos.get(ficha.get("id_uso")) or {}
            for recurso, restauracao in (("lp", i.get("restore_lp")), ("ep", i.get("restore_ep"))):
                if isinstance(restauracao, (int, float)) and restauracao > 0 and not i.get("equipped"):
                    p.append({"id": i["id"], "recurso": recurso, "estoque": i.get("quantity", 0),
                              "habilitado": i.get("identified") is True, "efeito": "imediato",
                              "restaura": restauracao, "grupo_recarga": grupo, "recarga_restante_ms": cd,
                              "recarga_base_ms": uso.get("recarga_base_ms"), "ativacao_ms": uso.get("ativacao_ms")})
        return {"consumiveis": p, "recargas_consumiveis": recargas}

    def _combate(self, estado: Estado) -> dict:
        c = estado.personagem
        resultado = dict(estado.dados.get("combat") or {})
        resultado.setdefault("alvo_atual_id", estado.dados.get("target_id"))
        anterior = self.ultima_amostra_recursos
        self.ultima_amostra_recursos = (estado.dados["timestamp_ms"], estado.chave, c["lp"], c["ep"])
        if anterior and anterior[1] == estado.chave:
            segundos = (estado.dados["timestamp_ms"] - anterior[0]) / 1000
            if 0.1 <= segundos <= 7:
                for pos, chave in ((2, "lp"), (3, "ep")):
                    delta = c[chave] - anterior[pos]
                    resultado[f"{chave}_perda_s"] = max(0, -delta / segundos)
                    resultado[f"{chave}_natural_s"] = max(0, delta / segundos) if not self.acao else 0
        return resultado

    def _lojista(self, estado: Estado, loja: dict) -> dict:
        selecionado = loja.get("npc_id")
        autorizado = bool(loja.get("open") and selecionado)
        ofertas = [{"id_item": o["table_id"], "id_oferta": o["id"], "preco_unit": o.get("price"),
                    "cabe_quantidade": o.get("max_stack", 1) if estado.dados.get("free_slots", 0) > 0 else 0,
                    "disponivel": o.get("price") is not None} for o in loja.get("offers", [])]
        return {"sincronizado": loja.get("zeni") == estado.personagem.get("zeni"),
                "mercador": {"id": selecionado, "autorizado": autorizado, "na_area": autorizado,
                             "aberto": autorizado, "ofertas": ofertas}}

    def _drops(self, estado: Estado) -> list[dict]:
        saida = []
        for item in estado.dados.get("entities", []):
            if item.get("kind") not in {"drop","zeni"} or item.get("dead"):
                continue
            if not self.patrulha.area.contem(posicao(item)) or self.ignorados.get(item["id"], 0) > time.monotonic():
                continue
            filho = self._item(item)
            if item["kind"] == "zeni":
                filho["tipo"] = "zeni"
            distancia = math.dist(estado.ponto, posicao(item))
            if item.get("identified") is not True and item["kind"] != "zeni":
                filho["tipo"] = None
            filho.update(disponivel=True, na_area=True, alcancavel=distancia <= 1.9,
                         distancia=distancia, equipamento=filho.get("tipo") == "equipamento")
            saida.append(filho)
        return saida

    def _buscar_saque(self, estado: Estado, normal: dict) -> bool:
        from Politicas.politicas import classificar_saque
        regra = dict(self.config["saque"])
        if self.config["modo"] == "farm_zeni":
            regra["coletar_ids"] = self.config["comercio"]["vender_ids"]
        for item in sorted(normal["saque"], key=lambda i: i["distancia"]):
            tomada, motivo = classificar_saque(item, normal["personagem"], regra, modo=self.config["modo"])
            marca = item["id"], tomada
            if marca not in self.saque_visto:
                self.saque_visto.add(marca)
                self.registrar("Saque", {"drop_id": item["id"], "tipo": item.get("tipo"),
                               "qualidade": item.get("qualidade")}, tomada, motivo)
            if tomada == "ignorar" or (item.get("tipo") != "zeni" and estado.dados.get("free_slots", 0) <= 0):
                continue
            if item["distancia"] > 1.9:
                if self._mover(estado, posicao(item), f"Indo recolher o saque. {motivo}"):
                    return True
            else:
                return self._politica(estado, {"acao": "recolher", "argumentos": {"drop_id": item["id"]},
                                                "motivo": motivo})
        return False

    def _politica(self, estado: Estado, p: dict) -> bool:
        nome = p.get("acao")
        args = p.get("argumentos") or {}
        motivo = p.get("motivo", "")
        comandos = {
            "usar_habilidade": ("skill", ("habilidade_id", "alvo_id")),
            "usar_pocao": ("use_item", ("item_id",)),
            "recolher": ("loot", ("drop_id",)), "comprar": ("shop_buy", ("id_oferta", "quantidade")),
            "vender": ("shop_sell", ("id_pilha", "quantidade")),
        }
        if nome in {"pausar", "aguardar_transacao", "recuar", "aguardar", "buscar_mercador"}:
            if nome == "aguardar":
                self.informar(motivo, nome)
            else:
                self.pausar(motivo)
            return True
        if nome not in comandos:
            return False
        comando, campos = comandos[nome]
        if comando in {"shop_buy", "shop_sell"}:
            args = {**args, "quantidade": (args.get("transacao") or {}).get("quantidade")}
        capacidades = estado.dados.get("capabilities", ("move", "attack", "stop", "interact", "loot"))
        if comando not in capacidades or any(args.get(k) is None for k in campos):
            self.pausar(f"{motivo} A ponte ainda não confirma essa ação.")
            return True
        if comando == "loot":
            drop = next((e for e in estado.dados.get("entities", []) if e["id"] == args["drop_id"]), None)
            if drop is None:
                return False
            args = {**args, "saldo": estado.personagem.get("zeni", 0), "table_id": drop.get("table_id"),
                    "tipo": drop.get("kind"), "equipamento": self._item(drop).get("tipo") == "equipamento",
                    "quantidade": self._quantidade_item(estado, drop.get("table_id"))}
        elif comando == "skill":
            skill = next((s for s in estado.dados.get("skills", []) if s["id"] == args["habilidade_id"]), {})
            args = {**args, "recarga_antes": skill.get("cooldown_ms"), "ep_antes": estado.personagem.get("ep")}
        elif comando == "use_item":
            item = next((s for s in estado.dados.get("inventory", []) if s["id"] == args["item_id"]), {})
            args = {**args, "quantidade_antes": item.get("quantity", 0), "recarga_antes": item.get("cooldown_ms")}
        self._agir(estado, comando, tuple(args[k] for k in campos), motivo, args)
        return True

    def _agir(self, estado: Estado, nome: str, args: tuple, motivo: str, base: dict) -> None:
        if self.fase != "rodando":
            return
        transacao = nome in {"shop_buy", "shop_sell"} or (
            nome == "dialog_confirm" and base.get("tipo") == "entregar_missao")
        if transacao:
            self.resolver = {"acao": nome, "args": args, "base": base, "sessao": estado.chave[0],
                             "personagem": estado.chave[1], "server_id": self.chave_servidor}
            if hasattr(self.ponte, "reservar"):
                self.resolver["seq"] = self.ponte.reservar(estado)
            substituir(self.arquivo_transacao, json.dumps(self.resolver))
        limites = self._limites(estado) if nome in {"attack", "target", "interact", "loot"} else ()
        opcoes = {"sequencia": self.resolver["seq"]} if transacao and "seq" in self.resolver else {}
        seq = self.ponte.enviar(estado, nome, *args, *limites, **opcoes)
        self.acao = Acao(seq, nome, args, motivo, time.monotonic(), base)
        if transacao:
            self.resolver["seq"] = seq
            substituir(self.arquivo_transacao, json.dumps(self.resolver))
        self.informar(motivo, nome)

    def _acompanhar_acao(self, estado: Estado) -> bool:
        acao = self.acao
        resultado = estado.resultado
        mesmo = int(resultado.get("seq", 0)) == acao.seq
        recusado = mesmo and resultado.get("status") in {"rejected", "error", "blocked"}
        decorrido = time.monotonic() - acao.instante
        if acao.nome == "attack":
            alvo = next((e for e in estado.dados.get("entities", []) if e.get("id") == acao.base["alvo"]), None)
            if alvo and (alvo.get("lp", acao.base["lp"]) < acao.base["lp"] or alvo.get("dead")):
                self.registrar(self.objetivo_nome, {"alvo": acao.base["alvo"], "lp_antes": acao.base["lp"],
                               "lp_depois": alvo.get("lp")}, acao.nome, acao.motivo, "dano observado")
                self.acao = None
                if alvo.get("dead") or alvo.get("lp") == 0:
                    self.ignorados[acao.base["alvo"]] = time.monotonic() + 15
                return False
            if recusado or decorrido >= 4.5:
                self.ignorados[acao.base["alvo"]] = time.monotonic() + 35
                self._enviar_parada()
                self.informar("A aproximação não confirmou dano. Procurando outro alvo alcançável.", "reavaliar")
                return False
            return True
        dialogo = estado.dados.get("dialog") or {}
        if acao.nome == "interact" and dialogo.get("target_id") == acao.args[0] and dialogo.get("kind"):
            self.acao = None
            return False
        if acao.nome == "dialog_choose" and dialogo.get("epoch") != acao.args[0] and dialogo.get("epoch"):
            self.acao = None
            return False
        if acao.nome == "dialog_confirm":
            qid = acao.base["quest_id"]
            if self._quest_confirmada(estado, acao.base):
                if acao.base.get("tipo") == "entregar_missao":
                    self.entregues_sessao.add(qid)
                    self.repetidas.add(qid)
                self.registrar(self.objetivo_nome, {"quest_id": qid}, acao.nome, acao.motivo, "diário atualizado")
                self.acao = None
                return False
        if acao.nome == "loot":
            diferenca = int(estado.personagem.get("zeni", 0)) - int(acao.base.get("saldo", 0))
            bolsa_atual = self._quantidade_item(estado, acao.base.get("table_id"))
            saiu = not any(e.get("id") == acao.args[0] for e in estado.dados.get("entities", []))
            moeda = acao.base.get("tipo") == "zeni"
            confirmado = diferenca > 0 if moeda else bolsa_atual > acao.base.get("quantidade", 0)
            if saiu and confirmado:
                self.estatisticas["zeni"] += max(0, diferenca) if moeda else 0
                self.estatisticas["equipamentos"] += int(bool(acao.base.get("equipamento") and bolsa_atual > acao.base["quantidade"]))
                self.registrar(self.objetivo_nome, {"zeni": diferenca, "quantidade_depois": bolsa_atual},
                               "loot", acao.motivo, "confirmado")
                self.acao = None
                return False
        if acao.nome == "skill":
            skill = next((s for s in estado.dados.get("skills", []) if s.get("id") == acao.args[0]), {})
            novo_cd, cd = skill.get("cooldown_ms"), acao.base.get("recarga_antes")
            if mesmo and (isinstance(novo_cd, int) and isinstance(cd, int) and novo_cd > cd
                          or estado.personagem.get("ep", 0) < (acao.base.get("ep_antes") or 0)):
                self.registrar(self.objetivo_nome, {"habilidade": acao.args[0], "recarga": novo_cd},
                               "skill", acao.motivo, "efeito ou recarga observada")
                self.acao = None
                return False
        if acao.nome == "use_item":
            itens = estado.dados.get("inventory")
            if isinstance(itens, list):
                entrada = next((i for i in itens if i.get("id") == acao.args[0]), {})
                if mesmo and int(entrada.get("quantity", 0)) < acao.base.get("quantidade_antes", 0):
                    self.registrar(self.objetivo_nome, {"pilha": acao.args[0], "restante": entrada.get("quantity", 0)},
                                   "use_item", acao.motivo, "consumo observado")
                    self.acao = None
                    return False
        if recusado or decorrido > 5:
            self.acao = None
            if acao.nome == "loot":
                self.ignorados[int(acao.args[0])] = time.monotonic() + 45
                self.registrar(self.objetivo_nome, {"drop_id": acao.args[0]}, "loot",
                               "A mudança no saldo ou na bolsa não foi confirmada.", "não confirmado")
                return False
            self.pausar("A ação não teve confirmação no jogo. O agente aguardará uma releitura.")
            return True
        if mesmo and resultado.get("status") == "confirmed":
            self.acao = None
            return False
        return True

    def _conciliar(self, estado: Estado) -> bool:
        if (self.resolver.get("personagem") != estado.chave[1] or
                self.resolver.get("server_id", "pc-teste") != estado.dados.get("server_id", "pc-teste")):
            return False
        r = estado.dados.get("transaction") or {}
        if self.resolver.get("acao") == "dialog_confirm":
            base = self.resolver["base"]
            if self._quest_confirmada(estado, base):
                self.entregues_sessao.add(base["quest_id"])
                self.repetidas.add(base["quest_id"])
                self.registrar(self.objetivo_nome, {"quest_id": base["quest_id"]}, "entregar_missao",
                               "Histórico e diário relidos.", "confirmado")
                self.resolver = {}
                self.acao = None
                substituir(self.arquivo_transacao, "{}")
                return True
        if (self.resolver.get("seq") and r.get("seq") == self.resolver["seq"] and
                self.resolver.get("sessao") == estado.chave[0] and r.get("status") in {"confirmed", "rejected"}):
            if r["status"] == "confirmed":
                tx = self.resolver.get("base", {}).get("transacao") or {}
                if tx and not self._saldo_e_pilha_confirmados(estado, tx):
                    return False
                for chave in ("zeni", "vendas", "gastos", "equipamentos"):
                    self.estatisticas[chave] += int(r.get(chave, 0))
            self.registrar(self.objetivo_nome, {"transacao": r}, self.resolver["acao"],
                           "Resultado conciliado com o cliente.", r["status"])
            self.resolver = {}
            self.acao = None
            substituir(self.arquivo_transacao, "{}")
            return True
        tx = self.resolver.get("base", {}).get("transacao") or {}
        if self.resolver.get("seq") and tx and self._saldo_e_pilha_confirmados(estado, tx):
            quantidade = int(tx["quantidade"])
            valor = quantidade * int(tx["preco_unit"])
            chave = "vendas" if self.resolver["acao"] == "shop_sell" else "gastos"
            self.estatisticas[chave] += valor
            self.registrar(self.objetivo_nome, {"saldo": estado.personagem["zeni"], "transacao": tx},
                           self.resolver["acao"], "Saldo e pilha reconciliados.", "confirmado")
            self.resolver = {}
            self.acao = None
            substituir(self.arquivo_transacao, "{}")
            return True
        if self.acao and time.monotonic() - self.acao.instante < 5:
            return True
        return False

    def _saldo_e_pilha_confirmados(self, estado: Estado, transacao: dict) -> bool:
        return (isinstance(estado.dados.get("inventory"), list)
                and estado.personagem.get("zeni") == transacao.get("saldo_esperado")
                and self._quantidade_item(estado, transacao.get("id_item")) == transacao.get("quantidade_esperada"))

    def _quest_confirmada(self, estado: Estado, base: dict) -> bool:
        qid = base.get("quest_id")
        ativas = estado.dados.get("quests")
        if not isinstance(ativas, list):
            return False
        ativa = next((q for q in ativas if q.get("id") == qid), None)
        if base.get("tipo") == "aceitar_missao":
            if ativa is None:
                return False
            anterior = base.get("container_antes")
            atual = ativa.get("container_id")
            return (not base.get("ativa_antes") or
                    (isinstance(anterior, int) and isinstance(atual, int) and atual != anterior))
        if base.get("tipo") != "entregar_missao" or ativa is not None:
            return False
        if not base.get("entregue_antes") and estado.dados.get("quests_known") is True:
            return qid in (estado.dados.get("completed_quests") or ())
        premio = base.get("recompensa_zeni", 0)
        return bool(premio and base.get("saldo_antes") is not None
                    and estado.personagem.get("zeni") == base["saldo_antes"] + premio)

    def atualizar_missoes(self, estado: Estado, config: dict) -> list:
        if self.catalogo is None:
            linhas = estado.dados.get("mission_listing")
            if not isinstance(linhas, list):
                return []
            escolhidas = None if config.get("missoes_todas") else set(config.get("selecionadas", []))
            return [q for q in linhas if isinstance(q, dict) and q.get("id") is not None
                    and (escolhidas is None or q["id"] in escolhidas)]
        try:
            from Missoes.missoes import listar_missoes
        except ImportError:
            return []
        c = estado.personagem
        bruto = estado.dados.get("quests") or {}
        ativos = bruto.get("ativas", []) if isinstance(bruto, dict) else [q for q in bruto if isinstance(q, dict)]
        entregues = estado.dados.get("completed_quests")
        diario = dict(bruto) if isinstance(bruto, dict) else {}
        diario.update(ativas=ativos)
        if isinstance(entregues, list) and estado.dados.get("quests_known") is True:
            diario.update(entregues=entregues, entregues_conhecidas=True)
        dialogo = estado.dados.get("dialog") or {}
        ofertas = [o.get("id") for o in dialogo.get("options", []) if o.get("enabled") is True]
        if dialogo.get("kind") == "proposal":
            ofertas.append(dialogo.get("quest_id"))
        diario["disponiveis"] = [i for i in ofertas if isinstance(i, int)]
        dados = {
            "nivel": c.get("level"), "raca_flag": c.get("race_flag"), "classe_flag": c.get("class_flag"),
            "mundo_id": estado.chave[2], "mapa_id": estado.chave[3],
            "posicao": {"x": c["x"], "y": c.get("y", 0), "z": c["z"]},
            "missoes": diario, "entities": estado.dados.get("entities", []),
        }
        selecionadas = None if config.get("missoes_todas") else config.get("selecionadas", [])
        return listar_missoes(self.catalogo, dados, config.get("mapa") or estado.chave[3], selecionadas,
                              config.get("sair_do_mapa", False), self.repetidas)

    def _missoes(self, estado: Estado) -> None:
        self.objetivos = self.atualizar_missoes(estado, self.config)
        try:
            from Missoes.missoes import escolher_proxima
        except ImportError:
            self.pausar("Catálogo de missões indisponível.")
            return
        c = estado.personagem
        proxima = escolher_proxima(self.objetivos, {"nivel": c.get("level", 1),
                                                   "entities": estado.dados.get("entities", [])})
        if not proxima:
            self.parar("Sem outra missão elegível observada. Confira os motivos na lista.")
            return
        self.objetivo_nome = proxima.get("nome") or f"Missão {proxima['id']}"
        passo = proxima.get("proxima_acao") or {}
        lugar = passo.get("alvo") or {}
        npc_id = lugar.get("npc_id", lugar.get("table_id", passo.get("npc_id")))
        if self._dialogo_missao(estado, proxima["id"], passo.get("tipo")):
            return
        if passo.get("tipo") == "procurar_monstro":
            tabelas = passo.get("table_ids") or [passo.get("table_id")]
            alvos = [a for a in self._alvos(estado) if a.get("table_id") in tabelas]
            for a in alvos:
                if math.dist(estado.ponto, posicao(a)) <= float(a.get("attack_range", 2.5)):
                    self._agir(estado, "attack", (a["id"],), f"Atacando {a.get('name', 'o alvo')} para a missão.",
                               {"alvo": a["id"], "lp": a["lp"]})
                    return
                if self._mover(estado, posicao(a), "Aproximando do monstro indicado no diário."):
                    return
            referencia = self._local_missao(lugar, estado)
            if referencia is None:
                ativa = next((q for q in estado.dados.get("quests", []) if isinstance(q, dict)
                              and q.get("id") == proxima["id"]), {})
                ponto_diario = ativa.get("position") or {}
                if ativa.get("next_world_table_id") == estado.dados.get("world_table_id"):
                    referencia = self._local_missao(ponto_diario, estado)
            if referencia is not None and math.dist(estado.ponto, referencia) > 10:
                if self._mover(estado, referencia, "Indo à região dos monstros marcada no diário."):
                    return
            setor = self.patrulha.explorar(estado.ponto)
            if setor and self._mover(estado, setor, "Procurando na área o monstro indicado no diário."):
                return
            self.pausar("Monstro do objetivo ainda indisponível dentro da área escolhida.")
            return
        npc = next((e for e in estado.dados.get("entities", [])
                    if e.get("kind") == "npc" and e.get("table_id") == npc_id), None)
        destino = posicao(npc) if npc else self._local_missao(lugar, estado)
        if destino and math.dist(estado.ponto, destino) > 3.2:
            if self._mover(estado, destino, f"Indo ao local indicado para {self.objetivo_nome}."):
                return
        elif npc and "interact" in estado.dados.get("capabilities", ("interact",)):
            self._agir(estado, "interact", (npc["id"],), f"Abrindo o diálogo de {self.objetivo_nome}.", {})
            return
        self.pausar(f"{self.objetivo_nome}. {proxima.get('motivo') or 'A etapa ainda não foi confirmada no cliente.'}")

    def _local_missao(self, lugar: dict, estado: Estado) -> tuple | None:
        if lugar.get("mapa_id", lugar.get("map_id")) not in (None, estado.chave[3]):
            return None
        p = lugar.get("posicao") or lugar
        if p.get("x") is None or p.get("z") is None:
            return None
        destino = posicao(p)
        return destino if all(map(math.isfinite, destino)) and self.patrulha.area.contem(destino) else None

    def _dialogo_missao(self, estado: Estado, quest_id: int, tipo: str) -> bool:
        dialogo = estado.dados.get("dialog") or {}
        epoch = dialogo.get("epoch")
        if not epoch:
            return False
        opcoes = [o for o in dialogo.get("options", []) if o.get("id") == quest_id and o.get("enabled") is True]
        if opcoes and "dialog_choose" in estado.dados.get("capabilities", []):
            self._agir(estado, "dialog_choose", (epoch, opcoes[0]["index"]),
                       f"Selecionando {self.objetivo_nome} na lista do NPC.", {"quest_id": quest_id})
            return True
        permitido = dialogo.get("quest_id") == quest_id and dialogo.get("can_confirm") is True
        if permitido and "dialog_confirm" in estado.dados.get("capabilities", []):
            anterior = next((q for q in estado.dados.get("quests", []) if isinstance(q, dict)
                             and q.get("id") == quest_id), {})
            tipo = {"proposal": "aceitar_missao", "reward": "entregar_missao"}.get(dialogo.get("kind"), tipo)
            self._agir(estado, "dialog_confirm", (epoch, quest_id),
                       f"Confirmando {self.objetivo_nome} no diálogo observado.",
                       {"quest_id": quest_id, "tipo": tipo, "ativa_antes": bool(anterior),
                        "container_antes": anterior.get("container_id"),
                        "entregue_antes": quest_id in (estado.dados.get("completed_quests") or ()),
                        "saldo_antes": estado.personagem.get("zeni"), "recompensa_zeni": anterior.get("reward_zeni", 0)})
            return True
        else:
            self.pausar("O NPC abriu um diálogo que precisa de confirmação do jogador.")
        return True

    def _tutorial(self, estado: Estado) -> bool:
        self.objetivo_nome = "Tutorial do DBO"
        if self.roteiro_tutorial is None:
            self.pausar("O roteiro de Kame House ainda não foi carregado.")
            return True
        from Missoes.tutorial import planejar_tutorial
        roteiro = planejar_tutorial(self.roteiro_tutorial, estado.dados)
        passo = roteiro.get("acao") or {}
        if roteiro["estado"] == "inativo":
            return False
        if roteiro["estado"] == "pendente":
            self.pausar(roteiro["motivo"])
            return True
        if not passo:
            self.informar(roteiro["motivo"], "tutorial")
            return True
        tipo = passo.get("tipo")
        if tipo == "move" and passo.get("x") is not None and passo.get("z") is not None:
            if self._mover(estado, posicao(passo), roteiro["motivo"]):
                return True
        elif tipo in {"npc", "attack", "tutorial_selecionar_monstro"}:
            categoria = "npc" if tipo == "npc" else "monster"
            entidade = next((e for e in estado.dados.get("entities", []) if e.get("kind") == categoria
                             and e.get("table_id") == passo.get("table_id") and not e.get("dead")), None)
            if entidade:
                alcance = 3.0 if categoria == "npc" else entidade.get("attack_range", 2.5)
                if math.dist(estado.ponto, posicao(entidade)) > alcance:
                    if self._mover(estado, posicao(entidade), roteiro["motivo"]):
                        return True
                else:
                    comando = "interact" if categoria == "npc" else ("attack" if tipo == "attack" else "target")
                    self._agir(estado, comando, (entidade["id"],), roteiro["motivo"],
                               {"alvo": entidade["id"], "lp": entidade.get("lp")})
                    return True
        self.pausar(f"{roteiro['motivo']}. A etapa ainda precisa de um controle verificável.")
        return True

    @staticmethod
    def _quantidade_item(estado: Estado, tabela) -> int:
        if tabela is None or not isinstance(estado.dados.get("inventory"), list):
            return 0
        return sum(int(i.get("quantity", 0)) for i in estado.dados["inventory"] if i.get("table_id") == tabela)

    def fechar(self) -> None:
        if self.fase in {"rodando", "armado"}:
            self.parar()
        self.memoria.close()
