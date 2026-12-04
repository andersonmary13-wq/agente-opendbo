"""Percorre o tutorial humano e a sua primeira missão no OpenDBO local."""

from __future__ import annotations

import argparse
from dataclasses import asdict
from datetime import datetime, timezone
from getpass import getpass
import json
from math import atan2, dist, isfinite
import os
from pathlib import Path
import struct

from acoes_dbo import AcoesDBO, BOLSA, EQUIPAMENTO, GU_STATE, GU_WORLD, SLOT_SCOUTER, ErroAcao, distancia_horizontal
from Missoes.tutorial import carregar_tutorial
from sessao_dbo import (ErroSessao, GU_ENTER_WORLD_COMPLETE, PERSONAGENS_DE_PROVA, SessaoDBO,
                       UG_CHAR_READY, UG_CHAR_READY_TO_SPAWN, UG_ENTER_WORLD, UG_LOADING_COMPLETE_NFY)
from triggers_dbo import CLIQUE_NPC, GatilhosDBO, QUEST, USO_SCOUTER


MUNDO_TUTORIAL = 10000
MUNDO_PRINCIPAL = 1
MISSAO_SCOUTER = 1923
YANG_YANG = 3171106
SCOUTER = 60000000
GU_ESTADO_TUTORIAL, GU_TELEPORTE = 5204, 5054
GU_EXP, GU_ZENI = 5129, 5125
UG_PEDIR_TELEPORTE = 4015
DESPAWNING, TELEPORTE_PADRAO = 1, 0


