"""Reposição autorizada de poções na loja de Qilabiya com recibos do GameServer."""

from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field, replace
from hashlib import sha256
import json
from os.path import normcase
from pathlib import Path
import sqlite3
from struct import pack, unpack_from
from uuid import uuid4
from weakref import WeakSet

from acoes_dbo import GU_ZENI
from consumiveis_dbo import GU_ITEM_CREATE, POCOES
from Missoes.dados import registros
from sessao_dbo import ErroSessao, GAME_SUCCESS


QILABIYA = 7131101
ITENS_DE_REPOSICAO = frozenset((18011, 18012, 18021, 18022))
UG_SHOP_START, UG_SHOP_BUY, UG_SHOP_END = 4064, 4065, 4067
GU_SHOP_START, GU_SHOP_BUY, GU_SHOP_END = 5141, 5142, 5143
_TIPO_BOLSA = 27
_TIPO_LOJA_COMUM = 0
_MAX_CARRINHO = 12
_DIARIO_LOCAL = Path(__file__).resolve().parent / ".estado-local" / "compras-treino.sqlite"


@dataclass(frozen=True)
class Oferta:
    item: int
    aba: int
    posicao: int
    preco: int
    limite_pilha: int


@dataclass(frozen=True)
class PlanoCompra:
    carrinho: tuple[tuple[Oferta, int], ...]
    faltas: dict[int, int]
    vagas: set[tuple[int, int]]
    saldo: int

    @property
    def custo(self) -> int:
        return sum(oferta.preco * quantidade for oferta, quantidade in self.carrinho)


@dataclass(frozen=True)
class ResultadoReposicao:
    estado: str
    motivo: str
    comprados: dict[int, int] = field(default_factory=dict)
    saldo: int | None = None


class CompraBloqueada(ErroSessao):
    """A loja ou os limites autorizados ainda não foram confirmados."""


@dataclass(frozen=True)
class CompraPendente:
    recibo_local: str
    avatar: int
    saldo_previsto: int
    estoque_previsto: dict[int, int]
    comprados: dict[int, int]


class DiarioCompra:
    def __init__(self, arquivo: Path | str):
        self.arquivo = Path(arquivo)

    def _abrir(self):
        self.arquivo.parent.mkdir(parents=True, exist_ok=True)
        banco = sqlite3.connect(self.arquivo, timeout=2)
        try:
            banco.execute("""CREATE TABLE IF NOT EXISTS compras_pendentes (
                perfil TEXT NOT NULL, ficha INTEGER NOT NULL, recibo TEXT NOT NULL, avatar INTEGER NOT NULL,
                saldo INTEGER NOT NULL,
                unidades TEXT NOT NULL, itens TEXT NOT NULL, PRIMARY KEY (perfil, ficha))""")
        except sqlite3.Error:
            banco.close()
            raise
        return banco

    def buscar(self, perfil: str, ficha: int) -> CompraPendente | None:
        if not self.arquivo.exists():
            return None
        with closing(self._abrir()) as banco:
            linha = banco.execute("SELECT recibo, avatar, saldo, unidades, itens FROM compras_pendentes "
                                  "WHERE perfil = ? AND ficha = ?", (perfil, ficha)).fetchone()
        if linha is None:
            return None
        recibo, avatar, saldo, estoque, comprados = linha
        return CompraPendente(recibo, avatar, saldo, dict(json.loads(estoque)), dict(json.loads(comprados)))

    def guardar(self, perfil: str, ficha: int, pendente: CompraPendente) -> bool:
        with closing(self._abrir()) as banco, banco:
            cursor = banco.execute("INSERT OR IGNORE INTO compras_pendentes VALUES (?, ?, ?, ?, ?, ?, ?)",
                                   (perfil, ficha, pendente.recibo_local, pendente.avatar, pendente.saldo_previsto,
                                    json.dumps(list(pendente.estoque_previsto.items())),
                                    json.dumps(list(pendente.comprados.items()))))
            return cursor.rowcount == 1

    def concluir(self, perfil: str, ficha: int, pendente: CompraPendente) -> None:
        with closing(self._abrir()) as banco, banco:
            banco.execute("DELETE FROM compras_pendentes WHERE perfil = ? AND ficha = ? AND recibo = ?",
                          (perfil, ficha, pendente.recibo_local))


