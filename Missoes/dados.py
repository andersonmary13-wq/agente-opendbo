"""Leitura local das tabelas e dos nomes de campo utilizados pelo OpenDBO."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from math import floor, isfinite
from pathlib import Path
from struct import Struct, unpack_from
import re


def digest(path: Path) -> str:
    with path.open("rb") as content:
        return sha256_iter(content)


def sha256_iter(content) -> str:
    digest_value = sha256()
    for block in iter(lambda: content.read(512 * 1024), b""):
        digest_value.update(block)
    return digest_value.hexdigest()


def texto_utf16(value: bytes) -> str:
    return value.decode("utf-16le", errors="replace").split("\0", 1)[0].strip()


def tabela_textos(blob: bytes) -> dict[int, str]:
    """CTextTable e CQuestTextDataTable usam um marcador e pares índice/texto."""
    if not blob or blob[0] != 1:
        raise ValueError("Marcador inesperado na tabela de textos.")
    rows = {}
    at = 1
    while at < len(blob):
        if len(blob) - at < 6:
            raise ValueError("Cabeçalho incompleto na tabela de textos.")
        idx, units = unpack_from("<IH", blob, at)
        at += 6
        end = at + units * 2
        if end > len(blob):
            raise ValueError("Entrada incompleta na tabela de textos.")
        rows.setdefault(idx, texto_utf16(blob[at:end]))
        at = end
    return rows


def tabelas_textos(blob: bytes) -> dict[int, dict[int, str]]:
    tables = {}
    at = 0
    while at < len(blob):
        if len(blob) - at < 8:
            raise ValueError("Segmento incompleto na tabela de textos.")
        group, size = unpack_from("<II", blob, at)
        at += 8
        end = at + size
        if end > len(blob):
            raise ValueError("Segmento fora da tabela de textos.")
        tables[group] = tabela_textos(blob[at:end])
        at = end
    return tables


def registros(blob: bytes, size: int):
    if not blob or blob[0] != 1 or (len(blob) - 1) % size:
        raise ValueError(f"Tamanho incompatível com registros de {size} bytes.")
    for at in range(1, len(blob), size):
        yield blob[at:at + size]


def chave_empacotador(fonte_cpp: Path) -> bytes:
    header = fonte_cpp / "DboClient/Lib/NtlPresentation/NtlPLResourcePack.h"
    match = re.search(rb'NTL_PACK_CRYPT_KEY\s+"([^"]+)"', header.read_bytes())
    if match is None:
        raise ValueError("A fonte local não declara o formato de empacotamento.")
    # CDes::DesKeyInit dobra a constante de formato em um bloco de oito bytes.
    result = bytearray(8)
    for offset, char in enumerate(match[1][:40]):
        result[offset % 8] ^= char
    return bytes(result)


def ler_indice_do_pacote(blob: bytes, chave: bytes) -> bytes:
    """Carrega um índice de recurso local da mesma forma que CNtlPLResourcePack."""
    import ctypes as c
    from ctypes import wintypes as w

    if not blob or len(blob) % 8:
        raise ValueError("O tamanho do índice de recursos é inválido.")
    api = c.WinDLL("bcrypt")
    handle = c.c_void_p
    api.BCryptOpenAlgorithmProvider.argtypes = (
        c.POINTER(handle), w.LPCWSTR, w.LPCWSTR, w.ULONG
    )
    api.BCryptSetProperty.argtypes = (handle, w.LPCWSTR, c.c_void_p, w.ULONG, w.ULONG)
    api.BCryptGetProperty.argtypes = (
        handle, w.LPCWSTR, c.c_void_p, w.ULONG, c.POINTER(w.ULONG), w.ULONG
    )
    api.BCryptGenerateSymmetricKey.argtypes = (
        handle, c.POINTER(handle), c.c_void_p, w.ULONG, c.c_void_p, w.ULONG, w.ULONG
    )
    api.BCryptDecrypt.argtypes = (
        handle, c.c_void_p, w.ULONG, c.c_void_p, c.c_void_p, w.ULONG,
        c.c_void_p, w.ULONG, c.POINTER(w.ULONG), w.ULONG
    )
    api.BCryptDestroyKey.argtypes = (handle,)
    api.BCryptCloseAlgorithmProvider.argtypes = (handle, w.ULONG)

    def checked(status: int) -> None:
        if status < 0:
            raise OSError(f"O provedor de recursos do Windows retornou {status & 0xffffffff:08x}.")

    provider, key_handle = handle(), handle()
    checked(api.BCryptOpenAlgorithmProvider(c.byref(provider), "DES", None, 0))
    try:
        ecb = c.create_unicode_buffer("ChainingModeECB")
        checked(api.BCryptSetProperty(provider, "ChainingMode", ecb, c.sizeof(ecb), 0))
        obj_size, bytes_out = w.ULONG(), w.ULONG()
        checked(api.BCryptGetProperty(
            provider, "ObjectLength", c.byref(obj_size), c.sizeof(obj_size), c.byref(bytes_out), 0
        ))
        key_object = c.create_string_buffer(obj_size.value)
        key_data = c.create_string_buffer(chave)
        checked(api.BCryptGenerateSymmetricKey(
            provider, c.byref(key_handle), key_object, obj_size.value, key_data, len(chave), 0
        ))
        src, dst = c.create_string_buffer(blob), c.create_string_buffer(len(blob))
        checked(api.BCryptDecrypt(
            key_handle, src, len(blob), None, None, 0, dst, len(blob), c.byref(bytes_out), 0
        ))
        return dst.raw[:bytes_out.value]
    finally:
        if key_handle:
            api.BCryptDestroyKey(key_handle)
        api.BCryptCloseAlgorithmProvider(provider, 0)


@dataclass(frozen=True)
class Entrada:
    unidade: int
    tamanho: int
    deslocamento: int


class PacoteLocal:
    cabecalho = Struct("<B128s3xII")

    def __init__(self, diretorio: Path, prefixo: str, chave: bytes):
        self.pasta, self.prefixo = diretorio, prefixo
        self.indice = diretorio / f"{prefixo}.pak"
        plain = ler_indice_do_pacote(self.indice.read_bytes(), chave)
        self.entradas = self.ler_entradas(plain)

    @classmethod
    def ler_entradas(cls, plain: bytes) -> dict[str, Entrada]:
        entradas = {}
        limit = len(plain) - len(plain) % cls.cabecalho.size
        if not limit or any(plain[limit:]):
            raise ValueError("O índice do pacote não tem o tamanho esperado.")
        for unidade, nome, tamanho, pos in cls.cabecalho.iter_unpack(plain[:limit]):
            key = nome.split(b"\0", 1)[0].decode("ascii").replace("\\", "/").removeprefix("./")
            if not key or key in entradas:
                raise ValueError("Entrada vazia ou duplicada no pacote local.")
            entradas[key] = Entrada(unidade, tamanho, pos)
        return entradas

    def ler(self, caminho: str, limite: int | None = None) -> bytes:
        entry = self.entradas[caminho]
        count = entry.tamanho if limite is None else min(limite, entry.tamanho)
        with (self.pasta / f"{self.prefixo}{entry.unidade}.pak").open("rb") as content:
            content.seek(entry.deslocamento)
            data = content.read(count)
        if len(data) != count:
            raise ValueError(f"Recurso com comprimento incorreto: {caminho}.")
        return data


@dataclass(frozen=True)
class Mundo:
    id: int
    recurso: str
    npc: str
    mob: str


def ler_mundos(table: Path) -> dict[int, Mundo]:
    worlds = {}
    for row in registros(table.read_bytes(), 1108):
        id = unpack_from("<I", row)[0]
        resource = row[4:37].split(b"\0", 1)[0].decode("ascii", errors="ignore").lower()
        worlds[id] = Mundo(id, resource, texto_utf16(row[254:384]), texto_utf16(row[124:254]))
    return worlds


class CamposDoMundo:
    def __init__(self, pacote: PacoteLocal):
        self.pacote = pacote
        self._geometria: dict[str, tuple[int, int, int] | None] = {}
        self._nomes: dict[tuple[str, int], int | None] = {}

    def area(self, mundo: Mundo, x: float, z: float) -> int | None:
        if not isfinite(x) or not isfinite(z):
            return None
        recurso = mundo.recurso
        prefix = f"world/{recurso}"
        if recurso not in self._geometria:
            geo = None
            filename = f"{prefix}/#######.gwp"
            if filename in self.pacote.entradas:
                data = self.pacote.ler(filename, limite=66)
                if len(data) >= 66:
                    size, count, _, _, half = unpack_from("<iiiii", data, 46)
                    if size > 0 and count > 0 and size * count == 2 * half:
                        geo = size, count, half
            self._geometria[recurso] = geo
        geo = self._geometria[recurso]
        if geo is None:
            return None
        size, count, half = geo
        col, row = (floor(x) + half) // size, (floor(z) + half) // size
        if not (0 <= col < count and 0 <= row < count):
            return None
        index = row * count + col
        key = recurso, index
        if key not in self._nomes:
            filename = f"{prefix}/fields/wfif{index}/wfpf{index}"
            area = None
            if filename in self.pacote.entradas:
                raw = self.pacote.ler(filename, limite=64).split(b"\0", 1)[0]
                if raw.isdigit():
                    area = int(raw)
            self._nomes[key] = area
        return self._nomes[key]


def nome_mapa(map_id: int | None, nomes: dict[int, str]) -> str | None:
    if map_id is None:
        return None
    label = nomes.get(map_id, "").rstrip(";")
    return label.rsplit(";", 1)[-1].strip() or f"Mapa {map_id}"


def ler_nomes_npc(tabela: Path, textos: dict[int, str]) -> dict[int, str]:
    output = {}
    for row in registros(tabela.read_bytes(), 500):
        idx = unpack_from("<I", row)[0]
        name_idx = unpack_from("<I", row, 64)[0]
        name = textos.get(name_idx) or texto_utf16(row[68:150])
        if name:
            output[idx] = name
    return output


def ler_maquinas_mascote(npcs: Path, mercadores: Path) -> dict[int, int]:
    """Retorna as máquinas de mascote com sorteio em Zeni e o preço exibido."""
    tarifas = {unpack_from("<I", linha)[0]: unpack_from("<I", linha, 44)[0]
               for linha in registros(mercadores.read_bytes(), 516) if linha[38] == 8}
    return {unpack_from("<I", linha)[0]: tarifas[mercador]
            for linha in registros(npcs.read_bytes(), 500)
            if linha[445] in (50, 56) and unpack_from("<I", linha, 448)[0] & (1 << 20)
            and (mercador := unpack_from("<I", linha, 456)[0]) in tarifas}


def ler_raios_npc(tabela: Path) -> dict[int, float]:
    raios = {}
    for linha in registros(tabela.read_bytes(), 500):
        idx, = unpack_from("<I", linha)
        raio = max(unpack_from("<ff", linha, 220))
        if isfinite(raio) and raio > 0:
            raios[idx] = raio
    return raios


def grupos_de_monstro(tabela: Path, textos: dict[int, str]) -> dict[int, list[dict]]:
    result: dict[int, list[dict]] = {}
    for row in registros(tabela.read_bytes(), 584):
        idx = unpack_from("<I", row)[0]
        group = unpack_from("<I", row, 444)[0]
        name_idx = unpack_from("<I", row, 64)[0]
        if group in (0, 4294967295):
            continue
        result.setdefault(group, []).append({
            "id": idx,
            "nome": textos.get(name_idx) or texto_utf16(row[68:150]) or f"Monstro {idx}",
            "nivel": row[183],
        })
    return result


def ler_recompensas(tabela: Path) -> dict[int, dict]:
    result = {}
    for row in registros(tabela.read_bytes(), 108):
        idx, exp, zeni = unpack_from("<III", row)
        grupos = []
        for begin in (12, 60):
            itens = []
            for slot, offset in enumerate(range(begin, begin + 48, 12)):
                reward_type, item_id, amount = unpack_from("<B3xII", row, offset)
                if reward_type != 255:
                    itens.append({"tipo": reward_type, "id": item_id, "quantidade": amount, "slot": slot})
            grupos.append(itens)
        result[idx] = {"tabela_id": idx, "exp_base": exp, "zeni_base": zeni,
                       "fixas": grupos[0], "opcoes": grupos[1]}
    return result


def spawn_de_mundos(
    table_dir: Path, worlds: dict[int, Mundo], fields: CamposDoMundo | None,
    nomes: dict[int, str], categoria: str
) -> dict[int, list[dict]]:
    resultado: dict[int, list[dict]] = {}
    if categoria not in {"npc", "mob"}:
        raise ValueError("A categoria deve ser npc ou mob.")
    for world in worlds.values():
        name = getattr(world, categoria)
        if not name or name in {"-", "null", "NULL"}:
            continue
        path = table_dir / f"{name}.rdf"
        if not path.is_file():
            continue
        for row in registros(path.read_bytes(), 84):
            idx, table_idx, x, y, z = unpack_from("<IIfff", row)
            if table_idx in (0, 4294967295) or not all(map(isfinite, (x, y, z))):
                continue
            map_id = fields.area(world, x, z) if fields is not None else None
            resultado.setdefault(table_idx, []).append({
                "world_id": world.id,
                "map_id": map_id,
                "mapa": nome_mapa(map_id, nomes),
                "spawn_id": idx,
                "x": x, "y": y, "z": z,
            })
    return resultado
