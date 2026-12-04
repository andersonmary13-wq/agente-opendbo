"""Patrulha delimitada por coordenadas observadas e memória de trechos."""

from __future__ import annotations

import heapq
import math
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

Ponto = tuple[float, float]
Celula = tuple[int, int]
PASSO = 5.0
MODOS = {"pe", "voo", "moto"}


@dataclass(frozen=True)
class Area:
    centro: Ponto
    raio: float

    def contem(self, ponto: Ponto) -> bool:
        return math.dist(self.centro, ponto) <= self.raio

    def limitar(self, ponto: Ponto) -> Ponto:
        distancia = math.dist(self.centro, ponto)
        maximo = max(1.0, self.raio - 1.5)
        if distancia <= maximo:
            return ponto
        proporcao = maximo / distancia
        x, z = self.centro
        return x + (ponto[0] - x) * proporcao, z + (ponto[1] - z) * proporcao


def celula(ponto: Ponto) -> Celula:
    return round(ponto[0] / PASSO), round(ponto[1] / PASSO)


def ponto(c: Celula) -> Ponto:
    return c[0] * PASSO, c[1] * PASSO


class Memoria:
    def __init__(self, caminho: Path):
        self.db = sqlite3.connect(caminho)
        self.db.execute("""CREATE TABLE IF NOT EXISTS trechos (
            versao TEXT, mapa TEXT, modo TEXT, origem_x INTEGER, origem_z INTEGER,
            destino_x INTEGER, destino_z INTEGER, passou INTEGER, motivo TEXT,
            ocorrencias INTEGER, observado REAL, expira REAL,
            PRIMARY KEY (versao, mapa, modo, origem_x, origem_z, destino_x, destino_z)
        )""")
        self.db.commit()

    def registrar(self, versao: str, mapa: str, modo: str, origem: Ponto,
                  destino: Ponto, passou: bool, motivo: str, agora: float | None = None) -> None:
        agora = time.time() if agora is None else agora
        chave = versao, mapa, modo, *celula(origem), *celula(destino)
        anterior = self.db.execute(
            """SELECT passou, motivo, ocorrencias, expira FROM trechos
               WHERE versao=? AND mapa=? AND modo=? AND origem_x=? AND origem_z=?
               AND destino_x=? AND destino_z=?""", chave
        ).fetchone()
        ocorrencias = 1
        if anterior and anterior[0] == 0 and anterior[1] == motivo and anterior[3] > agora and not passou:
            ocorrencias = anterior[2] + 1
        duracao = 60
        if passou:
            duracao = 14 * 86400
        elif motivo == "colisao_geometrica":
            duracao = 86400 if ocorrencias >= 2 else 120
        self.db.execute(
            "INSERT OR REPLACE INTO trechos VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (*chave, int(passou), motivo, ocorrencias, agora, agora + duracao)
        )
        self.db.commit()

    def custo(self, versao: str, mapa: str, modo: str) -> dict:
        linhas = self.db.execute(
            """SELECT origem_x, origem_z, destino_x, destino_z, passou FROM trechos
               WHERE versao=? AND mapa=? AND modo=? AND expira>?""",
            (versao, mapa, modo, time.time())
        )
        return {((x, z), (dx, dz)): (0.94 if passou else math.inf)
                for x, z, dx, dz, passou in linhas}

    def close(self) -> None:
        self.db.close()


VIZINHOS = ((1, 0), (0, 1), (-1, 0), (0, -1), (1, 1), (-1, 1), (1, -1), (-1, -1))


