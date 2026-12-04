"""Inspeção em leitura de uma pasta de cliente do OpenDBO."""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
from pathlib import Path
from xml.etree import ElementTree

BASE_06 = "82baa73947998d9068f124e9a5f0b125110d3e787f9cce3bb145ec673de06829"
INDICES = {"tabelas": "tbl", "terreno": "ter", "roteiros": "scr"}


def sha(arquivo: Path) -> str:
    with arquivo.open("rb") as carga:
        return hashlib.file_digest(carga, "sha256").hexdigest()


def arquitetura(arquivo: Path) -> str:
    with arquivo.open("rb") as carga:
        inicio = carga.read(64)
        if len(inicio) < 64 or inicio[:2] != b"MZ":
            raise ValueError("O arquivo Client.exe não tem cabeçalho executável reconhecido.")
        offset = struct.unpack_from("<I", inicio, 60)[0]
        if offset > arquivo.stat().st_size - 6:
            raise ValueError("Cabeçalho do Client.exe incompleto.")
        carga.seek(offset)
        pe = carga.read(6)
        if pe[:4] != b"PE\0\0":
            raise ValueError("Formato do Client.exe desconhecido.")
        maquina = struct.unpack_from("<H", pe, 4)[0]
        return {0x14C: "x86", 0x8664: "x64", 0xAA64: "arm64"}.get(maquina, f"0x{maquina:X}")


def ler_configuracao(caminho: Path) -> dict:
    if not caminho.is_file():
        return {}
    if caminho.stat().st_size > 1024 * 1024:
        raise ValueError("Arquivo ConfigOptions.xml acima do tamanho esperado.")
    raiz = ElementTree.parse(caminho).getroot()
    op = raiz.find("op") if raiz.tag == "config_options" else None
    if op is None:
        return {}
    porta = op.get("port", "").strip()
    numero_porta = int(porta) if porta.isascii() and porta.isdecimal() and len(porta) <= 5 else 0
    return {
        "login_host": (op.get("ip") or "").strip() or None,
        "login_porta": numero_porta if 1 <= numero_porta <= 65535 else None,
        "versao_declarada": op.get("ver"),
    }


def identificar(pasta: Path) -> dict:
    base = pasta.resolve(strict=True)
    arquivo = base / "Client.exe"
    if not base.is_dir() or not arquivo.is_file():
        raise ValueError("Escolha a pasta que contém Client.exe.")
    identidade = sha(arquivo)
    pack = base / "pack"
    grupos = {}
    for grupo, nome in INDICES.items():
        indice = pack / f"{nome}.pak"
        volumes = sorted(
            p for p in pack.glob(f"{nome}*.pak")
            if p.is_file() and p.stem.removeprefix(nome).isdecimal()
        )
        grupos[grupo] = {
            "indice": indice.name if indice.is_file() else None,
            "sha256_indice": sha(indice) if indice.is_file() else None,
            "volumes_encontrados": len(volumes),
        }
    return {
        "pasta": str(base),
        "cliente": {"arquitetura": arquitetura(arquivo), "sha256": identidade,
                    "referencia": "OpenDBO lote 06 do teste" if identidade == BASE_06 else "build a conferir"},
        "configuracao": ler_configuracao(base / "ConfigOptions.xml"),
        "recursos": grupos,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pasta", type=Path, help="Pasta do jogo com Client.exe e pack.")
    args = parser.parse_args()
    try:
        dados = identificar(args.pasta)
    except (OSError, ValueError, ElementTree.ParseError) as erro:
        parser.error(str(erro))
    print(json.dumps(dados, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