class ProvaTutorial:
    def __init__(self, sessao, roteiro, registrar):
        self.sessao, self.roteiro, self.registrar = sessao, roteiro, registrar
        self.acoes = AcoesDBO(sessao)
        self.gatilhos = GatilhosDBO(sessao, registrar, self.acoes)
        self.telas = set()
        self.atalho = None
        self.origem_scouter = None
        self.antes_da_saida = None

    def iniciar(self):
        if self.acoes.mundo_tabela != MUNDO_TUTORIAL or self.sessao.personagem.tutorial_concluido:
            raise ErroSessao("A prova exige uma ficha no tutorial nativo com progresso inicial.")
        resposta = self.acoes.resposta(GU_ESTADO_TUTORIAL, 0,
                                      lambda c: len(c) == 2 and c[0] == 3)
        self.registrar("instância iniciou o roteiro", estado=resposta.corpo[0], estagio=resposta.corpo[1])

    def _alvo(self, tipo, id_=None, timeout=14):
        if not self.acoes.aguardar(lambda: self.acoes.encontrar(tipo, id_) is not None, timeout=timeout):
            raise ErroSessao(f"O objetivo {tipo} {id_ or ''} ainda não foi observado no mapa.")
        return self.acoes.encontrar(tipo, id_)

    def _chegar_perto(self, objeto, tolerancia=2.7):
        medir = distancia_horizontal if objeto.tipo == "npc" else dist
        for _ in range(4):
            trecho = medir(self.acoes.posicao, objeto.posicao)
            if trecho <= tolerancia:
                break
            ponto = self.acoes.posicao
            x, y, z = objeto.posicao
            # O TQS do tutorial posiciona NPCs em X/Z. Y=0 nesse mundo
            # é ausência de altura na descrição do NPC, como no cliente.
            if objeto.tipo == "npc" and self.acoes.mundo_tabela == MUNDO_TUTORIAL and y == 0:
                y = ponto[1]
            fracao = min(28.0, trecho - 1.7) / trecho
            destino = tuple(a + (b - a) * fracao for a, b in zip(ponto, (x, y, z)))
            chegada = self.acoes.mover(destino, tolerancia=1.25)
            self.registrar("trecho confirmado", objetivo=objeto.tblidx, tipo=objeto.tipo,
                           destino=destino, posicao=chegada)
        atual = self.acoes.objetos.get(objeto.handle)
        if not atual or not atual.vivo or medir(self.acoes.posicao, atual.posicao) > tolerancia:
            raise ErroSessao("A posição observada ainda está fora de alcance.")
        return atual

    def _gatilho(self, id_):
        grafo = self.roteiro.gatilhos[id_]
        npc = None
        if grafo["npcs"]:
            alvo = self._chegar_perto(self._alvo("npc", grafo["npcs"][0]))
            self.acoes.selecionar(alvo)
            npc = alvo.tblidx
            self.registrar("NPC do tutorial alcançado", tblidx=npc, posicao=self.acoes.posicao)
        self.gatilhos.completar_gatilho_tutorial(grafo, npc)

    def _condicao(self, c):
        tipo = c["tipo"]
        if tipo == "QUEST_FINISH":
            return
        if tipo == "CINEMATIC_PLAY_FINISH":
            # A sessão headless observa a preparação da instância. As cenas são
            # apresentação local do roteiro e não são reproduzidas pelo painel.
            self.registrar("apresentação local", condição=tipo, renderizada=False)
            return
        if tipo == "MOUSE_DRAG":
            alvo = self.roteiro.grupos[48]["condicoes"][0]["destino"]
            x, _, z = self.acoes.posicao
            angulo = atan2(alvo["x"] - x, alvo["z"] - z)
            self.registrar("orientação da sessão headless", angulo=angulo)
        elif tipo == "IN_CHECK_POINT":
            p = c["destino"]
            self.acoes.mover((p["x"], p["y"], p["z"]))
        elif tipo.endswith("_OPEN"):
            self.telas.add(tipo.removesuffix("_OPEN"))
            self.registrar("vista local da sessão", tela=tipo)
        elif tipo.endswith("_CLOSE"):
            self.telas.discard(tipo.removesuffix("_CLOSE"))
            self.registrar("vista local da sessão", tela=tipo)
        elif tipo == "QUICK_SLOT_1_REG_SKILL":
            esperado = 10311
            if "SKILL" not in self.telas or esperado not in self.acoes.habilidades:
                raise ErroSessao("A habilidade inicial ainda não foi observada.")
            self.acoes.registrar_atalho(esperado)
            self.atalho = esperado
        elif tipo == "STATUS_SCOUTER_SLOT_UNREG":
            if not {"STATUS", "CAPSULEKIT"} <= self.telas:
                raise ErroSessao("O tutorial ainda precisa confirmar a bolsa e os equipamentos.")
            sala = next((pos for pos in range(16) if (BOLSA, pos) not in self.acoes.itens), None)
            if sala is None:
                raise ErroSessao("A bolsa não tem vaga temporária para o Scouter.")
            self.origem_scouter = (BOLSA, sala)
            self.acoes.mover_item((EQUIPAMENTO, SLOT_SCOUTER), self.origem_scouter)
        elif tipo == "STATUS_SCOUTER_SLOT_REG":
            self.acoes.mover_item(self.origem_scouter, (EQUIPAMENTO, SLOT_SCOUTER))
        elif tipo in {"MOB_TARGET", "MOB_NORMAL_ATTACK", "MOB_SKILL_ATTACK", "LOOT_ITEM"}:
            mob = self._chegar_perto(self._alvo("mob", c["monstro"]["table_id"]))
            self.acoes.selecionar(mob)
            if tipo == "MOB_NORMAL_ATTACK":
                self.acoes.atacar(mob)
            elif tipo == "MOB_SKILL_ATTACK":
                self.registrar("alvo da habilidade", alvo=asdict(mob), habilidade=self.atalho,
                               slot=self.acoes.habilidades.get(self.atalho))
                try:
                    self.acoes.usar_habilidade(self.atalho, mob)
                except ErroAcao as erro:
                    atual = self.acoes.objetos.get(mob.handle)
                    self.registrar("resultado da habilidade", mensagem=str(erro),
                                   alvo=asdict(atual) if atual else None)
                    raise
            elif tipo == "LOOT_ITEM":
                existentes = set(self.acoes.objetos)
                self.acoes.atacar(mob, ate_derrotar=True)
                def achar_drop():
                    return next((item for item in self.acoes.objetos.values()
                                 if item.tipo == "item" and item.handle not in existentes
                                 and dist(mob.posicao, item.posicao) <= 8), None)
                if not self.acoes.aguardar(lambda: achar_drop() is not None, timeout=12):
                    raise ErroSessao("A derrota foi confirmada, mas falta o drop desta etapa.")
                self.acoes.recolher(self._chegar_perto(achar_drop(), tolerancia=3.5))
        else:
            raise ErroSessao(f"A condição {tipo} ainda não tem uma ação confirmável.")
        self.registrar("condição do roteiro", condição=tipo, posicao=self.acoes.posicao)

    def percorrer(self, ate: int):
        concluidos = set()
        for grupo in self.roteiro.grupos[:ate + 1]:
            id_ = grupo.get("gatilho_do_cliente")
            if id_:
                if id_ == 11013:
                    self.antes_da_saida = self.acoes.sequencia
                self._gatilho(id_)
                concluidos.add(id_)
                self.registrar("gatilho confirmado", gatilho=id_, grupo=grupo["grupo_tl"])
            for condição in grupo["condicoes"]:
                if condição["tipo"] == "QUEST_FINISH" and condição["valor"] not in concluidos:
                    raise ErroSessao("Uma fase exige confirmação de um gatilho anterior.")
                self._condicao(condição)

    def sair_pelo_roteiro(self):
        if self.antes_da_saida is None or self.acoes.mundo_tabela != MUNDO_TUTORIAL:
            raise ErroSessao("O gatilho de saída ainda não foi executado no tutorial.")
        self.acoes.resposta(GU_STATE, self.antes_da_saida, lambda corpo:
                           len(corpo) >= 57 and struct.unpack_from("<I", corpo)[0] == self.acoes.handle
                           and corpo[4] == DESPAWNING and corpo[56] == TELEPORTE_PADRAO, timeout=35)
        antes = self.acoes.sequencia
        self.sessao.enviar(UG_PEDIR_TELEPORTE)
        self.registrar("cliente confirmou o início do teleporte nativo", estado=DESPAWNING,
                       opcode=UG_PEDIR_TELEPORTE)
        resposta = self.acoes.resposta(GU_TELEPORTE, antes)
        corpo = resposta.corpo
        if len(corpo) < 40 or struct.unpack_from("<H", corpo)[0] != 500:
            raise ErroSessao("O servidor ainda não confirmou a saída normal do tutorial.")
        destino = struct.unpack_from("<fff", corpo, 2)
        tabela = struct.unpack_from("<I", corpo, 36)[0]
        partida = self.roteiro.kits[(0, 0)]["local_exterior"]
        if corpo[31] or tabela != MUNDO_PRINCIPAL or not all(map(isfinite, destino)):
            raise ErroSessao("O servidor devolveu um destino inválido para o fim do tutorial.")
        if dist(destino, (partida["x"], partida["y"], partida["z"])) > 25:
            raise ErroSessao("O teleporte confirmado não corresponde ao ponto inicial de Water Storage.")
        self.registrar("teleporte do servidor após o gatilho final", destino=destino, mundo=tabela)
        antes = self.acoes.sequencia
        self.sessao.enviar(UG_ENTER_WORLD)
        self.acoes.resposta(GU_WORLD, antes, lambda c: len(c) >= 32 and struct.unpack_from("<I", c, 28)[0] == tabela)
        self.acoes.resposta(GU_ENTER_WORLD_COMPLETE, antes)
        self.sessao.enviar(UG_LOADING_COMPLETE_NFY)
        self.sessao.enviar(UG_CHAR_READY_TO_SPAWN)
        self.sessao.enviar(UG_CHAR_READY, b"\0")
        if (self.acoes.mundo_tabela != tabela or not all(map(isfinite, self.acoes.posicao))
                or dist(self.acoes.posicao, destino) > 2):
            raise ErroSessao("O servidor não confirmou a entrada no mundo de Water Storage.")
        self.registrar("saída pelo roteiro e chegada ao mundo", mundo=self.acoes.mundo_tabela,
                       posicao=self.acoes.posicao)

    def primeira_missao(self):
        alvo = self._chegar_perto(self._alvo("npc", YANG_YANG))
        self.acoes.selecionar(alvo)
        g = self.gatilhos
        g.confirmar(QUEST, MISSAO_SCOUTER, 0, 1, CLIQUE_NPC, alvo.tblidx)
        g.confirmar(QUEST, MISSAO_SCOUTER, 1, 2)
        g.confirmar(QUEST, MISSAO_SCOUTER, 2, 3)
        if self.acoes.itens.get((EQUIPAMENTO, SLOT_SCOUTER)) != SCOUTER:
            raise ErroSessao("Sem o Scouter inicial, a leitura da missão ainda está pendente.")
        poder = self.acoes.scouter(alvo)
        self.registrar("Scouter confirmou análise", tblidx=alvo.tblidx, poder=poder)
        g.confirmar(QUEST, MISSAO_SCOUTER, 3, 4, USO_SCOUTER, SCOUTER)
        g.confirmar(QUEST, MISSAO_SCOUTER, 4, 100)
        antes = self.acoes.sequencia
        g.confirmar(QUEST, MISSAO_SCOUTER, 100, 254, CLIQUE_NPC, alvo.tblidx)
        g.confirmar(QUEST, MISSAO_SCOUTER, 254, 255)
        identificador = struct.pack("<I", self.acoes.handle)
        exp = self.acoes.resposta(GU_EXP, antes, lambda c: len(c) >= 16 and c[:4] == identificador)
        zeni = self.acoes.resposta(GU_ZENI, antes, lambda c: len(c) >= 8 and c[:4] == identificador)
        self.registrar("recompensa recebida", missao=MISSAO_SCOUTER,
                       exp_adquirida=struct.unpack_from("<I", exp.corpo, 12)[0],
                       zeni_saldo=struct.unpack_from("<I", zeni.corpo, 4)[0])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cliente", type=Path, required=True)
    parser.add_argument("--servidor", type=Path, required=True)
    parser.add_argument("--fonte", type=Path, required=True)
    parser.add_argument("--prova", type=Path, required=True)
    parser.add_argument("--personagem", choices=PERSONAGENS_DE_PROVA, default=PERSONAGENS_DE_PROVA[0])
    parser.add_argument("--criar", action="store_true")
    parser.add_argument("--ate-grupo", default=173, type=int, choices=range(174), metavar="0–173")
    args = parser.parse_args()
    roteiro = carregar_tutorial(args.servidor, args.cliente, args.fonte)
    dados = os.environ.pop("AGENTE_DBO_CRED_TESTE", None)
    usuario, senha = dados.splitlines() if dados else (input("Usuário: "), getpass())
    with args.prova.open("x", encoding="utf-8") as arquivo:
        def registrar(etapa, **campos):
            linha = {"utc": datetime.now(timezone.utc).isoformat(), "etapa": etapa, **campos}
            arquivo.write(json.dumps(linha, ensure_ascii=False) + "\n")
            arquivo.flush()
            print(json.dumps(linha, ensure_ascii=True), flush=True)

        try:
            criada = None
            if args.criar:
                with SessaoDBO.de_cliente(args.cliente, timeout=20, confirmar_perfil_local=True) as sessao:
                    sessao.autenticar(usuario, senha)
                    criada = sessao.criar_personagem_teste(args.personagem)
                    registrar("ficha nova confirmada pelo lobby", ficha=asdict(criada))
            with SessaoDBO.de_cliente(args.cliente, timeout=20, confirmar_perfil_local=True) as sessao:
                sessao.autenticar(usuario, senha)
                ficha = sessao.entrar(args.personagem, tutorial=True)
                if criada is not None and ficha.id != criada.id:
                    raise ErroSessao("O lobby não devolveu a mesma ficha criada para a prova.")
                registrar("entrada", ficha=asdict(ficha), mundo=sessao.mundo_tabela,
                          posicao=sessao.posicao, recursos=roteiro.fontes)
                prova = ProvaTutorial(sessao, roteiro, registrar)
                prova.iniciar()
                prova.percorrer(args.ate_grupo)
                if args.ate_grupo == 173:
                    prova.sair_pelo_roteiro()
                    prova.primeira_missao()
        except (ErroSessao, OSError, ValueError, TypeError) as erro:
            registrar("interrupção", mensagem=str(erro))
            raise


if __name__ == "__main__":
    main()
