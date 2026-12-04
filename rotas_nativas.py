"""Planejamento a pé sobre a malha PathEngine da instalação OpenDBO."""
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from math import atan2, cos, dist, floor, isfinite, pi, sin
from pathlib import Path
from queue import Empty, Queue
from struct import error as StructError, unpack_from
import sqlite3
import subprocess
from threading import RLock, Thread
from time import monotonic, time
from weakref import finalize

from acoes_dbo import (DEST_MOVE, DeslocamentoInterrompido, ErroAcao, FAINTING, GU_COLLISION, TAMANHO_GU_COLLISION,
                       distancia_horizontal)
from Missoes.dados import registros


Ponto = tuple[float, float, float]
Destino = tuple[float, float | None, float]
AoAvancar = Callable[[int, int, Ponto, Ponto, float], bool]
MAX_TRECHO = 18.0
MAX_TRECHO_OBSERVADO = 34.0
FOLGA_NPC = 1.5
ALCANCE_NPC = 3.0
ALTURA_DE_INTERACAO = 2.0
PROTOCOLO_PATHENGINE = "pathengine-pipe-1"
PRAZO_CONSULTA = 8
ESTADOS_MALHA = {"origem_fora_da_malha", "destino_fora_da_malha", "colisao_estatica", "sem_rota_na_malha"}


class ErroRota(ErroAcao):
    """O destino ainda não pode ser alcançado com um caminho verificado."""


def ao_alcance_do_npc(posicao: Ponto, npc: Ponto, folga: float = FOLGA_NPC) -> bool:
    return distancia_horizontal(posicao, npc) >= folga and dist(posicao, npc) <= ALCANCE_NPC


def _cruza_npc(origem: Ponto, fim: Ponto, npc: Ponto, folga: float) -> bool:
    x, z = origem[0] - npc[0], origem[2] - npc[2]
    dx, dz = fim[0] - origem[0], fim[2] - origem[2]
    comprimento = dx * dx + dz * dz
    if comprimento == 0:
        return False
    y = origem[1] - npc[1]
    dy = fim[1] - origem[1]
    primeiro, ultimo = 0.0, 1.0
    if dy:
        entrada, saida = sorted(((-ALTURA_DE_INTERACAO - y) / dy, (ALTURA_DE_INTERACAO - y) / dy))
        primeiro, ultimo = max(primeiro, entrada), min(ultimo, saida)
        if primeiro > ultimo:
            return False
    elif abs(y) > ALTURA_DE_INTERACAO:
        return False
    produto = x * dx + z * dz
    if primeiro == 0 and x * x + z * z < folga ** 2:
        return produto < 0  # A ficha sobreposta pode começar a se afastar.
    t = max(primeiro, min(ultimo, -produto / comprimento))
    return (x + t * dx) ** 2 + (z + t * dz) ** 2 < folga ** 2


@dataclass(frozen=True)
class MundoMalha:
    recurso: int
    pasta: Path
    min_x: float
    min_z: float
    max_x: float
    max_z: float
    tamanho: float
    sobreposicao: float
    raios: tuple[int, ...]

    def indices(self, ponto: Destino) -> tuple[int, int]:
        x, _, z = ponto
        if not (self.min_x <= x < self.max_x and self.min_z <= z < self.max_z):
            raise ErroRota("O ponto está fora dos limites descritos pela malha do mundo.")
        return floor((x - self.min_x) / self.tamanho), floor((z - self.min_z) / self.tamanho)

    def grupo(self, ponto: Destino) -> int:
        x, z = self.indices(ponto)
        return x + z * round((self.max_x - self.min_x) / self.tamanho)


def ler_malha(pasta: Path, recurso: int) -> MundoMalha:
    try:
        bruto = (pasta / "worldinfo.dat").read_bytes()
        versao, tipo, id_arquivo, tamanho_nome = unpack_from("<IBII", bruto, 4)
        if bruto[:4] != b"NVWI" or (versao, tipo, id_arquivo) != (0, 0, recurso) or not 1 <= tamanho_nome <= 128:
            raise ValueError
        cursor = 17 + tamanho_nome
        min_x, min_z, max_x, max_z, total = unpack_from("<ffffI", bruto, cursor)
        if not 1 <= total <= 32:
            raise ValueError
        cursor += 20
        raios = tuple(round(x * 100) for x in unpack_from(f"<{total}f", bruto, cursor))
        _, campo, grupos_por_campo, sobreposicao = unpack_from("<ffIf", bruto, cursor + total * 4)
        tamanho = campo * grupos_por_campo
        if not all(map(isfinite, (min_x, min_z, max_x, max_z, tamanho, sobreposicao))) or not (
            min_x < max_x and min_z < max_z and tamanho > 0 and 0 < sobreposicao < tamanho
        ):
            raise ValueError
    except (OSError, ValueError, ArithmeticError, StructError) as exc:
        raise ErroRota(f"Metadados de navegação indisponíveis para o recurso {recurso}.") from exc
    return MundoMalha(recurso, pasta / "pathengine", min_x, min_z, max_x, max_z, tamanho, sobreposicao, raios)


