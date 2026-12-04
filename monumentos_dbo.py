"""Monumentos reveladores do mapa e estado de descoberta da ficha."""

from dataclasses import dataclass
from math import isfinite
from pathlib import Path
import struct

from acoes_dbo import GU_WORLD, ErroAcao, distancia_horizontal
from Missoes.dados import registros, texto_utf16


UG_REVELAR_MAPA, GU_MAPA_REVELADO, GU_REVELAR_MAPA = 4143, 5503, 5504


@dataclass(frozen=True)
class Monumento:
    objeto: int
    sequencia: int
    regiao: int
    mundo: int
    posicao: tuple[float, float, float]
    area: int | None


def carregar_monumentos(tabelas, localizar, *, pendencias=None):
    pontos = []
    for linha in registros((tabelas / "Table_World_Data.rdf").read_bytes(), 1108):
        mundo, = struct.unpack_from("<I", linha)
        objetos = texto_utf16(linha[384:514])
        if not objetos or objetos in {"-", "null", "NULL"}:
            continue
        arquivo = tabelas / Path(objetos).with_suffix(".rdf").name
        if not arquivo.is_file():
            continue
        try:
            linhas = tuple(registros(arquivo.read_bytes(), 868))
        except (OSError, ValueError):
            if pendencias is not None:
                pendencias.append(f"Mundo {mundo}: formato de monumentos incompatível em {arquivo.name}.")
            continue
        for obj in linhas:
            id_, _, funcao = struct.unpack_from("<III", obj)
            if not funcao & 0x200:
                continue
            sequencia, regiao = struct.unpack_from("<II", obj, 840)
            posicao = struct.unpack_from("<fff", obj, 36)
            if sequencia < 0xFFFFFFFF and regiao < 80 and all(map(isfinite, posicao)):
                pontos.append(Monumento(id_, sequencia, regiao, mundo, posicao, localizar(mundo, posicao)[0]))
    return tuple(pontos)


class MonumentosDBO:
    def __init__(self, acoes, pontos):
        self.acoes, self.pontos = acoes, pontos
        self.reveladas: set[int] | None = None
        self.deslocamento = acoes.sessao.deslocamento_objetos

    def observar(self, quadro):
        corpo = quadro.corpo
        if quadro.opcode == GU_MAPA_REVELADO and len(corpo) == 10:
            self.reveladas = {regiao for regiao in range(80) if corpo[regiao // 8] & (1 << (regiao % 8))}
        elif quadro.opcode == GU_WORLD:
            self.deslocamento = struct.unpack_from("<I", corpo, 32)[0] if len(corpo) == 154 else None

    def revelar(self, ponto, *, instancia, timeout=5):
        if self.reveladas is None or self.deslocamento is None:
            raise ErroAcao("O servidor ainda não enviou o mapa da ficha.")
        if ponto.regiao in self.reveladas:
            return False
        handle = self.deslocamento + ponto.sequencia
        if (ponto.mundo != self.acoes.mundo_tabela or instancia != self.acoes.mundo_id
                or not 0 <= handle < 0xFFFFFFFF
                or distancia_horizontal(self.acoes.posicao, ponto.posicao) > 2.8):
            raise ErroAcao("O monumento ainda não está ao alcance.")
        antes = self.acoes.sequencia
        self.acoes.sessao.enviar(UG_REVELAR_MAPA, struct.pack("<I", handle))
        quadro = self.acoes.resposta(GU_REVELAR_MAPA, antes, lambda corpo: len(corpo) == 6 and
                                    struct.unpack_from("<I", corpo, 2)[0] == handle, timeout=timeout)
        if struct.unpack_from("<H", quadro.corpo)[0] == 1164:
            self.reveladas.add(ponto.regiao)
            return False
        self.acoes._sucesso(quadro, "Revelação do mapa")
        self.reveladas.add(ponto.regiao)
        return True
