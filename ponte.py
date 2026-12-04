"""Arquivos do cliente de teste e confirmação das ações publicadas."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


MAX_ESTADO_BYTES = 2 * 1024 * 1024
MAX_IDADE_MS = 2200


def agora_ms() -> int:
    return time.time_ns() // 1_000_000


def substituir(caminho: Path, conteudo: str) -> None:
    temporario = caminho.with_name(f".{caminho.name}.{uuid4().hex}.tmp")
    try:
        temporario.write_text(conteudo, encoding="utf-8", newline="\n")
        os.replace(temporario, caminho)
    finally:
        temporario.unlink(missing_ok=True)


@dataclass(frozen=True)
class Estado:
    dados: dict

    @property
    def personagem(self) -> dict:
        return self.dados["character"]

    @property
    def chave(self) -> tuple[str, int, int, int, str]:
        return (
            self.dados["session"],
            int(self.personagem["id"]),
            int(self.dados["world_id"]),
            int(self.dados["map_id"]),
            str(self.dados.get("instance_id", "")),
        )

    @property
    def ponto(self) -> tuple[float, float]:
        return float(self.personagem["x"]), float(self.personagem["z"])

    @property
    def focado(self) -> bool:
        return self.dados.get("control_allowed", self.dados.get("focused")) is True

    @property
    def atualizado(self) -> bool:
        idade = agora_ms() - int(self.dados["timestamp_ms"])
        return -1000 <= idade <= MAX_IDADE_MS

    @property
    def resultado(self) -> dict:
        return self.dados.get("result") or {}


class Ponte:
    def __init__(self, pasta: Path):
        self.pasta = pasta
        self.sequencia = 0

    def ler(self) -> Estado | None:
        arquivo = self.pasta / "estado.json"
        try:
            with arquivo.open("rb") as entrada:
                bruto = entrada.read(MAX_ESTADO_BYTES + 1)
            if len(bruto) > MAX_ESTADO_BYTES:
                return None
            dados = json.loads(bruto)
            if dados.get("schema") != 1 or not dados.get("session"):
                return None
            estado = Estado(dados)
            estado.chave
            estado.ponto
            int(dados["timestamp_ms"])
            return estado if estado.atualizado else None
        except (OSError, UnicodeError, ValueError, TypeError, KeyError, AttributeError):
            return None

    def enviar(self, estado: Estado, acao: str, *args: int | float | str) -> int:
        if not estado.atualizado or (acao != "stop" and not estado.focado):
            raise RuntimeError("A janela do jogo ou a sessão mudou.")
        cliente, personagem, mundo, _, _ = estado.chave
        ultimo = int(estado.resultado.get("seq", 0))
        instante = agora_ms()
        self.sequencia = max(self.sequencia + 1, instante, ultimo + 1)
        campos = [cliente, self.sequencia, mundo, personagem, instante + 2600, acao, *args]
        linha = [str(valor) for valor in campos]
        if any("\n" in valor or "\r" in valor or "\t" in valor for valor in linha):
            raise ValueError("Um campo do comando contém separador.")
        substituir(self.pasta / "comando.txt", "\t".join(linha) + "\n")
        return self.sequencia