def _digest(arquivo: Path) -> str:
    with arquivo.open("rb") as entrada:
        h = sha256()
        for bloco in iter(lambda: entrada.read(131072), b""):
            h.update(bloco)
    return h.hexdigest()


def _carimbo(arquivo: Path) -> tuple[int, int]:
    info = arquivo.stat()
    return info.st_size, info.st_mtime_ns


@lru_cache(maxsize=64)
def _digest_grupo(arquivos: tuple[Path, ...], carimbos: tuple) -> str:
    return sha256("".join(_digest(arq) for arq in arquivos).encode("ascii")).hexdigest()[:20]


class _ProcessoMalha:
    """Mantém um grupo aberto. Cada linha solicita uma nova projeção em XYZ."""

    def __init__(self, argumentos, manter_sessao):
        self.manter_sessao = manter_sessao
        self.respostas = Queue()
        self.processo = subprocess.Popen(
            argumentos, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        self.close = finalize(self, self._encerrar, self.processo)
        Thread(target=self._ler, args=(self.processo.stdout, self.respostas), daemon=True).start()
        try:
            if self._receber(monotonic() + PRAZO_CONSULTA) != PROTOCOLO_PATHENGINE:
                raise ErroRota("O processo de navegação respondeu com protocolo incompatível.")
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _ler(saida, respostas):
        try:
            with saida:
                for linha in iter(lambda: saida.readline(512), ""):
                    respostas.put(linha.rstrip("\r\n"))
        finally:
            respostas.put(None)

    @staticmethod
    def _encerrar(processo):
        try:
            processo.stdin.close()
        except OSError:
            pass
        try:
            processo.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            processo.kill()
            processo.wait()

    def _receber(self, limite: float) -> str:
        while (restante := limite - monotonic()) > 0:
            try:
                linha = self.respostas.get(timeout=min(restante, 0.25))
            except Empty:
                if self.manter_sessao:
                    self.manter_sessao()
                continue
            if linha is None:
                raise ErroRota("O processo de navegação encerrou sem confirmar a consulta.")
            if linha.startswith("erro "):
                raise ErroRota(f"A consulta de terreno recusou o pedido. {linha[5:]}")
            return linha
        raise ErroRota("O processo de navegação excedeu o prazo da consulta.")

    def consultar(self, pedido) -> list[str]:
        limite = monotonic() + PRAZO_CONSULTA
        self.processo.stdin.write(" ".join(map(str, pedido)) + "\n")
        self.processo.stdin.flush()
        cabecalho = self._receber(limite).split()
        if len(cabecalho) != 2 or not cabecalho[1].isdigit():
            raise ErroRota("O processo de navegação respondeu fora do formato esperado.")
        estado, contagem = cabecalho[0], int(cabecalho[1])
        if (estado == "ok" and 1 <= contagem <= 4096) or (estado in ESTADOS_MALHA and contagem == 0):
            return [estado] + [self._receber(limite) for _ in range(contagem)]
        raise ErroRota("O processo de navegação devolveu uma quantidade inválida de pontos.")


class ConsultaPathEngine:
    """Consulta os ativos originais usando o auxiliar x64, fora do jogo e do servidor."""

    def __init__(self, executavel: Path, raiz_servidor: Path, *, raio: int = 30, dll: Path | None = None,
                 manter_sessao=None, persistente: bool | None = None):
        self.executavel = Path(executavel).resolve()
        raiz_servidor = Path(raiz_servidor).resolve()
        self.dados = raiz_servidor / "resource/server_data"
        self.dll = Path(dll).resolve() if dll is not None else self.dados / "path_engine/PathEngine_x64_new.dll"
        self.raio = raio
        self.manter_sessao = manter_sessao
        self._usar_persistente = persistente
        self._processo = None
        self._chave_processo = None
        self._trava = RLock()
        tabela = self.dados / "table/rdf/Table_World_Data.rdf"
        try:
            bruto = tabela.read_bytes()
            self.recursos = {unpack_from("<I", row)[0]: unpack_from("<I", row, 948)[0]
                             for row in registros(bruto, 1108)}
            self.versao = sha256(bruto).hexdigest()[:16]
            self.versao += ":" + _digest(self.dll)[:16]
        except (OSError, ValueError) as exc:
            raise ErroRota("Tabela de mundos ou biblioteca PathEngine indisponível.") from exc
        if not self.executavel.is_file():
            raise ErroRota("O executável de consulta PathEngine precisa ser compilado para esta instalação.")
        self._mundos: dict[int, tuple[tuple[int, int], MundoMalha]] = {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def close(self) -> None:
        with self._trava:
            if self._processo is not None:
                self._processo.close()
                self._processo = None
                self._chave_processo = None

    def mundo(self, tabela: int) -> MundoMalha:
        if tabela not in self.recursos:
            raise ErroRota(f"O mundo {tabela} não tem recurso identificado na versão local.")
        recurso = self.recursos[tabela]
        pasta = self.dados / "path_navi_data" / str(recurso)
        try:
            carimbo = _carimbo(pasta / "worldinfo.dat")
        except OSError as exc:
            raise ErroRota(f"Metadados de navegação indisponíveis para o recurso {recurso}.") from exc
        memoria = self._mundos.get(recurso)
        if memoria is None or memoria[0] != carimbo:
            memoria = carimbo, ler_malha(pasta, recurso)
            self._mundos[recurso] = memoria
        mundo = memoria[1]
        if self.raio not in mundo.raios:
            raise ErroRota(f"O raio {self.raio} não existe nos recursos do mundo {tabela}.")
        return mundo

    def _arquivos(self, mundo: MundoMalha, grupo: int) -> tuple[Path, ...]:
        return (mundo.pasta.parent / "worldinfo.dat", mundo.pasta / f"{grupo}.mf",
                mundo.pasta / f"{grupo}_{self.raio}.cf", mundo.pasta / f"{grupo}_{self.raio}.pf")

    def _versao_grupo(self, mundo: MundoMalha, grupo: int) -> str:
        arquivos = self._arquivos(mundo, grupo)
        try:
            return _digest_grupo(arquivos, tuple(map(_carimbo, arquivos)))
        except OSError as exc:
            raise ErroRota(f"Dados incompletos para o grupo de navegação {grupo}.") from exc

    def assinatura(self, tabela: int, origem: Ponto) -> str:
        mundo = self.mundo(tabela)
        grupo = mundo.grupo(origem)
        return f"{self.versao}:{mundo.recurso}:{grupo}:{self.raio}:{self._versao_grupo(mundo, grupo)}"

    def validar_trecho(self, tabela: int, origem: Ponto, destino: Ponto) -> str:
        mundo = self.mundo(tabela)
        motivo, projetados = self._consulta(mundo, mundo.grupo(origem), origem, destino, "linha")
        if motivo == "ok" and (dist(origem, projetados[0]) > 1.0 or dist(destino, projetados[-1]) > 0.35):
            return "superficie_divergente"
        return motivo

    def _consulta(self, mundo: MundoMalha, grupo: int, origem: Ponto, destino: Destino,
                  modo: str = "rota") -> tuple[str, list[Ponto]]:
        with self._trava:
            return self._consulta_serializada(mundo, grupo, origem, destino, modo)

    def _consulta_serializada(self, mundo, grupo, origem, destino, modo):
        x, y, z = destino
        base = [str(p) for p in (self.executavel, self.dll, mundo.pasta, grupo, self.raio)]
        pedido = (modo, *origem, x, origem[1] if y is None else y, z, 50 if y is None else 2.5)
        if self.manter_sessao:
            self.manter_sessao()
        try:
            if self._usar_persistente is None:
                identificacao = self._avulsa([str(self.executavel), "--protocolo"], timeout=2)
                self._usar_persistente = identificacao.returncode == 0 and identificacao.stdout.strip() == PROTOCOLO_PATHENGINE
            if self._usar_persistente:
                linhas = self._linhas_persistentes(base, mundo, grupo, pedido)
            else:
                execucao = self._avulsa([*base, *map(str, pedido)])
                if execucao.returncode:
                    erro = execucao.stderr.strip().splitlines()
                    detalhe = erro[-1] if erro else str(execucao.returncode)
                    raise ErroRota(f"A malha do grupo {grupo} não pôde ser consultada. {detalhe}")
                linhas = execucao.stdout.splitlines()
            resposta = self._interpretar(linhas)
            if self.manter_sessao:
                self.manter_sessao()
            return resposta
        except (OSError, subprocess.TimeoutExpired) as exc:
            self.close()
            raise ErroRota("Não foi possível executar a consulta de terreno local.") from exc
        except BaseException:
            self.close()
            raise

    @staticmethod
    def _avulsa(argumentos, *, timeout=PRAZO_CONSULTA):
        return subprocess.run(argumentos, capture_output=True, timeout=timeout, encoding="utf-8", errors="replace",
                              check=False, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def _linhas_persistentes(self, base, mundo, grupo, pedido):
        arquivos = (self.executavel, self.dll, *self._arquivos(mundo, grupo))
        carimbos = tuple(map(_carimbo, arquivos))
        chave = (*base, carimbos)
        if self._chave_processo != chave:
            self.close()
            self._processo = _ProcessoMalha([*base, "--pipe"], self.manter_sessao)
            self._chave_processo = chave
        linhas = self._processo.consultar(pedido)
        if carimbos != tuple(map(_carimbo, arquivos)):
            raise ErroRota("Os recursos de terreno mudaram durante a consulta. Releia o mapa antes de mover.")
        return linhas

    @staticmethod
    def _interpretar(linhas):
        if linhas[0:1] != ["ok"]:
            if len(linhas) == 1 and linhas[0] in ESTADOS_MALHA:
                return linhas[0], []
            raise ErroRota("A consulta de terreno respondeu fora do formato esperado.")
        try:
            rota = [tuple(map(float, linha.split())) for linha in linhas[1:]]
        except ValueError as exc:
            raise ErroRota("A consulta devolveu coordenadas inválidas.") from exc
        if not rota or any(len(p) != 3 or not all(map(isfinite, p)) for p in rota):
            raise ErroRota("A consulta devolveu uma rota sem posições válidas.")
        return "ok", rota

    def planejar(self, tabela: int, origem: Ponto, destino: Destino) -> list[Ponto]:
        mundo = self.mundo(tabela)
        origem_g, destino_g = mundo.grupo(origem), mundo.grupo(destino)
        motivo, rota = self._consulta(mundo, origem_g, origem, destino)
        if rota:
            return rota
        x, z = mundo.indices(origem)
        dx, dz = mundo.indices(destino)
        if abs(x - dx) + abs(z - dz) != 1:
            raise ErroRota(f"A malha local deixou a rota sem solução ({motivo}, grupos {origem_g} e {destino_g}).")

        # Dois grupos contíguos têm uma faixa comum. Cruzamos só quando ambos respondem por ela.
        eixo = 0 if x != dx else 2
        lateral = 2 - eixo
        borda = (mundo.min_x if eixo == 0 else mundo.min_z) + max(x, dx) * mundo.tamanho
        fracao = (borda - origem[eixo]) / (destino[eixo] - origem[eixo])
        cruzamento = origem[lateral] + fracao * (destino[lateral] - origem[lateral])
        for desvio in (0, 12, -12, 28, -28):
            onde = (borda, None, cruzamento + desvio) if eixo == 0 else (cruzamento + desvio, None, borda)
            try:
                mundo.indices(onde)
            except ErroRota:
                continue
            _, anterior = self._consulta(mundo, origem_g, origem, onde)
            if anterior:
                _, seguinte = self._consulta(mundo, destino_g, anterior[-1], destino)
                if seguinte and dist(anterior[-1], seguinte[0]) < 0.25:
                    return anterior + seguinte[1:]
        raise ErroRota(f"Nenhuma passagem entre os grupos {origem_g} e {destino_g} foi confirmada.")


def _proximo(amostras: list[Ponto], origem: Ponto, memoria, *, maximo: float = MAX_TRECHO) -> int | None:
    """Agrupa apenas retas no chão, preservando curvas e variações reais de altura."""
    ultimo = None
    for i, fim in enumerate(amostras):
        distancia = dist(origem, fim)
        if distancia > maximo:
            break
        if distancia < 0.35:
            continue
        dx, dz = fim[0] - origem[0], fim[2] - origem[2]
        base = dx * dx + dz * dz
        if base <= 0.01:
            break
        adequado = True
        for p in amostras[:i]:
            t = ((p[0] - origem[0]) * dx + (p[2] - origem[2]) * dz) / base
            if t < -0.1 or t > 1.1 or dist((p[0], p[2]), (origem[0] + t * dx, origem[2] + t * dz)) > 0.12:
                adequado = False
                break
            if abs(p[1] - (origem[1] + t * (fim[1] - origem[1]))) > 0.45:
                adequado = False
                break
        if not adequado:
            break
        if not memoria(origem, fim):
            ultimo = i
    return ultimo


class MemoriaRota:
    def __init__(self, arquivo: Path | str = ":memory:"):
        self._db = sqlite3.connect(arquivo)
        self._db.execute("""CREATE TABLE IF NOT EXISTS recusas (
            versao TEXT, mundo INTEGER, instancia INTEGER, modo TEXT,
            ox INTEGER, oy INTEGER, oz INTEGER, dx INTEGER, dy INTEGER, dz INTEGER,
            motivo TEXT, validade REAL,
            PRIMARY KEY (versao, mundo, instancia, modo, ox, oy, oz, dx, dy, dz))""")

    @staticmethod
    def _chave(versao, mundo, instancia, origem: Ponto, destino: Ponto) -> tuple:
        return (versao, mundo, instancia, "pe", *(round(x * 2) for x in (*origem, *destino)))

    def bloqueado(self, versao, mundo, instancia, origem: Ponto, destino: Ponto) -> bool:
        return self._db.execute("""SELECT 1 FROM recusas WHERE versao=? AND mundo=? AND instancia=? AND modo=?
            AND ox=? AND oy=? AND oz=? AND dx=? AND dy=? AND dz=? AND validade>?""",
                                (*self._chave(versao, mundo, instancia, origem, destino), time())).fetchone() is not None

    def registrar_colisao(self, versao, mundo, instancia, origem: Ponto, destino: Ponto) -> None:
        with self._db:
            self._db.execute("DELETE FROM recusas WHERE validade<=?", (time(),))
            self._db.execute("INSERT OR REPLACE INTO recusas VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                             (*self._chave(versao, mundo, instancia, origem, destino), "GU_COLLISION", time() + 30))

    def close(self) -> None:
        self._db.close()


class RotaNativa:
    def __init__(self, acoes, registrar=None, *, recursos: ConsultaPathEngine, memoria: MemoriaRota | None = None,
                 permitir=None, raios_npc=None):
        self.acoes = acoes
        self.registrar = registrar or (lambda *args, **kwargs: None)
        self.recursos = recursos
        self.memoria = memoria
        self.permitir = permitir or (lambda mundo, instancia, ponto: True)
        self.raios_npc = raios_npc or {}

    def _estado(self):
        posicao = self.acoes.posicao
        if posicao is None or not all(map(isfinite, posicao)) or self.acoes.estado == FAINTING:
            raise ErroRota("Posição indisponível ou personagem caído. A rota foi interrompida.")
        return self.acoes.mundo_tabela, self.acoes.mundo_id, posicao

    def _colisao(self, desde: int) -> bool:
        return any(seq > desde and q.opcode == GU_COLLISION and len(q.corpo) == TAMANHO_GU_COLLISION
                   and unpack_from("<I", q.corpo)[0] == self.acoes.handle for seq, q in self.acoes.eventos)

    def _folga_npc(self, id_npc):
        # O avatar humano da prova tem raio 0,5 na tabela do jogo.
        return max(FOLGA_NPC, self.raios_npc.get(id_npc, 0.0) + 0.65)

    def _npcs_de_interacao(self, alvo: Ponto, folga: float):
        yield alvo, folga
        for obj in getattr(self.acoes, "objetos", {}).values():
            if obj.tipo == "npc" and obj.vivo and distancia_horizontal(obj.posicao, alvo) <= 8.0:
                yield obj.posicao, self._folga_npc(obj.tblidx)

    def _cruza_npcs_de_interacao(self, origem: Ponto, fim: Ponto, alvo: Ponto, folga: float) -> bool:
        return any(_cruza_npc(origem, fim, centro, margem)
                   for centro, margem in self._npcs_de_interacao(alvo, folga))

    def esta_ao_lado_do_npc(self, npc: Ponto, id_npc: int | None = None):
        posicao = self._estado()[2]
        folga = self._folga_npc(id_npc)
        return ao_alcance_do_npc(posicao, npc, folga) and all(
            abs(posicao[1] - centro[1]) > ALTURA_DE_INTERACAO or distancia_horizontal(posicao, centro) >= margem
            for centro, margem in self._npcs_de_interacao(npc, folga)
        )

    def aproximar_npc(self, npc: Ponto, id_npc: int | None = None, *, timeout: float = 180, movimentar=None) -> Ponto:
        mundo, instancia, origem = self._estado()
        if not self.permitir(mundo, instancia, origem):
            raise ErroRota("O personagem está fora da área autorizada para falar com o NPC.")
        fim = monotonic() + timeout
        if self.esta_ao_lado_do_npc(npc, id_npc):
            terminar = getattr(self.acoes, "finalizar_movimento", None)
            if terminar is None:
                return origem
            origem = terminar(fim)
            if self._estado()[:2] != (mundo, instancia) or not self.permitir(mundo, instancia, origem):
                raise ErroRota("A área autorizada mudou antes de parar ao lado do NPC.")
            if self.esta_ao_lado_do_npc(npc, id_npc):
                return origem
        deslocar = movimentar or self.chegar
        angulo = atan2(origem[2] - npc[2], origem[0] - npc[0])
        folga = self._folga_npc(id_npc)
        raio = max(2.55, folga + 0.35)
        if raio > ALCANCE_NPC - 0.35:
            raise ErroRota("O tamanho informado do NPC ocupa todo o alcance de interação.")
        for giro in (0, pi / 4, -pi / 4, pi / 2, -pi / 2, 3 * pi / 4, -3 * pi / 4, pi):
            if monotonic() >= fim:
                break
            alvo = (npc[0] + raio * cos(angulo + giro), None, npc[2] + raio * sin(angulo + giro))
            try:
                trilha = self.recursos.planejar(mundo, origem, alvo)
            except ErroRota:
                continue
            ponto = trilha[-1]
            if not ao_alcance_do_npc(ponto, npc, folga) or not self.permitir(mundo, instancia, ponto):
                continue
            if any(self._cruza_npcs_de_interacao(a, b, npc, folga) for a, b in zip([origem, *trilha], trilha)):
                continue
            restante = fim - monotonic()
            if restante <= 0:
                break
            try:
                chegada = deslocar(ponto, tolerancia=0.35, timeout=restante, evitar_npc=(npc, folga))
            except ErroRota as erro:
                self.registrar("ângulo de aproximação interrompido", motivo=str(erro), destino=ponto)
            else:
                if self.esta_ao_lado_do_npc(npc, id_npc):
                    return chegada
            novo_mundo, nova_instancia, origem = self._estado()
            if (novo_mundo, nova_instancia) != (mundo, instancia) or not self.permitir(mundo, instancia, origem):
                raise ErroRota("A área autorizada mudou durante a aproximação ao NPC.")
        raise ErroRota("Não encontrei uma parada transitável ao lado do NPC no alcance de interação.")

    def chegar(self, posicao: Destino, *, tolerancia: float = 1.5, timeout: float = 95,
               ao_avancar: AoAvancar | None = None, evitar_npc: tuple[Ponto, float] | None = None) -> Ponto:
        observador = getattr(self.acoes, "movimento_observado", None)
        pedidos_iniciais = observador.destinos_tentados if observador is not None else 0
        instancia_inicial = (self.acoes.mundo_tabela, self.acoes.mundo_id)
        try:
            return self._chegar(posicao, tolerancia=tolerancia, timeout=timeout,
                                ao_avancar=ao_avancar, evitar_npc=evitar_npc, observador=observador)
        except (ErroAcao, OSError, KeyboardInterrupt):
            if (observador is not None and (self.acoes.estado == DEST_MOVE
                                            or observador.destinos_tentados != pedidos_iniciais)
                    and (self.acoes.mundo_tabela, self.acoes.mundo_id) == instancia_inicial):
                try:
                    self.acoes.finalizar_movimento(monotonic() + 3)
                except (ErroAcao, OSError) as erro:
                    self.registrar("parada sem confirmação; encerrando sessão", motivo=str(erro))
                    self.acoes.sessao.fechar()
            raise

    def _chegar(self, posicao: Destino, *, tolerancia: float, timeout: float,
                ao_avancar: AoAvancar | None, evitar_npc: tuple[Ponto, float] | None, observador) -> Ponto:
        """Confirma a chegada e permite uma ação intermediária em posições observadas.

        O callback recebe mundo, instância, posição atual, destino projetado e o
        prazo restante. Uma rota usada pelo callback deve receber esse prazo.
        """
        x, y, z = posicao
        if not all(isfinite(p) for p in posicao if p is not None) or x is None or z is None:
            raise ErroRota("O destino da rota tem coordenadas inválidas.")
        if not isfinite(tolerancia) or not isfinite(timeout) or not 0.35 <= tolerancia <= 3 or timeout <= 0:
            raise ErroRota("O prazo ou a precisão do deslocamento é inválido.")
        fim = monotonic() + timeout
        if observador is not None:
            observador.amostrar(fim)
        mundo, instancia, origem = self._estado()
        if not self.permitir(mundo, instancia, origem):
            raise ErroRota("O personagem está fora da área autorizada para a rota.")
        trilha = self.recursos.planejar(mundo, origem, (x, y, z))
        destino = trilha[-1]
        if dist((x, z), (destino[0], destino[2])) > tolerancia or (y is not None and abs(y - destino[1]) > tolerancia):
            raise ErroRota("O destino informado está fora da posição alcançável na malha.")
        self.registrar("rota planejada", mundo=mundo, instancia=instancia, pontos=len(trilha),
                       origem=origem, destino=destino, fonte="PathEngine local")

        def verificar_parada(corredor, indice):
            if ao_avancar is None:
                return corredor, indice
            antes_mundo, antes_instancia, antes = self._estado()
            if (antes_mundo, antes_instancia) != (mundo, instancia):
                raise ErroRota("O mundo ou a instância mudou antes da parada intermediária.")
            if not self.permitir(mundo, instancia, antes):
                raise ErroRota("O personagem saiu da área autorizada antes da parada intermediária.")
            restante = fim - monotonic()
            if restante <= 0:
                raise ErroRota("Prazo de navegação esgotado antes da parada intermediária.")
            executou = ao_avancar(mundo, instancia, antes, destino, restante)
            depois_mundo, depois_instancia, depois = self._estado()
            if (depois_mundo, depois_instancia) != (mundo, instancia):
                raise ErroRota("O mundo ou a instância mudou durante a parada intermediária.")
            if not self.permitir(mundo, instancia, depois):
                raise ErroRota("O personagem saiu da área autorizada durante a parada intermediária.")
            if monotonic() >= fim:
                raise ErroRota("Prazo de navegação esgotado durante a parada intermediária.")
            if executou:
                self.registrar("parada intermediária concluída", origem=antes, posicao=depois, destino=destino)
            if depois == antes:
                return corredor, indice
            novo_corredor = self.recursos.planejar(mundo, depois, destino)
            if dist(novo_corredor[-1], destino) > tolerancia:
                raise ErroRota("O destino original deixou de ser alcançável após a parada intermediária.")
            self.registrar("rota retomada após parada intermediária", origem=depois, destino=destino,
                           pontos=len(novo_corredor))
            return novo_corredor, 1

        tentativas = 0
        interrupcoes_com_avanco = 0
        trilha, indice = verificar_parada(trilha, 1)
        while monotonic() < fim:
            atual_mundo, atual_instancia, atual = self._estado()
            if (atual_mundo, atual_instancia) != (mundo, instancia):
                raise ErroRota("O mundo ou a instância mudou durante a rota.")
            if not self.permitir(mundo, instancia, atual):
                raise ErroRota("O personagem saiu da área autorizada durante a rota.")
            if dist(atual, destino) <= tolerancia:
                terminar = getattr(self.acoes, "finalizar_movimento", None)
                if terminar is not None:
                    atual = terminar(fim)
                    if (self.acoes.mundo_tabela, self.acoes.mundo_id) != (mundo, instancia):
                        raise ErroRota("A instância mudou ao finalizar o deslocamento.")
                    if not self.permitir(mundo, instancia, atual) or dist(atual, destino) > tolerancia:
                        raise ErroRota("A parada foi confirmada fora do destino permitido.")
                self.registrar("chegada confirmada", mundo=mundo, instancia=instancia, posicao=atual, destino=destino)
                return atual
            versao = self.recursos.assinatura(mundo, atual) if self.memoria else ""
            bloqueado = self.memoria.bloqueado if self.memoria else None
            restantes = trilha[indice:]
            maximo = MAX_TRECHO_OBSERVADO if observador is not None else MAX_TRECHO
            escolha = _proximo(restantes, atual,
                               lambda a, b: bloqueado(versao, mundo, instancia, a, b) if bloqueado else False,
                               maximo=maximo)
            while escolha is not None:
                trecho = restantes[escolha]
                # O corredor diz por onde andar. Validamos também a reta solicitada ao jogo.
                if not all(self.permitir(mundo, instancia, p) for p in restantes[:escolha + 1]):
                    raise ErroRota("O corredor atravessa pontos fora da área autorizada.")
                motivo = ("corpo do NPC" if evitar_npc is not None and self._cruza_npcs_de_interacao(atual, trecho, *evitar_npc)
                          else self.recursos.validar_trecho(mundo, atual, trecho))
                if motivo == "ok":
                    break
                self.registrar("trecho recusado pela malha", origem=atual, destino=trecho, motivo=motivo)
                escolha = _proximo(restantes[:escolha], atual,
                                   lambda a, b: bloqueado(versao, mundo, instancia, a, b) if bloqueado else False,
                                   maximo=maximo)
            if escolha is None or monotonic() >= fim:
                raise ErroRota("Nenhum próximo trecho do corredor foi validado dentro do prazo.")
            if (self.acoes.mundo_tabela, self.acoes.mundo_id) != (mundo, instancia):
                raise ErroRota("O mundo ou a instância mudou durante a validação do trecho.")
            inicio = self.acoes.sequencia
            tolerancia_trecho = min(tolerancia, max(0.35, dist(atual, trecho) / 4), 0.9)
            origem = {"origem_validada": atual} if observador is not None else {}
            try:
                chegada = self.acoes.mover(trecho, tolerancia=tolerancia_trecho, timeout=fim - monotonic(), **origem)
            except ErroAcao as exc:
                if not self._colisao(inicio):
                    novo_mundo, nova_instancia, nova_posicao = self._estado()
                    if (isinstance(exc, DeslocamentoInterrompido) and (novo_mundo, nova_instancia) == (mundo, instancia)
                            and self.permitir(mundo, instancia, nova_posicao)
                            and dist(atual, nova_posicao) >= 0.35 and interrupcoes_com_avanco < 3):
                        if observador is not None:
                            nova_posicao = self.acoes.finalizar_movimento(fim)
                            if (self.acoes.mundo_tabela, self.acoes.mundo_id) != (mundo, instancia):
                                raise ErroRota("O mapa mudou durante a recuperação do trecho.") from exc
                            if not self.permitir(mundo, instancia, nova_posicao):
                                raise ErroRota("A recuperação parou fora da área autorizada.") from exc
                        interrupcoes_com_avanco += 1
                        self.registrar("avance parcial confirmado, recalculando rota", origem=atual,
                                       posicao=nova_posicao, motivo=str(exc))
                        trilha = self.recursos.planejar(mundo, nova_posicao, destino)
                        indice = 1
                        continue
                    self.registrar("movimento sem confirmação", origem=atual, destino=trecho, motivo=str(exc))
                    raise
                novo_mundo, nova_instancia, nova_posicao = self._estado()
                if (novo_mundo, nova_instancia) != (mundo, instancia):
                    raise ErroRota("O mapa mudou depois da colisão.") from exc
                if not self.permitir(mundo, instancia, nova_posicao):
                    raise ErroRota("O personagem saiu da área autorizada durante a rota.") from exc
                if self.memoria:
                    self.memoria.registrar_colisao(versao, mundo, instancia, atual, trecho)
                self.registrar("colisão observada", origem=atual, destino=trecho, motivo="GU_COLLISION")
                tentativas += 1
                if tentativas >= 3 or self.memoria is None:
                    raise ErroRota("O corredor foi interrompido por colisão confirmada pelo servidor.") from exc
                trilha = self.recursos.planejar(mundo, nova_posicao, destino)
                indice = 1
                continue
            if dist(atual, chegada) < 0.25 or dist(chegada, trecho) > tolerancia_trecho:
                raise ErroRota("O servidor não demonstrou avanço no trecho planejado.")
            mundo_efetivo, instancia_efetiva, posicao_efetiva = self._estado()
            if (mundo_efetivo, instancia_efetiva) != (mundo, instancia):
                raise ErroRota("O mapa mudou antes da confirmação do trecho.")
            if not self.permitir(mundo, instancia, posicao_efetiva):
                raise ErroRota("O personagem saiu da área autorizada durante a rota.")
            indice += escolha + 1
            self.registrar("trecho confirmado", origem=atual, destino=trecho, posicao=chegada)
            trilha, indice = verificar_parada(trilha, indice)
        raise ErroRota("Prazo de navegação esgotado antes de confirmar a chegada.")
