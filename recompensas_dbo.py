"""Resolve os slots da recompensa selecionável no RDF do servidor."""

from dataclasses import dataclass, replace
from hashlib import sha256
from struct import unpack_from

from Missoes.dados import registros


@dataclass(frozen=True)
class EscolhaDePremio:
    slot_base: int
    slot_subtabela: int
    item: int
    quantidade: int
    motivo: str = ""

    def parametros(self):
        slots = [0xFFFFFFFF] * 4
        slots[self.slot_base] = self.slot_subtabela
        return tuple(slots)


@dataclass(frozen=True)
class ItemDePremio:
    classe: int
    categoria: tuple[int, int, int]
    minimo: int
    maximo: int
    fisico: int
    energia: int


class RecompensasDbo:
    def __init__(self, tabelas):
        nome_itens = "Table_Item_Data.rdf"
        nome_opcoes = "Table_Quest_Reward_Select_Data.rdf"
        itens_brutos = (tabelas / nome_itens).read_bytes()
        opcoes_brutas = (tabelas / nome_opcoes).read_bytes()
        self.fontes = {nome_itens: sha256(itens_brutos).hexdigest(), nome_opcoes: sha256(opcoes_brutas).hexdigest()}
        self.itens = {unpack_from("<I", linha)[0]: ItemDePremio(
            unpack_from("<I", linha, 220)[0], (linha[178], linha[179], unpack_from("<I", linha, 180)[0]),
            linha[218], linha[219], *unpack_from("<HH", linha, 204))
            for linha in registros(itens_brutos, 372) if linha[4] == 1}
        self.opcoes = {}
        for linha in registros(opcoes_brutas, 248):
            tabela, = unpack_from("<I", linha)
            if linha[4] != 0:
                continue
            itens = []
            for slot in range(20):
                tipo, item, quantidade = unpack_from("<B3xII", linha, 8 + slot * 12)
                if tipo == 0 and item in self.itens and 1 <= quantidade <= 254:
                    itens.append((slot, item, quantidade))
            self.opcoes[tabela] = itens

    def escolher(self, premio, classe, preferido=None, *, nivel=None, ataque=None):
        opcoes = premio.get("opcoes", ())
        if len(opcoes) != 1 or opcoes[0]["tipo"] != 11 or not 0 <= classe <= 6:
            return None, ()
        remissao = opcoes[0]
        disponiveis = tuple(EscolhaDePremio(remissao["slot"], slot, item, quantidade)
                            for slot, item, quantidade in self.opcoes.get(remissao["id"], ())
                            if self.itens[item].classe & (1 << classe))
        ids = tuple(o.item for o in disponiveis)
        if preferido is not None:
            candidatos = [opcao for opcao in disponiveis if opcao.item == preferido]
            return (replace(candidatos[0], motivo="Preferência informada para a missão.")
                    if len(candidatos) == 1 else None), ids
        atuais = [opcao for opcao in disponiveis if nivel is not None
                  and self.itens[opcao.item].minimo <= nivel <= self.itens[opcao.item].maximo]
        if len(atuais) == 1:
            return replace(atuais[0], motivo="Única opção da classe utilizável no nível atual."), ids
        if not atuais or len({self.itens[o.item].categoria for o in atuais}) != 1:
            return None, ids
        _, equip, encaixe = self.itens[atuais[0].item].categoria
        if equip not in (0, 1) or not encaixe & 0b11:
            return None, ids
        if any(0xFFFF in (self.itens[o.item].fisico, self.itens[o.item].energia) for o in atuais):
            return None, ids

        # Para armas equivalentes, o foco das duas classes humanas de combate e magia
        # tem precedência sobre atributos que podem incluir equipamento ou efeitos temporários.
        if classe == 0:
            pesos, motivo = (2, 1), "Arma compatível com foco físico de Artista Marcial."
        elif classe == 1:
            pesos, motivo = (1, 2), "Arma compatível com foco de energia de Espiritualista."
        elif ataque is not None and sum(ataque) > 0:
            pesos, motivo = ataque, "Arma compatível com o perfil de ataque observado na ficha."
        else:
            return None, ids

        def pontuacao(opcao):
            item = self.itens[opcao.item]
            return pesos[0] * item.fisico + pesos[1] * item.energia

        escolha = max(atuais, key=pontuacao)
        item = self.itens[escolha.item]
        detalhe = f"{motivo} Ataque da arma {item.fisico} físico e {item.energia} de energia."
        return replace(escolha, motivo=detalhe), ids
