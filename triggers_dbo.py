"""Transições nativas de missão, condicionadas ao grafo da versão local."""

from __future__ import annotations

from dataclasses import dataclass
import struct
import time

from sessao_dbo import ErroSessao


UG_TS_CONFIRM_STEP_REQ = 4089
GU_TS_CONFIRM_STEP_RES = 5187
GU_TS_UPDATE_EVENT_NFY = 5190

QUEST = 0
CLIQUE_NPC = 0
USO_SCOUTER = 6
EVENTO_SERVIDOR = 7
ABERTURA_DE_DIALOGO = 29
SEM_EVENTO = 255
INVALIDO = 0xFFFFFFFF
TRANSICAO_CONFIRMADA = 0

# Estruturas empacotadas de NtlPacketUG.h, NtlPacketGU.h e NtlTSCoreDefine.h.
# SessaoDBO recebe o opcode como um campo separado.
_PEDIDO = struct.Struct("<BHBB4IBI")
_RESPOSTA = struct.Struct("<BHHBBI")
_EVENTO = struct.Struct("<BI")


@dataclass(frozen=True)
class Confirmacao:
    tipo: int
    missao: int
    anterior: int
    proximo: int
    codigo: int
    parametro: int


class GatilhosDBO:
    def __init__(self, sessao, registrar, acoes=None):
        self.sessao = sessao
        self.registrar = registrar
        self.acoes = acoes
        self.ultimo_evento = 0
        self.eventos: set[int] = set()

    def observar(self, quadro):
        if quadro.opcode == GU_TS_UPDATE_EVENT_NFY and len(quadro.corpo) == _EVENTO.size:
            tipo, id_evento = _EVENTO.unpack(quadro.corpo)
            self.eventos.add(id_evento)
            self.registrar("evento do servidor", tipo=tipo, id=id_evento)

    def evento(self, esperado: int, timeout: float = 18) -> int:
        limite = time.monotonic() + timeout
        while True:
            if self.acoes:
                for ordinal, quadro in self.acoes.eventos:
                    if ordinal > self.ultimo_evento:
                        self.observar(quadro)
                self.ultimo_evento = self.acoes.sequencia
            if esperado in self.eventos:
                self.eventos.remove(esperado)
                return esperado
            resta = limite - time.monotonic()
            if resta <= 0:
                raise TimeoutError(f"O servidor ainda aguarda a condição do evento {esperado}.")
            if self.acoes:
                self.acoes.atualizar(timeout=resta)
            else:
                self.observar(self.sessao.aguardar(GU_TS_UPDATE_EVENT_NFY, timeout=resta))

    def confirmar(
        self, tipo: int, id_missao: int, anterior: int, proximo: int,
        evento: int = SEM_EVENTO, dados_evento: int = INVALIDO,
        parametros: tuple[int, int, int, int] = (INVALIDO,) * 4,
    ) -> Confirmacao:
        pacote = _PEDIDO.pack(tipo, id_missao, anterior, proximo, *parametros, evento, dados_evento)
        antes = self.acoes.sequencia if self.acoes else 0
        self.sessao.enviar(UG_TS_CONFIRM_STEP_REQ, pacote)
        quadro = (self.acoes.resposta(GU_TS_CONFIRM_STEP_RES, antes) if self.acoes
                  else self.sessao.aguardar(GU_TS_CONFIRM_STEP_RES))
        if len(quadro.corpo) != _RESPOSTA.size:
            raise ErroSessao("O servidor respondeu com formato de transição desconhecido.")
        t, codigo, mid, de, para, param = _RESPOSTA.unpack(quadro.corpo)
        self.registrar("transição de missão", tipo=t, missao=mid, anterior=de, proximo=para,
                       codigo=codigo, evento=evento)
        if (t, mid, de, para) != (tipo, id_missao, anterior, proximo) or codigo != TRANSICAO_CONFIRMADA:
            raise ErroSessao(f"Transição {id_missao}/{anterior}→{proximo} recusada (código {codigo}, etapa {para}).")
        return Confirmacao(t, mid, de, para, codigo, param)

    def completar_gatilho_tutorial(self, grafo: dict, npc_confirmado: int | None = None):
        """Percorre o gatilho da etapa atual, esperando eventos da instância."""
        npcs = grafo["npcs"]
        if npcs and npc_confirmado not in npcs:
            raise ErroSessao("É preciso observar e alcançar o NPC desta etapa do tutorial.")
        cid = 0
        visitados: set[int] = set()
        while cid in grafo["passos"] and cid not in visitados:
            visitados.add(cid)
            passo = grafo["passos"][cid]
            evento = SEM_EVENTO
            dados = INVALIDO
            if cid == 0 and npcs:
                evento, dados = CLIQUE_NPC, npc_confirmado
            esperados = passo.get("eventos_aguardados", [])
            for esperado in esperados:
                dados = self.evento(esperado)
                evento = EVENTO_SERVIDOR
            if passo.get("entregue"):
                self.confirmar(QUEST, grafo["id"], cid, 255)
                return
            parametros = (INVALIDO,) * 4
            proximo = passo.get("proximo")
            if proximo is None and passo.get("opcoes"):
                for opcao in passo["opcoes"]:
                    destino = opcao["next_container_id"]
                    if _leva_ao_fim(grafo["passos"], destino, visitados):
                        proximo = destino
                        parametros = (opcao["index"], INVALIDO, INVALIDO, INVALIDO)
                        break
            if proximo is None:
                raise ErroSessao(f"O gatilho {grafo['id']} não tem uma continuação determinada em {cid}.")
            self.confirmar(QUEST, grafo["id"], cid, proximo, evento, dados, parametros)
            cid = proximo
        raise ErroSessao(f"O gatilho {grafo['id']} não chegou ao seu fim normal.")


def _leva_ao_fim(passos: dict, cid: int, proibidos: set[int]) -> bool:
    fila = [cid]
    visitados = set(proibidos)
    while fila:
        atual = fila.pop()
        if atual not in passos or atual in visitados:
            continue
        visitados.add(atual)
        passo = passos[atual]
        if passo.get("entregue"):
            return True
        if passo.get("proximo") is not None:
            fila.append(passo["proximo"])
        fila.extend(opcao["next_container_id"] for opcao in passo.get("opcoes", []))
    return False
