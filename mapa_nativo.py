"""Mapa real do OpenDBO com a posição observada da sessão nativa."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
import json
from math import isfinite
from pathlib import Path
from queue import Empty, Queue
import struct
from threading import Thread
import tkinter as tk
from tkinter import ttk

from Missoes.dados import PacoteLocal, chave_empacotador, registros, texto_utf16


ESTADO_NATIVO = Path(__file__).resolve().parent / ".estado-local/estado-nativo.json"


@dataclass(frozen=True)
class EstadoNativo:
    personagem: str
    mundo: int
    zona: int | None
    local: str
    posicao: tuple[float, float, float]
    decisao: str
    instante: datetime
    treino: str = ""


def _rotulo_treino(dados):
    if not isinstance(dados, dict):
        return ""
    atual, alvo = dados.get("nivel"), dados.get("nivel_alvo")
    if type(atual) is not int or type(alvo) is not int:
        return ""
    partes = [f"Treino de EXP · nível {atual} → {alvo}"]
    falta = dados.get("exp_faltante")
    if type(falta) is int and falta >= 0:
        partes.append(f"faltam {falta:,} EXP".replace(",", "."))
    taxa = dados.get("xp_por_minuto_observada")
    if type(taxa) in (int, float) and isfinite(taxa) and taxa > 0:
        partes.append(f"{taxa:,.0f} EXP/min observada".replace(",", "."))
    duracao = dados.get("segundos_restantes_estimados")
    if type(duracao) in (int, float) and isfinite(duracao) and duracao > 0 and falta != 0:
        partes.append(f"restam cerca de {max(1, round(duracao / 60))} min")
    return " · ".join(partes)


def ler_estado(caminho: Path) -> EstadoNativo:
    dados = json.loads(caminho.read_text(encoding="utf-8"))
    if not isinstance(dados, dict):
        raise ValueError("O arquivo precisa conter o estado de um personagem.")
    personagem, mundo, posicao = dados.get("personagem"), dados.get("mundo"), dados.get("posicao")
    if not isinstance(personagem, str) or not personagem.strip() or type(mundo) is not int or mundo <= 0:
        raise ValueError("O personagem ou o mundo não foi identificado.")
    if (not isinstance(posicao, list) or len(posicao) != 3
            or not all(type(p) in (int, float) and isfinite(p) for p in posicao)):
        raise ValueError("A posição precisa ter três coordenadas finitas.")
    instante = datetime.fromisoformat(dados["utc"])
    if instante.utcoffset() is None:
        raise ValueError("A data do estado precisa indicar o fuso horário.")
    area = dados.get("area")
    zona = (area // 1000) % 100 if type(area) is int and area > 0 else None
    local, decisao = dados.get("local"), dados.get("decisao")
    return EstadoNativo(personagem, mundo, zona, local if isinstance(local, str) else "",
                        tuple(posicao), decisao if isinstance(decisao, str) else "", instante,
                        _rotulo_treino(dados.get("treino")))


@dataclass(frozen=True)
class ProjecaoDoMapa:
    id: int
    mundo: int
    zona: int
    pasta: str
    origem_x: float
    origem_z: float
    escala: float

    def pixel(self, x: float, z: float) -> tuple[float, float]:
        return (self.origem_x - x) * self.escala, (self.origem_z - z) * self.escala


def carregar_projecao(cliente: Path, fonte: Path, mundo: int, zona: int):
    from PIL import Image

    chave = chave_empacotador(fonte)
    pack = cliente / "pack"
    indice = PacoteLocal(pack, "tbl", chave)
    tabela = indice.ler("data/table_worldmap_data.rdf")
    mundos = indice.ler("data/table_world_data.rdf")
    pasta = next((texto_utf16(linha[812:942]).replace("\\", "/").strip("/").casefold()
                  for linha in registros(mundos, 1108) if struct.unpack_from("<I", linha)[0] == mundo), "")
    candidatas = []
    for linha in registros(tabela, 140):
        id_mapa, id_mundo, id_zona = struct.unpack_from("<III", linha)
        if (id_mundo, id_zona) != (mundo, zona):
            continue
        x, _, z, escala = struct.unpack_from("<4f", linha, 84)
        if pasta and all(map(isfinite, (x, z, escala))) and escala > 0:
            candidatas.append(ProjecaoDoMapa(id_mapa, mundo, zona, pasta, x, z, escala))
    if len(candidatas) != 1:
        raise ValueError("Sem projeção única de mapa para este mundo e zona.")
    projecao = candidatas[0]
    texturas = PacoteLocal(pack, "tex", chave)
    nomes = [name for name in texturas.entradas
             if name.casefold().endswith(f"/{projecao.pasta}/{zona:02d}.dds")]
    if len(nomes) != 1:
        raise ValueError("O pacote não identifica uma textura única para a zona.")
    with Image.open(BytesIO(texturas.ler(nomes[0]))) as imagem:
        return projecao, imagem.convert("RGBA")


class Visor(ttk.Frame):
    def __init__(self, pai, caminho, projecao=None, imagem=None, *, cliente=None, fonte=None):
        super().__init__(pai)
        self.caminho, self.cliente, self.fonte = Path(caminho), cliente, fonte
        self.automatico = cliente is not None and fonte is not None
        self.mapa_atual = ((projecao.mundo, projecao.zona), projecao, imagem, "") if projecao else None
        self.mapa_pendente = None
        self.resultados = Queue()
        self.timer = None
        self.vista = None
        self.foto = None
        self.ultimas_posicoes = []
        self.posicao = None
        self.identidade = None
        faixa = ttk.Frame(self, padding=(12, 8))
        faixa.pack(fill="x")
        self.titulo = ttk.Label(faixa, font=("Segoe UI", 15, "bold"), text="Aguardando a sessão nativa")
        self.titulo.pack(anchor="w")
        self.estado = ttk.Label(faixa, text="", wraplength=620)
        self.estado.pack(anchor="w", pady=(4, 0))
        faixa.bind("<Configure>", lambda evento: self.estado.configure(wraplength=max(120, evento.width - 24)))
        self.canvas = tk.Canvas(self, background="#182527", highlightthickness=0, width=300, height=300)
        self.canvas.pack(padx=12, fill="both", expand=True)
        self.canvas.bind("<Configure>", lambda _: self._desenhar())
        self.rodape = ttk.Label(self, text="", padding=(12, 8))
        self.rodape.pack(anchor="w")
        self.mensagem_mapa = "Aguardando coordenadas para localizar o mapa."
        self._atualizar()

    def destroy(self):
        if self.timer is not None:
            self.after_cancel(self.timer)
        super().destroy()

    def _carregar_mapa(self, mapa):
        try:
            projecao, imagem = carregar_projecao(self.cliente, self.fonte, *mapa)
            self.resultados.put((mapa, projecao, imagem, ""))
        except ImportError:
            self.resultados.put((mapa, None, None, "O mapa original precisa da biblioteca Pillow."))
        except (OSError, ValueError, KeyError, struct.error) as erro:
            self.resultados.put((mapa, None, None, str(erro)))

    def _atualizar(self):
        try:
            resultado = self.resultados.get_nowait()
        except Empty:
            pass
        else:
            self.mapa_atual = resultado
            self.mapa_pendente = None
            self.vista = None

        try:
            dados = ler_estado(self.caminho)
        except FileNotFoundError:
            self._sem_estado("Aguardando o arquivo de observação da sessão nativa.")
        except OSError:
            self._sem_estado("O arquivo de observação está temporariamente indisponível.")
        except (ValueError, TypeError, KeyError, OverflowError):
            self._sem_estado("O arquivo de observação tem dados inválidos. Aguardando nova atualização.")
        else:
            self._mostrar(dados)
        self._desenhar()
        self.timer = self.after(350, self._atualizar)

    def _sem_estado(self, mensagem):
        self.identidade = self.posicao = None
        self.ultimas_posicoes.clear()
        self.titulo.configure(text="Aguardando a sessão nativa")
        self.estado.configure(text=mensagem)
        self.rodape.configure(text="")
        self.mensagem_mapa = "Aguardando coordenadas para localizar o mapa."

    def _mostrar(self, dados):
        x, y, z = dados.posicao
        rotulo = dados.local or f"Mundo {dados.mundo}"
        self.titulo.configure(text=f"{dados.personagem} · {rotulo}")
        idade = (datetime.now(timezone.utc) - dados.instante).total_seconds()
        decisao = dados.decisao
        if idade > 10:
            decisao = " · ".join(p for p in (f"Última atualização há {int(idade)} s", decisao) if p)
        self.estado.configure(text="\n".join(texto for texto in (decisao, dados.treino) if texto))
        self.rodape.configure(text=f"Posição observada  X {x:.1f}  Y {y:.1f}  Z {z:.1f}")
        mapa = dados.mundo, dados.zona
        identidade = dados.personagem, mapa
        if identidade != self.identidade:
            self.identidade = identidade
            self.ultimas_posicoes.clear()
            self.posicao = None
            self.vista = None
        if not self.mapa_atual or self.mapa_atual[0] != mapa:
            self.mensagem_mapa = "Mapa original indisponível para esta área."
            if self.automatico and dados.zona is not None:
                self.mensagem_mapa = "Carregando o mapa original…"
                if self.mapa_pendente is None:
                    self.mapa_pendente = mapa
                    Thread(target=self._carregar_mapa, args=(mapa,), daemon=True).start()
            return
        _, projecao, imagem, erro = self.mapa_atual
        if erro:
            self.mensagem_mapa = erro
            return
        candidato = projecao.pixel(x, z)
        if not (0 <= candidato[0] < imagem.width and 0 <= candidato[1] < imagem.height):
            self.posicao = None
            self.ultimas_posicoes.clear()
            return
        if self.posicao and sum((v - a) ** 2 for v, a in zip(self.posicao, candidato)) > 45 ** 2:
            self.ultimas_posicoes.clear()
        self.posicao = candidato
        if not self.ultimas_posicoes or self.ultimas_posicoes[-1] != candidato:
            self.ultimas_posicoes.append(candidato)
            self.ultimas_posicoes = self.ultimas_posicoes[-90:]

    def _desenhar(self):
        largura, altura = self.canvas.winfo_width(), self.canvas.winfo_height()
        dim = min(largura, altura)
        if dim < 40:
            return
        if (self.identidade is None or self.mapa_atual is None or self.mapa_atual[0] != self.identidade[1]
                or self.mapa_atual[2] is None):
            self.vista = self.foto = None
            self.canvas.delete("all")
            self.canvas.create_text(largura / 2, altura / 2, text=self.mensagem_mapa, width=largura - 24,
                                    fill="#d3e5ea", justify="center")
            return

        from PIL import Image, ImageTk

        imagem = self.mapa_atual[2]
        recorte = min(256, imagem.width, imagem.height)
        px, py = self.posicao or (600, 260)
        if self.vista:
            _, _, _, x0, y0 = self.vista
        else:
            x0 = y0 = 0
        margem = recorte / 10
        if not (x0 + margem < px < x0 + recorte - margem and y0 + margem < py < y0 + recorte - margem):
            x0 = min(imagem.width - recorte, max(0, round(px) - recorte // 2))
            y0 = min(imagem.height - recorte, max(0, round(py) - recorte // 2))
        ox, oy = (largura - dim) / 2, (altura - dim) / 2
        if self.vista != (dim, ox, oy, x0, y0):
            self.vista = dim, ox, oy, x0, y0
            amostra = imagem.crop((x0, y0, x0 + recorte, y0 + recorte))
            self.foto = ImageTk.PhotoImage(amostra.resize((dim, dim), Image.Resampling.BILINEAR), master=self)
            self.canvas.delete("all")
            self.canvas.create_image(ox, oy, anchor="nw", image=self.foto)
        self.canvas.delete("marcador")
        if self.posicao is None:
            return
        def tela(u, v):
            return ox + (u - x0) * dim / recorte, oy + (v - y0) * dim / recorte
        if len(self.ultimas_posicoes) > 1:
            historico = [n for u, v in self.ultimas_posicoes if x0 <= u <= x0 + recorte and y0 <= v <= y0 + recorte
                         for n in tela(u, v)]
            if len(historico) > 2:
                self.canvas.create_line(*historico, fill="#ffe068", width=3, tags="marcador")
        x, y = tela(px, py)
        self.canvas.create_oval(x - 8, y - 8, x + 8, y + 8, fill="#27a3ee", outline="white", width=3,
                                tags="marcador")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cliente", type=Path, required=True)
    p.add_argument("--fonte", type=Path, required=True)
    p.add_argument("--estado", type=Path, required=True)
    p.add_argument("--mundo", type=int, default=1)
    p.add_argument("--zona", type=int, default=1)
    args = p.parse_args()
    projecao, imagem = carregar_projecao(args.cliente, args.fonte, args.mundo, args.zona)
    root = tk.Tk()
    root.title("Agente DBO · Observação de missões")
    root.geometry("900x690")
    root.minsize(700, 560)
    Visor(root, args.estado, projecao, imagem).pack(fill="both", expand=True)
    root.mainloop()


if __name__ == "__main__":
    main()
