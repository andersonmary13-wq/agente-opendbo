"""Painel do agente para o ambiente de teste OpenDBO."""

from __future__ import annotations

import argparse
import math
import os
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from xml.etree.ElementTree import ParseError

from agente import Agente, ROTULOS_ESTADOS
from identificar_cliente import identificar
from mapa_nativo import ESTADO_NATIVO, Visor
from ponte import Ponte
from ponte_servidor import PonteServidor

CLIENTE = Path(os.environ.get("AGENTE_DBO_CLIENTE", "OpenDBO"))
FONTE = Path(os.environ.get("AGENTE_DBO_FONTE", "OpenDBO-Core"))
SERVIDOR = Path(os.environ.get("AGENTE_DBO_SERVIDOR", str(FONTE / "DboServer/ExecutionEnv")))
DADOS = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "OpenDBO-Agente"
MODOS = {"Fazer missões": "missoes", "Farmar dinheiro": "farm_zeni", "Farmar equipamentos": "farm_equipamentos"}
FILTROS = {
    "Todos os equipamentos": "todos",
    "Só da minha classe": "minha_classe",
    "Só qualidades marcadas": "qualidades",
    "Minha classe + qualidades marcadas": "minha_classe_mais_qualidades",
}
QUALIDADES = ("Normal", "Superior", "Excellent", "Rare", "Legendary")
BG, WHITE, INK, MUTED, TEAL = "#edf2f6", "#ffffff", "#172a3b", "#506579", "#126a69"


def chave(mapa, valor):
    return next((k for k, v in mapa.items() if v == valor), next(iter(mapa)))