def _tabela(pasta: Path, arquivo: str, tamanho: int) -> dict[int, bytes]:
    dados = {}
    for linha in registros((pasta / arquivo).read_bytes(), tamanho):
        item, = unpack_from("<I", linha)
        if item in dados:
            raise ValueError(f"ID repetido na tabela {arquivo}.")
        dados[item] = linha
    return dados


def _pilha_utilizavel(pilha) -> bool:
    pocao = POCOES.get(pilha.item)
    return (pocao is not None and pilha.identificada and pilha.duracao == 0
            and 0 < pilha.quantidade <= pocao.limite_pilha)


def _estoque_utilizavel(bolsa, itens) -> dict[int, int]:
    estoque = dict.fromkeys(itens, 0)
    for (lugar, _), pilha in bolsa.pilhas.items():
        if 1 <= lugar <= 5 and pilha.item in estoque and _pilha_utilizavel(pilha):
            estoque[pilha.item] += pilha.quantidade
    return estoque


class ComprasTreino:
    def __init__(self, tabelas: Path | str, spawns_npc: dict, *, diario: Path | str = _DIARIO_LOCAL):
        pasta = Path(tabelas).resolve()
        itens = _tabela(pasta, "Table_Item_Data.rdf", 372)
        self._capacidades = {identidade: linha[252] for identidade, linha in itens.items()
                             if linha[4] == 1 and linha[178] == _TIPO_BOLSA and linha[252]}
        mercadores = _tabela(pasta, "Table_Merchant_Data.rdf", 516)
        npc = _tabela(pasta, "Table_NPC_Data.rdf", 500).get(QILABIYA)
        self._posicoes = tuple(spawns_npc.get(QILABIYA, ()))
        self._diario = DiarioCompra(diario)
        self._origem_perfil = normcase(str(pasta))
        self._lojas_incertas = WeakSet()
        self.ofertas: dict[int, Oferta] = {}
        if npc is None or not unpack_from("<I", npc, 448)[0] & 1:
            return
        for aba, pagina in enumerate(unpack_from("<6I", npc, 456)):
            loja = mercadores.get(pagina)
            if loja is None or loja[38] != _TIPO_LOJA_COMUM:
                continue
            for posicao, item in enumerate(unpack_from("<36I", loja, 48)):
                catalogo = itens.get(item)
                if item not in ITENS_DE_REPOSICAO or catalogo is None or catalogo[4] != 1:
                    continue
                preco, = unpack_from("<I", catalogo, 192)
                pilha = min(catalogo[186], POCOES[item].limite_pilha)
                if preco and pilha:
                    self.ofertas.setdefault(item, Oferta(item, aba, posicao, preco, pilha))

    def _vagas(self, bolsa) -> set[tuple[int, int]]:
        if not bolsa.carregada or bolsa.recargas is None:
            raise CompraBloqueada("O servidor ainda não confirmou todas as páginas da bolsa.")
        habilitadas = set()
        ocupadas = set()
        for (lugar, slot), pilha in bolsa.pilhas.items():
            if lugar == 0:
                capacidade = self._capacidades.get(pilha.item)
                if not 0 <= slot < 5 or pilha.quantidade != 1 or not capacidade or pilha.duracao != 0:
                    raise CompraBloqueada("Uma bolsa ativa está sem capacidade permanente confirmada.")
                habilitadas.update((slot + 1, pos) for pos in range(capacidade))
            elif 1 <= lugar <= 5:
                ocupadas.add((lugar, slot))
        if not ocupadas <= habilitadas:
            raise CompraBloqueada("Há posições ocupadas sem uma bolsa ativa confirmada.")
        return habilitadas - ocupadas

    @staticmethod
    def _faltas(bolsa, metas: dict[int, int]) -> dict[int, int]:
        estoque = _estoque_utilizavel(bolsa, metas)
        return {item: alvo - estoque[item] for item, alvo in metas.items() if alvo > estoque[item]}

    def _planejar(self, acoes, metas: dict[int, int], reserva: int) -> PlanoCompra:
        faltas = self._faltas(acoes.bolsa, metas)
        if not faltas:
            return PlanoCompra((), {}, set(), acoes.zeni)
        vagas = self._vagas(acoes.bolsa)
        if not vagas:
            raise CompraBloqueada("A bolsa está cheia e a compra exige uma vaga por pilha.")
        saldo = acoes.zeni
        disponivel = max(0, saldo - reserva)
        carrinho = []
        limite = min(len(vagas), _MAX_CARRINHO)
        for item in sorted(faltas):
            oferta = self.ofertas[item]
            falta = faltas[item]
            while falta > 0 and len(carrinho) < limite:
                quantidade = min(falta, oferta.limite_pilha, disponivel // oferta.preco)
                if not quantidade:
                    break
                carrinho.append((oferta, quantidade))
                disponivel -= quantidade * oferta.preco
                falta -= quantidade
        if not carrinho:
            raise CompraBloqueada("O saldo disponível acima da reserva não cobre nenhuma poção em falta.")
        return PlanoCompra(tuple(carrinho), faltas, vagas, saldo)

    def repor(self, motor, metas: dict[int, int], reserva: int) -> ResultadoReposicao:
        """Compra até a meta conforme as vagas e o saldo, sempre com confirmação antes de retornar."""
        if (type(reserva) is not int or reserva < 0 or not isinstance(metas, dict)
                or any(type(item) is not int or item not in self.ofertas or type(qtd) is not int
                       or qtd < 0 for item, qtd in metas.items())):
            return ResultadoReposicao("bloqueada", "Metas, ofertas ou reserva inválidas para Qilabiya.")
        acoes = motor.acoes
        ficha = getattr(motor.sessao, "personagem", None)
        if ficha is None or motor.sessao in self._lojas_incertas:
            return ResultadoReposicao("incerta", "Confira a ficha e o estado da loja antes de repetir.")
        auth = getattr(motor.sessao, "auth", None)
        if auth is None:
            return ResultadoReposicao("bloqueada", "O perfil da conexão ainda não foi confirmado.")
        perfil = sha256(json.dumps((self._origem_perfil, auth)).encode()).hexdigest()
        if not acoes.aguardar(lambda: acoes.bolsa.carregada and acoes.bolsa.recargas is not None
                             and acoes.zeni is not None, timeout=5):
            return ResultadoReposicao("bloqueada", "Bolsa completa e saldo ainda não foram informados pelo servidor.")
        tentativa = self._conciliar(motor, perfil, ficha.id, metas)
        if tentativa is not None:
            return tentativa
        try:
            plano = self._planejar(acoes, metas, reserva)
            if not plano.carrinho:
                return ResultadoReposicao("suficiente", "O estoque atual atende às metas.", saldo=acoes.zeni)
            origem = acoes.posicao
            mundo, instancia = acoes.mundo_tabela, acoes.mundo_id
            area = motor.mapa if motor.mapa is not None else motor.rota.localizar(mundo, origem)[0]
            locais = [(QILABIYA, p) for p in self._posicoes if p["world_id"] == mundo
                      and (motor.permitir_viagem or (area is not None and p["map_id"] == area))]
            if not locais:
                raise CompraBloqueada("Qilabiya não está no mundo e na área autorizados para esta reposição.")
            npc = motor._alcancar_npc(locais)
            if ((acoes.mundo_tabela, acoes.mundo_id) != (mundo, instancia) or npc.tipo != "npc" or npc.tblidx != QILABIYA
                    or acoes.objetos.get(npc.handle) is not npc or not npc.vivo):
                raise CompraBloqueada("A presença de Qilabiya na instância não está confirmada.")
        except ErroSessao as erro:
            return ResultadoReposicao("bloqueada", str(erro), saldo=acoes.zeni)

        try:
            desde = acoes.sequencia
            acoes.sessao.enviar(UG_SHOP_START, pack("<IB", npc.handle, _TIPO_LOJA_COMUM))
            abertura = acoes.resposta(GU_SHOP_START, desde, lambda c: len(c) == 7
                                      and unpack_from("<I", c)[0] == npc.handle and c[4] == _TIPO_LOJA_COMUM)
        except (ErroSessao, OSError):
            self._lojas_incertas.add(motor.sessao)
            return ResultadoReposicao("incerta", "A loja pode ter aberto. Releia o estado antes de repetir.")
        if unpack_from("<H", abertura.corpo, 5)[0] != GAME_SUCCESS:
            return ResultadoReposicao("recusada", "O servidor recusou a abertura da loja.", saldo=acoes.zeni)

        try:
            try:
                if ((acoes.mundo_tabela, acoes.mundo_id) != (mundo, instancia)
                        or acoes.objetos.get(npc.handle) is not npc or not npc.vivo
                        or not motor.rota.esta_ao_lado_do_npc(npc.posicao, npc.tblidx)):
                    raise CompraBloqueada("Qilabiya saiu do alcance observado após a abertura da loja.")
                plano = self._planejar(acoes, metas, reserva)
            except CompraBloqueada as erro:
                resultado = ResultadoReposicao("bloqueada", str(erro), saldo=acoes.zeni)
            else:
                resultado = self._comprar(motor, npc.handle, perfil, ficha.id, plano, metas, reserva)
        finally:
            fechada = self._fechar(acoes)
            if not fechada:
                self._lojas_incertas.add(motor.sessao)
        if not fechada:
            return replace(resultado, estado="incerta", motivo="O servidor não confirmou o fechamento da loja.")
        if resultado.estado in {"confirmada", "parcial", "suficiente"} and acoes.posicao != origem:
            try:
                motor.rota.chegar(origem, tolerancia=2.0)
            except ErroSessao as erro:
                return replace(resultado, estado="retorno_pendente", motivo=str(erro))
        return resultado

    def _conciliar(self, motor, perfil, ficha_id, metas) -> ResultadoReposicao | None:
        acoes = motor.acoes
        try:
            pendente = self._diario.buscar(perfil, ficha_id)
            if pendente is None:
                return None
            estoque = _estoque_utilizavel(acoes.bolsa, pendente.estoque_previsto)
            if (acoes.handle == pendente.avatar or acoes.zeni != pendente.saldo_previsto
                    or estoque != pendente.estoque_previsto):
                return ResultadoReposicao("incerta", "Há compra pendente e a bolsa e o saldo ainda não comprovam seu efeito.")
            self._diario.concluir(perfil, ficha_id, pendente)
        except (OSError, sqlite3.Error, ValueError, TypeError):
            return ResultadoReposicao("incerta", "O diário local da compra requer conferência antes de novo envio.")
        motor.registrar("compra conciliada pela releitura", quantidades=pendente.comprados, saldo_depois=acoes.zeni)
        estado = "parcial" if self._faltas(acoes.bolsa, metas) else "confirmada"
        return ResultadoReposicao(estado, "Bolsa e saldo confirmam o efeito após a releitura.", pendente.comprados, acoes.zeni)

    def _comprar(self, motor, handle_npc, perfil, ficha_id, plano, metas, reserva) -> ResultadoReposicao:
        acoes = motor.acoes
        if not plano.carrinho:
            return ResultadoReposicao("suficiente", "O estoque passou a atender às metas.", saldo=acoes.zeni)
        esperado = Counter((oferta.item, quantidade) for oferta, quantidade in plano.carrinho)
        estoque_antes = _estoque_utilizavel(acoes.bolsa, plano.faltas)
        bruto_antes = {item: acoes.bolsa.contar(item) for item in plano.faltas}
        totais = Counter()
        for oferta, quantidade in plano.carrinho:
            totais[oferta.item] += quantidade
        saldo_previsto = plano.saldo - plano.custo
        pendente = CompraPendente(uuid4().hex, acoes.handle, saldo_previsto,
                                  {item: estoque_antes[item] + qtd for item, qtd in totais.items()}, dict(totais))
        pedido = pack("<IB", handle_npc, len(plano.carrinho))
        pedido += b"".join(pack("<BBB", oferta.aba, oferta.posicao, qtd) for oferta, qtd in plano.carrinho)
        motor.registrar("compra de reposição planejada", npc=QILABIYA, quantidades=dict(totais),
                       saldo=plano.saldo, custo=plano.custo, reserva=reserva, vagas=len(plano.vagas))
        try:
            if not self._diario.guardar(perfil, ficha_id, pendente):
                return ResultadoReposicao("incerta", "Já existe um pedido pendente registrado para esta ficha.")
        except (OSError, sqlite3.Error):
            return ResultadoReposicao("bloqueada", "Não foi possível registrar a compra antes do envio.")
        desde = acoes.sequencia
        try:
            acoes.sessao.enviar(UG_SHOP_BUY, pedido)
            resposta = acoes.resposta(GU_SHOP_BUY, desde, lambda c: len(c) == 6
                                      and unpack_from("<I", c)[0] == handle_npc)
            codigo, = unpack_from("<H", resposta.corpo, 4)
            if codigo != GAME_SUCCESS and acoes.zeni == plano.saldo and all(
                    acoes.bolsa.contar(item) == qtd for item, qtd in bruto_antes.items()):
                self._diario.concluir(perfil, ficha_id, pendente)
                return ResultadoReposicao("recusada", f"O servidor recusou a compra (código {codigo}).", saldo=acoes.zeni)
            if codigo != GAME_SUCCESS or not acoes.aguardar(
                    lambda: self._comprovada(acoes, ficha_id, desde, esperado, plano.vagas, saldo_previsto)
                    and _estoque_utilizavel(acoes.bolsa, totais) == pendente.estoque_previsto,
                    timeout=5):
                return ResultadoReposicao("incerta", "A compra exige conferir as pilhas criadas e o saldo atual.")
            self._diario.concluir(perfil, ficha_id, pendente)
        except (ErroSessao, OSError, sqlite3.Error):
            return ResultadoReposicao("incerta", "A confirmação da compra ficou pendente. Um novo pedido seria inseguro.")
        faltas = self._faltas(acoes.bolsa, metas)
        motor.registrar("compra de reposição confirmada", npc=QILABIYA, quantidades=dict(totais),
                       saldo_antes=plano.saldo, saldo_depois=acoes.zeni, custo=plano.custo, faltas=faltas)
        if faltas:
            motivo = "A compra coube na reserva e nas vagas. Parte da meta continua pendente."
        else:
            motivo = "O servidor confirmou as poções e o Zeni debitado."
        return ResultadoReposicao("parcial" if faltas else "confirmada", motivo, dict(totais), acoes.zeni)

    @staticmethod
    def _comprovada(acoes, ficha_id, desde, esperado, vagas, saldo_previsto) -> bool:
        confirmado = Counter()
        criadas = set()
        saldo_confirmado = False
        for numero, quadro in acoes.eventos:
            if numero <= desde:
                continue
            corpo = quadro.corpo
            if quadro.opcode == GU_ITEM_CREATE and len(corpo) == 137 and corpo[136] == 1:
                handle, item, dono, lugar, posicao, qtd = unpack_from("<I8xIIBBB", corpo)
                local = (lugar, posicao)
                if dono != ficha_id or (item, qtd) not in esperado or local not in vagas:
                    continue
                pilha = acoes.bolsa.pilhas.get(local)
                if (pilha is not None and pilha.handle == handle and pilha.item == item and pilha.quantidade == qtd
                        and _pilha_utilizavel(pilha) and local not in criadas):
                    confirmado[item, qtd] += 1
                    criadas.add(local)
            elif quadro.opcode == GU_ZENI and len(corpo) == 10 and corpo[8:] == b"\0\1":
                dono, saldo = unpack_from("<II", corpo)
                if dono == acoes.handle:
                    saldo_confirmado = saldo == saldo_previsto
        return confirmado == esperado and saldo_confirmado and acoes.zeni == saldo_previsto

    @staticmethod
    def _fechar(acoes) -> bool:
        try:
            desde = acoes.sequencia
            acoes.sessao.enviar(UG_SHOP_END)
            resposta = acoes.resposta(GU_SHOP_END, desde, lambda c: len(c) == 2)
            return unpack_from("<H", resposta.corpo)[0] == GAME_SUCCESS
        except (ErroSessao, OSError):
            return False