def caminho(area: Area, origem: Ponto, destino: Ponto, custos: dict, limite=1400) -> list[Ponto]:
    inicio = celula(origem)
    fim = celula(area.limitar(destino))
    if not area.contem(ponto(fim)):
        fim = min((c for c in [(fim[0] + dx, fim[1] + dz) for dx, dz in VIZINHOS]
                   if area.contem(ponto(c))), key=lambda c: math.dist(ponto(c), destino), default=inicio)
    if inicio == fim:
        return [area.limitar(destino)]
    fila = [(math.dist(inicio, fim), 0.0, inicio)]
    custos_totais = {inicio: 0.0}
    anterior = {}
    visitados = 0
    while fila and visitados < limite:
        _, custo, atual = heapq.heappop(fila)
        if custo > custos_totais[atual]:
            continue
        if atual == fim:
            rota = []
            while atual != inicio:
                rota.append(ponto(atual))
                atual = anterior[atual]
            return list(reversed(rota))
        visitados += 1
        for dx, dz in VIZINHOS:
            proximo = atual[0] + dx, atual[1] + dz
            if not area.contem(ponto(proximo)):
                continue
            aresta = custos.get((atual, proximo), 1.0)
            if not math.isfinite(aresta):
                continue
            if dx and dz:
                laterais = ((atual[0] + dx, atual[1]), (atual[0], atual[1] + dz))
                if any(not math.isfinite(custos.get((atual, lateral), 1.0)) for lateral in laterais):
                    continue
            total = custo + math.hypot(dx, dz) * aresta
            if total >= custos_totais.get(proximo, math.inf):
                continue
            custos_totais[proximo] = total
            anterior[proximo] = atual
            heuristica = math.dist(proximo, fim) * 0.94
            heapq.heappush(fila, (total + heuristica, total, proximo))
    return []


class Patrulha:
    def __init__(self, area: Area, memoria: Memoria, versao: str, mapa: str):
        self.area, self.memoria, self.versao, self.mapa = area, memoria, versao, mapa
        self.visitados: dict[Celula, float] = {}
        self.objetivo: Ponto | None = None
        raio = area.raio * 0.78
        x, z = area.centro
        self.setores = [
            (x + raio * math.cos(i * math.tau / 12), z + raio * math.sin(i * math.tau / 12))
            for i in range(12)
        ]

    def observar(self, posicao: Ponto) -> None:
        self.visitados[celula(posicao)] = time.monotonic()

    def explorar(self, posicao: Ponto) -> Ponto | None:
        if self.objetivo and math.dist(posicao, self.objetivo) > 4:
            if self.rota(posicao, self.objetivo):
                return self.objetivo
        candidatos = [setor for setor in self.setores if math.dist(posicao, setor) > 4]
        candidatos.sort(key=lambda c: (self.visitados.get(celula(c), -1), math.dist(c, posicao)))
        self.objetivo = next((c for c in candidatos if self.rota(posicao, c)), None)
        return self.objetivo

    def rota(self, posicao: Ponto, destino: Ponto, modo="pe") -> list[Ponto]:
        return caminho(self.area, posicao, destino, self.memoria.custo(self.versao, self.mapa, modo))

    def registrar(self, de: Ponto, para: Ponto, passou: bool, motivo: str, modo="pe") -> None:
        self.memoria.registrar(self.versao, self.mapa, modo, de, para, passou, motivo)


def melhor_deslocamento(opcoes: list[dict]) -> dict | None:
    """Compara somente opções medidas ou validadas para o trecho corrente."""
    validas = []
    for opcao in opcoes:
        if opcao.get("modo") not in MODOS or opcao.get("transitavel") is not True:
            continue
        distancia, velocidade = opcao.get("distancia_m"), opcao.get("metros_por_segundo")
        if not isinstance(distancia, (int, float)) or not isinstance(velocidade, (int, float)):
            continue
        if velocidade <= 0 or distancia < 0:
            continue
        if opcao["modo"] == "voo" and not all(opcao.get(k) is True for k in (
            "altitude_viavel", "recursos_suficientes", "pouso_viavel"
        )):
            continue
        if opcao["modo"] == "moto" and opcao.get("combustivel_suficiente") is not True:
            continue
        preparo = sum(float(opcao.get(k, 0)) for k in ("montar_s", "subir_s", "pousar_s"))
        validas.append(dict(opcao, tempo_s=preparo + distancia / velocidade))
    return min(validas, key=lambda item: item["tempo_s"], default=None)