class Painel:
    def __init__(self, root: tk.Tk, agente: Agente, cliente: Path, servidor: Path, fonte: Path,
                 estado_nativo: Path = ESTADO_NATIVO):
        self.root, self.agente, self.cliente, self.servidor, self.fonte = root, agente, cliente, servidor, fonte
        self.estado_nativo = estado_nativo
        self.fila = Queue()
        self.erro_catalogo = ""
        self.mapas = {}
        self.personagens = {}
        self.selecionadas = set()
        self.ultimo_estado = None
        self.ultimas_linhas = None
        self.centro = None
        self.ciclo = 0
        self.remoto = isinstance(agente.ponte, PonteServidor)
        self.abrindo_vip = False
        self.conectando_vip = self.remoto
        self.fechando = False
        self.geracao_vip = 0
        root.title("Agente OpenDBO")
        root.geometry("1200x770")
        root.minsize(1020, 680)
        root.configure(background=BG)
        self.vars = {
            k: tk.StringVar(value=v) for k, v in {
                "personagem": "", "mapa": "", "raio": "32", "modo": "Farmar dinheiro",
                "filtro": "Todos os equipamentos", "vendar_ids": "", "reserva": "0",
                "frase": agente.frase, "fase": "Parado", "vinculo": "Aguardando o cliente de teste",
                "centro": "Centro na posição atual ao iniciar", "resumo": "Aguardando uma sessão",
                "previa": "",
                "pasta_cliente": str(cliente),
                "relatorio_cliente": "Escolha a pasta que contém Client.exe.",
                "endpoint_vip": agente.ponte.endpoint if self.remoto else "",
                "status_vip": "",
            }.items()
        }
        self.flags = {
            k: tk.BooleanVar(value=v) for k, v in {
                "todas": True, "fora_mapa": False, "fora_area": False,
                "identificar": False, "zeni": True,
            }.items()
        }
        self.qualidades = [tk.BooleanVar(value=True) for _ in QUALIDADES]
        self.pocoes = {
            recurso: [tk.StringVar(value=str(v)) for v in (id_, 0, 0)]
            for recurso, id_ in (("lp", 18011), ("ep", 18021))
        }
        self._estilo()
        self._montar()
        Thread(target=self._carregar, daemon=True).start()
        root.protocol("WM_DELETE_WINDOW", self.fechar)
        root.after(150, self.atualizar)

    def _estilo(self):
        s = ttk.Style(self.root)
        s.theme_use("clam")
        s.configure(".", font=("Segoe UI", 10), foreground=INK, background=BG)
        s.configure("Card.TFrame", background=WHITE)
        s.configure("Card.TLabel", background=WHITE)
        s.configure("Muted.TLabel", background=WHITE, foreground=MUTED)
        s.configure("Card.TCheckbutton", background=WHITE)
        s.configure("Title.TLabel", font=("Segoe UI", 22, "bold"))
        s.configure("Section.TLabel", font=("Segoe UI", 12, "bold"), background=WHITE)
        s.configure("Start.TButton", background=TEAL, foreground=WHITE, padding=(19, 8))
        s.map("Start.TButton", background=[("active", "#19817f")], foreground=[("active", WHITE)])
        s.configure("TButton", padding=(10, 7))
        s.configure("Treeview", rowheight=27, background=WHITE, fieldbackground=WHITE)
        s.configure("Treeview.Heading", background="#dce8ec", padding=5)
        s.configure("TNotebook.Tab", padding=(12, 6))

    def _rotulo(self, pai, texto, margem=(8, 3)):
        ttk.Label(pai, text=texto, style="Card.TLabel").pack(anchor="w", pady=margem)

    def _check(self, pai, chave_, texto, comando=None):
        return ttk.Checkbutton(pai, text=texto, variable=self.flags[chave_], style="Card.TCheckbutton", command=comando)

    def _montar(self):
        principal = ttk.Frame(self.root, padding=18)
        principal.pack(fill="both", expand=True)
        cab = ttk.Frame(principal)
        cab.pack(fill="x")
        ttk.Label(cab, text="Agente OpenDBO", style="Title.TLabel").pack(side="left")
        ttk.Label(cab, textvariable=self.vars["vinculo"]).pack(side="right")
        barra = ttk.Frame(principal, padding=(0, 10, 0, 9))
        barra.pack(fill="x")
        for texto, comando, estilo in (
            ("Iniciar", self.iniciar, "Start.TButton"), ("Pausar", self.agente.pausar, "TButton"),
            ("Retomar", self.agente.retomar, "TButton"), ("Parar", self.parar, "TButton"),
        ):
            ttk.Button(barra, text=texto, command=comando, style=estilo).pack(side="left", padx=(0, 6))
        ttk.Label(barra, textvariable=self.vars["fase"]).pack(side="right")
        ttk.Label(principal, textvariable=self.vars["frase"], style="Card.TLabel", padding=10, wraplength=1100).pack(fill="x")
        corpo = ttk.Frame(principal)
        corpo.pack(fill="both", expand=True, pady=(10, 0))
        lado = ttk.Frame(corpo, style="Card.TFrame", padding=13)
        lado.pack(side="left", fill="y", padx=(0, 10))
        self._sessao(lado)
        miolo = ttk.Frame(corpo)
        miolo.pack(side="right", fill="both", expand=True)
        ttk.Label(miolo, textvariable=self.vars["resumo"], style="Muted.TLabel", padding=10).pack(fill="x", pady=(0, 9))
        self.tabs = ttk.Notebook(miolo)
        self.tabs.pack(fill="both", expand=True)
        nativo = ttk.Frame(self.tabs, padding=8, style="Card.TFrame")
        area = ttk.Frame(self.tabs, padding=8, style="Card.TFrame")
        quests = ttk.Frame(self.tabs, padding=8, style="Card.TFrame")
        self.aba_area, self.aba_missoes = area, quests
        loja = ttk.Frame(self.tabs, padding=12, style="Card.TFrame")
        conexao = ttk.Frame(self.tabs, padding=12, style="Card.TFrame")
        self.tabs.add(nativo, text="Mapa original")
        self.tabs.add(area, text="Área de ação")
        self.tabs.add(quests, text="Missões do mapa")
        self.tabs.add(loja, text="Comércio e poções")
        self.tabs.add(conexao, text="Conexão")
        ttk.Label(nativo, text="Observação da sessão nativa. Os controles de execução usam a Ponte ou o serviço VIP.",
                  style="Muted.TLabel", padding=(12, 4)).pack(anchor="w")
        Visor(nativo, self.estado_nativo, cliente=self.cliente, fonte=self.fonte).pack(fill="both", expand=True)
        self.canvas = tk.Canvas(area, bg="#e7f0ed", height=280, highlightthickness=0)
        self.canvas.pack(fill="both", expand=True)
        ttk.Label(area, text="Azul: personagem. Laranja: monstro. Verde: NPC.", padding=(0, 4),
                  style="Muted.TLabel").pack(anchor="w")
        self._tabela(quests)
        self._loja(loja)
        self._conexao(conexao)
        self.vars["modo"].trace_add("write", lambda *_: self._modo())
        self.vars["filtro"].trace_add("write", lambda *_: self._preview())
        self._modo()
        self.tabs.select(nativo)
        self._preview()

    def _sessao(self, pai):
        ttk.Label(pai, text="Sessão da Ponte / VIP", style="Section.TLabel").pack(anchor="w")
        for k, titulo, valores in (
            ("personagem", "Personagem", ()), ("mapa", "Mapa", ()), ("modo", "Modo", tuple(MODOS)),
        ):
            self._rotulo(pai, titulo)
            drop = ttk.Combobox(pai, textvariable=self.vars[k], values=valores, state="readonly", width=30)
            drop.pack(fill="x")
            if k == "personagem":
                self.combo_personagem = drop
                drop.bind("<<ComboboxSelected>>", self._personagem_escolhido)
            elif k == "mapa":
                self.combo_mapa = drop
                drop.bind("<<ComboboxSelected>>", self._mapa_escolhido)
        self._rotulo(pai, "Raio de ação (m)")
        ttk.Spinbox(pai, from_=8, to=150, increment=2, textvariable=self.vars["raio"], width=8).pack(anchor="w")
        ttk.Button(pai, text="Marcar centro na posição atual", command=self.marcar_centro).pack(fill="x", pady=(7, 2))
        ttk.Label(pai, textvariable=self.vars["centro"], style="Muted.TLabel", wraplength=255).pack(anchor="w")
        self.missao = ttk.Frame(pai, style="Card.TFrame")
        self._check(self.missao, "todas", "Todas as missões elegíveis").pack(anchor="w")
        self._check(self.missao, "fora_mapa", "Permitir etapas em outro mapa").pack(anchor="w")
        self.farm = ttk.Frame(pai, style="Card.TFrame")
        self._rotulo(self.farm, "Filtro de equipamentos")
        ttk.Combobox(self.farm, state="readonly", values=list(FILTROS),
                     textvariable=self.vars["filtro"], width=33).pack(fill="x")
        grade = ttk.Frame(self.farm, style="Card.TFrame")
        grade.pack(fill="x", pady=5)
        for i, rotulo in enumerate(QUALIDADES):
            ttk.Checkbutton(grade, text=rotulo, variable=self.qualidades[i], style="Card.TCheckbutton").grid(
                row=i // 2, column=i % 2, sticky="w")
        self._check(self.farm, "zeni", "Recolher Zeni").pack(anchor="w")
        self._check(self.farm, "identificar", "Recolher incertos para identificar").pack(anchor="w")
        ttk.Label(self.farm, textvariable=self.vars["previa"], wraplength=255, style="Muted.TLabel").pack(anchor="w", pady=7)

    def _tabela(self, pai):
        self.tree = ttk.Treeview(pai, columns=("estado","nome","npc","motivo"), show="headings")
        for k, titulo, tamanho in (
            ("estado","Estado",120), ("nome","Missão",180), ("npc","Início e entrega",165), ("motivo","Progresso ou pendência",270),
        ):
            self.tree.heading(k, text=titulo)
            self.tree.column(k, width=tamanho)
        scroll = ttk.Scrollbar(pai, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<ButtonRelease-1>", self._selecionar_missoes)

    def _loja(self, pai):
        self._check(pai, "fora_area", "Permitir visitar mercador fora da área de farm").pack(anchor="w")
        for nome, k in (("Reserva de Zeni","reserva"), ("IDs autorizados para venda, separados por vírgula","vendar_ids")):
            self._rotulo(pai, nome)
            ttk.Entry(pai, textvariable=self.vars[k]).pack(fill="x")
        self._rotulo(pai, "Reposição de poções")
        grade = ttk.Frame(pai, style="Card.TFrame")
        grade.pack(anchor="w")
        for coluna, titulo in enumerate(("Recurso", "ID do item", "Estoque mínimo", "Quantidade-alvo")):
            ttk.Label(grade, text=titulo, style="Card.TLabel").grid(row=0, column=coluna, padx=5, pady=4)
        for linha, (tipo, valores) in enumerate(self.pocoes.items(), 1):
            ttk.Label(grade, text=tipo.upper(), style="Card.TLabel").grid(row=linha, column=0)
            for c, v in enumerate(valores, 1):
                ttk.Entry(grade, textvariable=v, width=13).grid(row=linha, column=c, padx=5, pady=4)
        ttk.Label(pai, text="A próxima operação depende da confirmação do saldo e da bolsa.",
                  style="Muted.TLabel", padding=(0, 12)).pack(anchor="w")

    def _conexao(self, pai):
        ttk.Label(pai, text="Instalação do jogo", style="Section.TLabel").pack(anchor="w")
        self._rotulo(pai, "Pasta do cliente")
        linha = ttk.Frame(pai, style="Card.TFrame")
        linha.pack(fill="x")
        entrada = ttk.Entry(linha, textvariable=self.vars["pasta_cliente"])
        entrada.pack(side="left", fill="x", expand=True)
        entrada.bind("<Return>", lambda _: self._inspecionar_cliente())
        ttk.Button(linha, text="Escolher pasta", command=self._escolher_cliente).pack(side="right", padx=(7, 0))
        self.botao_inspecionar = ttk.Button(linha, text="Identificar", command=self._inspecionar_cliente)
        self.botao_inspecionar.pack(side="right", padx=(7, 0))
        ttk.Label(pai, textvariable=self.vars["relatorio_cliente"], style="Muted.TLabel",
                  wraplength=565, justify="left", padding=(0, 8, 0, 14)).pack(anchor="w")
        ttk.Label(pai, text="Serviço VIP", style="Section.TLabel").pack(anchor="w")
        self._rotulo(pai, "Endereço HTTPS do serviço")
        ttk.Entry(pai, textvariable=self.vars["endpoint_vip"]).pack(fill="x")
        self.botao_conectar = ttk.Button(pai, text="Conectar", command=self._conectar_vip)
        self.botao_conectar.pack(anchor="w", pady=(8, 4))
        ttk.Label(pai, textvariable=self.vars["status_vip"], style="Muted.TLabel",
                  wraplength=565, justify="left").pack(anchor="w")
        if self.conectando_vip:
            self.botao_conectar.state(["disabled"])

    def _escolher_cliente(self):
        anterior = Path(self.vars["pasta_cliente"].get())
        pasta = filedialog.askdirectory(parent=self.root, initialdir=anterior if anterior.is_dir() else None)
        if not pasta:
            return
        self.vars["pasta_cliente"].set(pasta)
        self._inspecionar_cliente()

    def _inspecionar_cliente(self):
        if self.botao_inspecionar.instate(["disabled"]):
            return
        pasta = self.vars["pasta_cliente"].get().strip()
        if not pasta:
            self.vars["relatorio_cliente"].set("Informe a pasta do cliente.")
            return
        self.vars["relatorio_cliente"].set("Lendo os arquivos da instalação…")
        self.botao_inspecionar.state(["disabled"])
        Thread(target=self._identificar_cliente, args=(Path(pasta),), daemon=True).start()

    def _identificar_cliente(self, pasta):
        try:
            dados = identificar(pasta)
            config, cliente = dados["configuracao"], dados["cliente"]
            host, porta = config.get("login_host"), config.get("login_porta")
            login = f"{host}:{porta}" if host and porta else "endereço completo indisponível"
            volumes = ", ".join(f"{g} ({r['volumes_encontrados']})" for g, r in dados["recursos"].items()
                                if r["indice"])
            texto = (f"Login do jogo · {login}\n"
                     f"Cliente {cliente['arquitetura']} · versão declarada {config.get('versao_declarada') or 'indisponível'}"
                     f" · SHA-256 {cliente['sha256'][:12]}…\n"
                     f"Volumes com índice encontrado · {volumes or 'nenhum'}")
        except (OSError, ValueError, ParseError) as erro:
            texto = str(erro)
        self.fila.put(("identificacao_cliente", texto))

    def _livre_para_conectar(self):
        return (self.agente.fase == "parado" and not self.abrindo_vip
                and not getattr(self.agente.ponte, "sessao", None))

    def _conectar_vip(self):
        if self.conectando_vip:
            return
        if not self._livre_para_conectar():
            self.vars["status_vip"].set("Pare a sessão antes de mudar o serviço.")
            return
        try:
            ponte = PonteServidor(self.vars["endpoint_vip"].get().strip(), os.environ.get("AGENTE_DBO_VIP_TOKEN", ""))
        except ValueError as erro:
            self.vars["status_vip"].set(str(erro))
            return
        self.conectando_vip = True
        self.botao_conectar.state(["disabled"])
        self.vars["status_vip"].set("Conferindo a identidade e as permissões no serviço.")
        Thread(target=self._listar_vip, args=(ponte,), daemon=True).start()

    def _listar_vip(self, ponte):
        try:
            self.fila.put(("conexao_pronta", (ponte, ponte.listar_personagens())))
        except RuntimeError as erro:
            self.fila.put(("conexao_recusada", str(erro)))

    def _aplicar_vip(self, ponte, personagens):
        if not self._livre_para_conectar():
            self.vars["status_vip"].set("Pare a sessão e conecte novamente.")
            return
        self.agente.vincular_instalacao(ponte.servidor_id)
        self.agente.ponte = ponte
        self.agente.estado = self.agente.catalogo = self.agente.roteiro_tutorial = None
        self.agente.contexto = self.agente.patrulha = self.agente.movimento = self.agente.acao = None
        self.agente.catalogo_itens, self.agente.catalogo_usos = {}, {}
        self.remoto = True
        self.ultimo_estado = self.ultimas_linhas = None
        self.erro_catalogo = ""
        self.mapas = ponte.mapas.copy()
        self.personagens = {p["name"]: p["id"] for p in personagens}
        self.combo_mapa.configure(values=sorted(self.mapas))
        self.combo_personagem.configure(values=list(self.personagens))
        self.vars["mapa"].set("")
        self.vars["personagem"].set(next(iter(self.personagens), ""))
        self._mapa_escolhido(None)
        aba_atual = self.tabs.select()
        self._personagem_escolhido(None)
        self.tabs.select(aba_atual)
        self.tree.delete(*self.tree.get_children())
        self.vars["endpoint_vip"].set(ponte.endpoint)
        self.vars["status_vip"].set(f"Conectado · {len(personagens)} personagens disponíveis.")
        self.agente.informar("Escolha um personagem e um modo para iniciar pelo serviço VIP.")

    def _preview(self):
        from Politicas.politicas import previa_filtro
        filtro = FILTROS[self.vars["filtro"].get()]
        self.vars["previa"].set(previa_filtro({"filtro": filtro, "qualidades": self._qualidades(),
                                                    "zeni": self.flags["zeni"].get()}))

    def _modo(self):
        if self.vars["modo"].get() == "Fazer missões":
            self.farm.pack_forget()
            self.missao.pack(fill="x", pady=7)
            self.tabs.select(self.aba_missoes)
        else:
            self.missao.pack_forget()
            self.farm.pack(fill="x", pady=3)
            self.tabs.select(self.aba_area)

    def _qualidades(self):
        return [i for i, q in enumerate(self.qualidades, 1) if q.get()]

    def _selecionar_missoes(self, _):
        if not self.flags["todas"].get():
            self.selecionadas = {int(i) for i in self.tree.selection() if i.isdigit()}

    def _personagem_escolhido(self, _):
        cid = self.personagens.get(self.vars["personagem"].get())
        if cid is not None:
            self._perfil(cid)

    def _mapa_escolhido(self, _):
        self.centro = None
        self.vars["centro"].set("Centro na posição atual ao iniciar")

    def marcar_centro(self):
        estado = self.agente.estado
        if not estado or not estado.atualizado:
            self.vars["frase"].set("Aguardando posição real no mapa.")
            return
        self.centro = estado.ponto
        self.vars["centro"].set(f"X {self.centro[0]:.1f}, Z {self.centro[1]:.1f}")

    def configuracao(self):
        raio = int(self.vars["raio"].get())
        reserva = int(self.vars["reserva"].get())
        ids = sorted({int(x.strip()) for x in self.vars["vendar_ids"].get().split(",") if x.strip()})
        if not 8 <= raio <= 150 or reserva < 0 or any(id_ <= 0 for id_ in ids):
            raise ValueError("Confira o raio, a reserva e os IDs de venda.")
        pocoes = {}
        for recurso, vars_ in self.pocoes.items():
            id_, minimo, alvo = [int(v.get()) for v in vars_]
            if min(id_, minimo, alvo) < 0 or alvo < minimo:
                raise ValueError(f"Confira a reposição de {recurso.upper()}.")
            if id_ > 0 and alvo > 0:
                pocoes[recurso] = {"id_item": id_, "minimo": minimo, "alvo": alvo}
        return {
            "modo": MODOS[self.vars["modo"].get()], "raio": raio, "centro": self.centro,
            "mapa": self.mapas.get(self.vars["mapa"].get()),
            "missoes_todas": self.flags["todas"].get(), "sair_do_mapa": self.flags["fora_mapa"].get(),
            "selecionadas": sorted(self.selecionadas),
            "saque": {"filtro": FILTROS[self.vars["filtro"].get()], "qualidades": self._qualidades(),
                      "zeni": self.flags["zeni"].get(), "identificar_incerto": self.flags["identificar"].get()},
            "comercio": {"sair_da_area": self.flags["fora_area"].get(), "vender_ids": ids,
                         "reserva_zeni": reserva, "pocoes": pocoes},
        }

    def _perfil(self, cid):
        cfg = self.agente.perfis.carregar(cid)
        self.vars["modo"].set(chave(MODOS, cfg["modo"]))
        self.vars["raio"].set(str(cfg["raio"]))
        mapa = next((nome for nome, id_ in self.mapas.items() if cfg["mapa"] == id_), None)
        self.centro = tuple(cfg["centro"]) if mapa and cfg.get("centro") else None
        estado = self.agente.estado
        if mapa is None and estado and estado.chave[1] == cid:
            mapa = estado.dados.get("map_name") or f"Mapa {estado.chave[3]}"
        self.vars["mapa"].set(mapa or "")
        self.vars["centro"].set(f"X {self.centro[0]:.1f}, Z {self.centro[1]:.1f}"
                               if self.centro else "Centro na posição atual ao iniciar")
        self.flags["todas"].set(cfg["missoes_todas"])
        self.flags["fora_mapa"].set(cfg["sair_do_mapa"])
        self.selecionadas = set(cfg["selecionadas"])
        saque, comercio = cfg["saque"], cfg["comercio"]
        self.vars["filtro"].set(chave(FILTROS, saque["filtro"]))
        self.flags["zeni"].set(saque["zeni"])
        self.flags["identificar"].set(saque["identificar_incerto"])
        for i, q in enumerate(self.qualidades, 1):
            q.set(i in saque["qualidades"])
        self.flags["fora_area"].set(comercio["sair_da_area"])
        self.vars["reserva"].set(str(comercio["reserva_zeni"]))
        self.vars["vendar_ids"].set(", ".join(map(str, comercio["vender_ids"])))
        for tipo, campos in self.pocoes.items():
            d = comercio["pocoes"].get(tipo, {})
            for k, var, padrao in zip(("id_item","minimo","alvo"), campos, (18011 if tipo == "lp" else 18021, 0, 0)):
                var.set(str(d.get(k, padrao)))

    def _carregar(self):
        if self.remoto:
            self._listar_vip(self.agente.ponte)
            return
        try:
            from Missoes.missoes import carregar_catalogo
            from Missoes.tutorial import carregar_tutorial
            from Politicas.catalogo_local import extrair_rdf
            self.fila.put(("missoes", carregar_catalogo(self.servidor, self.cliente, self.fonte)))
            self.fila.put(("tutorial", carregar_tutorial(self.servidor, self.cliente, self.fonte)))
            self.fila.put(("itens", extrair_rdf(self.servidor / "resource/server_data/table/rdf")))
        except (ImportError, OSError, ValueError, TypeError) as erro:
            self.fila.put(("erro", str(erro)))

    def iniciar(self):
        if self.conectando_vip or self.fechando:
            return
        try:
            cfg = self.configuracao()
            estado = self.agente.estado
            escolhido = self.personagens.get(self.vars["personagem"].get())
            if estado and escolhido != estado.chave[1]:
                raise ValueError("Entre no mapa com o personagem escolhido para iniciar.")
            if cfg["modo"] == "missoes" and not cfg["missoes_todas"] and not self.selecionadas:
                raise ValueError("Selecione as missões na lista do mapa.")
            if self.remoto and self.agente.ponte.sessao is None:
                if self.abrindo_vip:
                    return
                if escolhido is None:
                    raise ValueError("Escolha um personagem apresentado pelo serviço VIP.")
                self.vars["frase"].set("Aguardando o servidor autorizar a sessão do personagem.")
                self.abrindo_vip = True
                Thread(target=self._abrir_sessao_vip, args=(escolhido, cfg, self.geracao_vip), daemon=True).start()
                return
            self.agente.iniciar(cfg)
        except (ValueError, tk.TclError) as erro:
            messagebox.showwarning("Confira a sessão", str(erro), parent=self.root)

    def _abrir_sessao_vip(self, personagem, configuracao, geracao):
        try:
            self.agente.ponte.abrir_sessao(personagem)
            self.fila.put(("ativar", (geracao, configuracao)))
        except RuntimeError as erro:
            self.fila.put(("abertura_recusada", str(erro)))

    def parar(self):
        self.geracao_vip += 1
        self.agente.parar()
        if self.remoto and not self.abrindo_vip:
            try:
                self.agente.ponte.encerrar()
            except RuntimeError as erro:
                self.agente.informar(str(erro))
                return
            self.agente.estado = self.agente.contexto = self.ultimo_estado = None

    def _listar(self, e):
        try:
            linhas = self.agente.atualizar_missoes(e, self.configuracao())
        except (ValueError, TypeError, KeyError, tk.TclError):
            linhas = []
        render = []
        for q in linhas:
            refs = [p.get("nome") for k in ("npc_inicio","npc_entrega")
                    for p in (q.get(k) or []) if isinstance(p, dict) and p.get("nome")]
            render.append((str(q["id"]), (ROTULOS_ESTADOS.get(q["estado"], q["estado"]), q.get("nome"),
                                            " → ".join(dict.fromkeys(refs)), q.get("motivo",""))))
        if not render:
            render = [("pendencia", ("Aguardando", "", "", self.erro_catalogo or "Diário ou catálogo indisponível."))]
        if render != self.ultimas_linhas:
            self.tree.delete(*self.tree.get_children())
            for i, itens in render:
                self.tree.insert("", "end", iid=i, values=itens)
                if i.isdigit() and int(i) in self.selecionadas:
                    self.tree.selection_add(i)
            self.ultimas_linhas = render

    def _mapa(self, e):
        c = self.canvas
        c.delete("all")
        w, h = c.winfo_width(), c.winfo_height()
        if w <= 10 or h <= 10:
            return
        if not e:
            c.create_text(w/2, h/2, text="Aguardando coordenadas do OpenDBO", fill=MUTED)
            return
        try:
            raio = max(8, int(self.vars["raio"].get()))
        except ValueError:
            raio = 32
        x, y = w/2, h/2
        r = min(w, h)*.40
        k = r/raio
        cx, cz = self.centro or e.ponto
        c.create_oval(x-r, y-r, x+r, y+r, fill="#d3e7de", outline="#619581", width=2)
        c.create_line(x-r, y, x+r, y, fill="#b2cbbc")
        c.create_line(x, y-r, x, y+r, fill="#b2cbbc")
        entidades = e.dados.get("entities")
        for ent in entidades if isinstance(entidades, list) else []:
            if not isinstance(ent, dict) or ent.get("dead") or ent.get("kind") not in {"npc", "monster"}:
                continue
            try:
                dx, dz = float(ent["x"])-cx, float(ent["z"])-cz
            except (KeyError, TypeError, ValueError, OverflowError):
                continue
            if math.hypot(dx,dz) <= raio:
                tx, ty = x+dx*k, y-dz*k
                c.create_oval(tx-3,ty-3,tx+3,ty+3, fill="#a65430" if ent["kind"] == "monster" else "#377355", outline="")
        px, pz = e.ponto
        tx, ty = x+(px-cx)*k, y-(pz-cz)*k
        c.create_oval(tx-6, ty-6, tx+6, ty+6, fill="#176ab0", outline=WHITE, width=2)
        c.create_text(12, 12, anchor="nw", text=f"{raio} m", fill=MUTED, font=("Segoe UI", 12, "bold"))

    def atualizar(self):
        try:
            tipo, dados = self.fila.get_nowait()
            if tipo == "identificacao_cliente":
                self.vars["relatorio_cliente"].set(dados)
                self.botao_inspecionar.state(["!disabled"])
            elif tipo in {"conexao_pronta", "conexao_recusada"}:
                self.conectando_vip = False
                self.botao_conectar.state(["!disabled"])
                if tipo == "conexao_pronta":
                    self._aplicar_vip(*dados)
                else:
                    self.vars["status_vip"].set(dados)
                    if self.remoto and not self.personagens:
                        self.agente.informar(dados)
            elif tipo == "missoes" and not self.remoto:
                self.agente.catalogo = dados
            elif tipo == "tutorial" and not self.remoto:
                self.agente.roteiro_tutorial = dados
            elif tipo == "itens" and not self.remoto:
                self.agente.catalogo_itens = dados["itens"]
                self.agente.catalogo_usos = dados["usos"]
            elif tipo == "ativar":
                self.abrindo_vip = False
                geracao, configuracao = dados
                if geracao == self.geracao_vip:
                    self.agente.iniciar(configuracao)
                else:
                    self.parar()
            elif tipo == "abertura_recusada":
                self.abrindo_vip = False
                self.agente.informar(dados)
            elif tipo == "erro" and not self.remoto:
                self.erro_catalogo = dados
        except Empty:
            pass
        if self.fechando and not self.abrindo_vip:
            self.fechando = False
            if self.fechar():
                return
        e = self.agente.atualizar()
        if e:
            _, cid, _, mapa, _ = e.chave
            nome = e.personagem.get("name") or str(cid)
            nome_mapa = e.dados.get("map_name") or f"Mapa {mapa}"
            self.personagens[nome] = cid
            self.combo_personagem.configure(values=list(self.personagens))
            self.mapas[nome_mapa] = mapa
            cat = self.agente.catalogo
            if cat:
                for id_, rotulo in cat.mapas.items():
                    if isinstance(rotulo, dict):
                        rotulo = rotulo.get("nome")
                    if rotulo:
                        self.mapas[str(rotulo)] = int(id_)
            self.combo_mapa.configure(values=sorted(self.mapas))
            if not self.ultimo_estado or cid != self.ultimo_estado[0]:
                self.vars["personagem"].set(nome)
                self.vars["mapa"].set(nome_mapa)
                self._perfil(cid)
            self.ultimo_estado = cid, mapa
            foco = ("Sessão autorizada" if e.focado else "Sessão indisponível") if self.remoto else (
                "Em foco" if e.focado else "Sem foco")
            self.vars["vinculo"].set(f"{nome}  ·  {nome_mapa}  ·  {foco}")
            if self.ciclo % 8 == 0:
                self._listar(e)
        else:
            self.vars["vinculo"].set("Serviço VIP · Aguardando sessão" if self.remoto else "Aguardando o cliente de teste")
        self.ciclo += 1
        self.vars["frase"].set(self.agente.frase)
        self.vars["fase"].set({"armado":"Aguardando foco","rodando":"Em execução","pausado":"Pausado",
                               "parado":"Parado"}[self.agente.fase])
        stats = self.agente.estatisticas
        saldo = stats["zeni"] + stats["vendas"] - stats["gastos"]
        segundos = self.agente.segundos_ativos()
        taxa = f"{int(saldo * 3600 / segundos):,} Zeni/h" if segundos >= 15 else "Aguardando amostra"
        self.vars["resumo"].set(
            f"{stats['chegadas']} chegadas · {stats['bloqueios']} bloqueios · {stats['parado_s']:.1f} s sem avanço   |   "
            f"{saldo:,} Zeni líquidos · {taxa}\n"
            f"Coleta {stats['zeni']:,} · Vendas {stats['vendas']:,} · Gastos {stats['gastos']:,}   |   "
            f"{stats['equipamentos']} equipamentos confirmados"
        )
        self._mapa(e)
        self.root.after(260, self.atualizar)

    def fechar(self):
        if self.abrindo_vip:
            self.geracao_vip += 1
            self.fechando = True
            self.agente.informar("Aguardando a resposta de abertura para liberar a sessão.")
            return False
        if self.remoto and self.agente.ponte.sessao:
            self.parar()
            if self.agente.ponte.sessao and not messagebox.askokcancel(
                "Encerramento pendente",
                "O serviço ainda não confirmou a parada. Fechar este painel mesmo assim?",
                parent=self.root,
            ):
                return False
        self.agente.fechar()
        self.root.destroy()
        return True


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--cliente", type=Path, default=CLIENTE)
    p.add_argument("--servidor", type=Path, default=SERVIDOR)
    p.add_argument("--fonte", type=Path, default=FONTE)
    p.add_argument("--dados", type=Path, default=DADOS)
    p.add_argument("--estado-nativo", type=Path, default=ESTADO_NATIVO,
                   help="Arquivo de observação mostrado na aba Mapa original.")
    p.add_argument("--endpoint", help="Endereço do serviço oficial do emulador. O token vem de AGENTE_DBO_VIP_TOKEN.")
    args = p.parse_args()
    if args.endpoint:
        ponte = PonteServidor(args.endpoint, os.environ.get("AGENTE_DBO_VIP_TOKEN", ""))
    else:
        ponte = Ponte(args.cliente / "user/AgenteDBO")
    root = tk.Tk()
    Painel(root, Agente(ponte, args.dados),
          args.cliente, args.servidor, args.fonte, args.estado_nativo)
    root.mainloop()


if __name__ == "__main__":
    main()
