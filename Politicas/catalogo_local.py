"""Extração reproduzível do contrato de recuperação confirmado no código local."""

import argparse
import hashlib
import json
import re
from pathlib import Path
from struct import unpack_from


_RECUPERACAO = Path("DboShared/NtlShared2/RoModule/RoRecoveryItems.h")
_PILL_ENTRY = re.compile(r"\{\s*([0-9]+(?:\s*,\s*[0-9]+){7})\s*\}")
_RDF = {
    "itens": ("Table_Item_Data.rdf", 372),
    "usos": ("Table_Use_Item_Data.rdf", 220),
    "bolsas_drop": ("table_item_bag_list_data.rdf", 256),
    "grupos_drop": ("table_item_group_list_data.rdf", 296),
}


def extrair_pocoes(fonte):
    arquivo = Path(fonte) / _RECUPERACAO
    dados = arquivo.read_bytes()
    texto = dados.decode("utf-8")
    inicio = texto.index("Pill catalog[] = {")
    fim = texto.index("};", inicio)
    regras = {}
    for linha in _PILL_ENTRY.findall(texto[inicio:fim]):
        item, uso, efeito, cura, preco, pilha, grupo, recarga = (int(n) for n in linha.split(","))
        if not item or item in regras or efeito not in (300, 301) or not cura or not recarga:
            raise ValueError(f"Linha de recuperação inesperada para o item {item}.")
        regras[item] = {
            "id_item": item, "id_uso": uso, "id_efeito": efeito,
            "recurso": "lp" if efeito == 300 else "ep",
            "efeito": "imediato", "restaura": cura, "preco_catalogo": preco,
            "limite_pilha": pilha, "grupo_recarga": grupo, "recarga_base_ms": recarga,
        }
    if not regras:
        raise ValueError("O cabeçalho não contém o catálogo esperado.")
    return {
        "origem": _RECUPERACAO.as_posix(),
        "sha256": hashlib.sha256(dados).hexdigest(),
        "cobertura": "Contrato de consumíveis DBO aceitos pelo caminho Ragnarok. Conferir estado e oferta no cliente.",
        "itens": list(regras.values()),
    }


def _ler_rdf(pasta, nome, largura):
    dados = (pasta / nome).read_bytes()
    if not dados or dados[0] != 1 or (len(dados) - 1) % largura:
        raise ValueError(f"{nome} não segue o layout OpenDBO x64 de registros de {largura} bytes.")
    memoria = memoryview(dados)
    linhas = {}
    for inicio in range(1, len(dados), largura):
        identificador, = unpack_from("<I", memoria, inicio)
        if identificador in linhas:
            raise ValueError(f"ID duplicado em {nome}: {identificador}.")
        linhas[identificador] = memoria[inicio:inicio + largura]
    return linhas, hashlib.sha256(dados).hexdigest()


def _u32(linha, inicio):
    return unpack_from("<I", linha, inicio)[0]


def _nome(linha, inicio, fim):
    return linha[inicio:fim].tobytes().decode("utf-16-le", errors="replace").split("\0", 1)[0]


def _item(linha):
    tipo = "outro"
    if linha[178] == 28:
        tipo = "missao"
    elif linha[179] in (0, 1, 2, 3, 5, 6) and _u32(linha, 180) != 0:
        tipo = "equipamento"
    elif linha[178] in (30, 31, 79):
        tipo = "consumivel"
    return {
        "nome_de_tabela": _nome(linha, 12, 78),
        "nome_id": _u32(linha, 8), "dominio": "dbo", "tipo": tipo,
        "valido": linha[4] == 1, "tipo_do_jogo": linha[178], "tipo_de_equipamento": linha[179],
        "qualidade_de_catalogo": linha[187], "pilha_maxima": linha[186], "nivel_minimo": linha[218],
        "nivel_maximo": linha[219], "mascara_classe_dbo": _u32(linha, 220),
        "mascara_genero": _u32(linha, 224), "raca_especial": linha[229],
        "preco_catalogo": _u32(linha, 192), "valor_venda_tabela": _u32(linha, 196),
        "proibe_venda": bool(unpack_from("<H", linha, 184)[0] & 8), "id_uso": _u32(linha, 264),
    }


def _uso(linha):
    efeitos = unpack_from("<II", linha, 40)
    valores = unpack_from("<dd", linha, 52)
    return {
        "efeitos": [dict(id=efeito, tipo=linha[48 + i], valor=valores[i])
                    for i, efeito in enumerate(efeitos) if efeito not in (0, 0xFFFFFFFF)],
        "grupo_recarga": _u32(linha, 8),
        "ativacao_ms": _u32(linha, 80), "recarga_base_ms": _u32(linha, 88), "duracao_ms": _u32(linha, 96),
    }


def _entradas(linha, inicio, quantidade):
    if quantidade > 20:
        raise ValueError("A tabela de saque declara mais de vinte entradas.")
    ids = unpack_from("<20I", linha, inicio)
    pesos = unpack_from("<20I", linha, inicio + 80)
    return [{"id": ids[i], "probabilidade_tabela": pesos[i]}
            for i in range(quantidade) if ids[i] not in (0, 0xFFFFFFFF)]


def _grupo(linha):
    return {
        "nivel": linha[86], "tentativas": linha[87], "monstro_id": _u32(linha, 88),
        "tipo_monstro": _u32(linha, 92), "regra_mundo": _u32(linha, 96),
        "qualidades_de_tabela": dict(zip((2, 3, 4, 5), unpack_from("<4I", linha, 104))),
        "bolsas": _entradas(linha, 128, _u32(linha, 288)),
    }


def extrair_rdf(pasta):
    """Preserva taxas-base. Rastros de sessão e modificadores do servidor ficam separados."""
    pasta = Path(pasta)
    tabelas = {}
    manifestos = {}
    for nome, (arquivo, largura) in _RDF.items():
        tabelas[nome], manifestos[arquivo] = _ler_rdf(pasta, arquivo, largura)
    itens = {identificador: _item(linha) for identificador, linha in tabelas["itens"].items()}
    usos = {identificador: _uso(linha) for identificador, linha in tabelas["usos"].items()}
    bolsas = {}
    for identificador, linha in tabelas["bolsas_drop"].items():
        bolsas[identificador] = {
            "nivel": linha[86], "itens": _entradas(linha, 88, _u32(linha, 248))
        }
    grupos = {identificador: _grupo(linha) for identificador, linha in tabelas["grupos_drop"].items()}
    return {"sha256": manifestos, "itens": itens, "usos": usos,
            "bolsas_drop": bolsas, "grupos_drop": grupos}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fonte", help="Raiz da fonte OpenDBO ou pasta ativa de RDF.")
    parser.add_argument("--rdf", action="store_true", help="Lê as tabelas RDF do servidor ativo.")
    args = parser.parse_args()
    dados = extrair_rdf(args.fonte) if args.rdf else extrair_pocoes(args.fonte)
    print(json.dumps(dados, ensure_ascii=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
