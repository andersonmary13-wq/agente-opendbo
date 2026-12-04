"""Catálogo dos gatilhos do servidor e planejamento pelo diário observado."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from html import unescape
from math import hypot, isfinite
from pathlib import Path
import re
from typing import Any, Iterable

from .dados import (
    CamposDoMundo, PacoteLocal, chave_empacotador, digest, grupos_de_monstro,
    ler_mundos, ler_nomes_npc, ler_recompensas,
    nome_mapa, spawn_de_mundos, tabela_textos, tabelas_textos,
)


TOKENS = re.compile(r'(?P<espaco>\s+|//[^\r\n]*|/\*.*?\*/)|"[^"]*"|[{}=;]|[^\s{}=;"]+', re.S)
ROTULOS = {
    "matar": "Derrotar",
    "saque_missao": "Obter item de missão",
    "entrega_item": "Levar item de missão",
    "objeto_item": "Obter item de objeto",
    "saque_publico": "Obter item da missão",
    "evento": "Completar evento",
    "visita": "Visitar",
    "npc_hunt": "Derrotar NPC indicado",
}
OBJTYPE_NPC = 1
OBJTYPE_TOBJECT = 7


@dataclass
class No:
    tipo: str
    props: dict[str, Any] = field(default_factory=dict)
    filhos: list[No] = field(default_factory=list)

    def todos(self, tipo: str) -> Iterable[No]:
        if self.tipo == tipo:
            yield self
        for filho in self.filhos:
            yield from filho.todos(tipo)

    def diretos(self, tipo: str) -> list[No]:
        return [filho for filho in self.filhos if filho.tipo == tipo]


@dataclass
class Catalogo:
    missoes: dict[int, dict] = field(default_factory=dict)
    mapas: dict[int, dict] = field(default_factory=dict)
    grupos_monstro: dict[int, list[dict]] = field(default_factory=dict)
    fontes: dict[str, str] = field(default_factory=dict)
    pendencias: list[str] = field(default_factory=list)


def numero(value: Any, default: int | None = None) -> int | None:
    if value is None or isinstance(value, bool):
        return default
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def ids(value: Any) -> list[int]:
    items = str(value).split(";") if isinstance(value, (str, int)) else value or ()
    return [n for item in items if (n := numero(item)) is not None and 0 <= n < 4294967295]


def limpar_html(text: str) -> str:
    without_tags = re.sub(r"<[^>]*>", " ", text)
    return " ".join(unescape(without_tags).split())


def expandir_texto(text: str, nomes: dict[int, dict[int, str]], npcs: dict[int, str]) -> str:
    """Substitui as referências locais básicas usadas nos títulos e resumos."""
    types = {"etc": 13, "place": 10, "object": 11, "item": 3, "mob": 5, "skill": 7}

    def replace(match: re.Match) -> str:
        kind, index_raw = match.groups()
        idx = int(index_raw)
        if kind == "npc":
            return npcs.get(idx, match[0])
        category = types.get(kind)
        if category is None:
            return match[0]
        source = nomes.get(category, {})
        if category == 10:
            label = nome_mapa(idx, source)
            return label if idx in source else match[0]
        return source.get(idx, match[0])

    value = re.sub(r'\[metatag\s*=\s*\d+\]', "", text, flags=re.I)
    value = re.sub(r'\[([a-z]+)\s*=\s*"?([0-9]+)"?\]', replace, value, flags=re.I)
    return limpar_html(value)


def ler_trigger(raw: bytes) -> No:
    content = raw.decode("utf-8-sig", errors="replace")
    tokens = [m[0] for m in TOKENS.finditer(content) if m["espaco"] is None]

    def parse(index: int, end: str | None, tipo: str) -> tuple[No, int]:
        node = No(tipo)
        while index < len(tokens):
            current = tokens[index]
            if current == end:
                return node, index + 1
            if index + 1 >= len(tokens):
                raise ValueError(f"Token isolado em {tipo}.")
            operator = tokens[index + 1]
            if operator == "{":
                child, index = parse(index + 2, "}", current)
                node.filhos.append(child)
            elif operator == "=" and index + 3 < len(tokens) and tokens[index + 3] == ";":
                raw_value = tokens[index + 2]
                value = raw_value[1:-1] if raw_value.startswith('"') else numero(raw_value, raw_value)
                node.props[current] = value
                index += 4
            else:
                raise ValueError(f"Forma desconhecida em {tipo} próximo de {current}.")
        if end is not None:
            raise ValueError(f"Falta fechar {tipo}.")
        return node, index

    root, _ = parse(0, None, "arquivo")
    if len(root.filhos) != 1 or root.filhos[0].tipo != "CNtlTSTrigger":
        raise ValueError("O arquivo não contém um gatilho de missão único.")
    return root.filhos[0]


def selecionar_grupo(root: No) -> No:
    groups = root.diretos("CNtlTSGroup")
    return next((g for g in groups if g.props.get("gid") == 0), root)


def ids_npc(nodes: Iterable[No]) -> list[int]:
    return sorted({idx for node in nodes for npc in node.diretos("CDboTSClickNPC") for idx in ids(npc.props.get("npcidx"))})


def marcadores(reg: No, fields: CamposDoMundo | None, mundos: dict, mapas: dict) -> list[dict]:
    result = []
    for key, value in reg.props.items():
        if not re.fullmatch(r"m\d+widx", key):
            continue
        pre = key[:-4]
        mundo = mundos.get(numero(value))
        if mundo is None:
            continue
        try:
            x, y, z = (float(reg.props[f"{pre}f{axis}"]) for axis in ("x", "y", "z"))
        except (KeyError, TypeError, ValueError):
            continue
        map_id = fields.area(mundo, x, z) if fields is not None else None
        result.append({
            "world_id": mundo.id, "map_id": map_id, "mapa": nome_mapa(map_id, mapas),
            "x": x, "y": y, "z": z, "tipo": reg.props.get(pre + "pat")
        })
    return result


def objetivos_do_grupo(grupo: No, nomes: dict[int, dict[int, str]], texts: dict[int, str],
                       mob_groups: dict[int, list[dict]]) -> list[dict]:
    result = []
    for container in grupo.filhos:
        cid = numero(container.props.get("cid"))
        for event in container.diretos("CDboTSActSToCEvt"):
            p = event.props
            if p.get("etype", 0) != 0:
                continue
            event_type = numero(p.get("eitype"), -1)
            kind = {
                0: "matar", 1: "saque_missao", 2: "entrega_item", 3: "objeto_item",
                4: "saque_publico", 5: "evento", 6: "visita", 7: "npc_hunt",
            }.get(event_type)
            if kind is None:
                continue
            for slot in range(3):
                ref = numero(p.get(f"idx{slot}"))
                count = numero(p.get(f"cnt{slot}"), 0)
                name = ""
                if kind == "visita":
                    ref = numero(p.get(f"tidx{slot}"))
                    count = 1
                    name = texts.get(numero(p.get(f"it{slot}")), "")
                elif kind == "evento":
                    name = texts.get(numero(p.get("qtidx")), "")
                else:
                    category = {"matar": 5, "entrega_item": 3, "npc_hunt": 6}.get(kind, 12)
                    name = nomes.get(category, {}).get(ref, "")
                if ref is None or ref <= 0 or ref == 4294967295 or count <= 0:
                    continue
                options = mob_groups.get(ref, []) if kind == "matar" else []
                if options and not name:
                    name = options[0]["nome"]
                result.append({
                    "tipo": kind, "id": ref, "quantidade": count, "container_id": cid,
                    "texto": limpar_html(name) or f"{ROTULOS[kind]} {ref}",
                    "objeto_tipo": numero(p.get(f"otype{slot}")),
                    "world_id": numero(p.get(f"widx{slot}")),
                    "slot": slot, "action_id": numero(p.get("taid")),
                    "monstros": [candidate["id"] for candidate in options],
                    "nivel_monstros": sorted({candidate["nivel"] for candidate in options}),
                })
        for tipo in ("CDboTSCheckItem", "CDboTSCheckQItem"):
            for condition in container.diretos(tipo):
                ref = numero(condition.props.get("iidx"))
                count = numero(condition.props.get("icnt"), 0)
                if ref is None or ref <= 0 or ref == 4294967295 or count <= 0:
                    continue
                name = nomes.get(3 if tipo == "CDboTSCheckItem" else 12, {}).get(ref, "")
                result.append({
                    "tipo": "item_bolsa", "id": ref, "quantidade": count, "container_id": cid,
                    "item_missao": tipo == "CDboTSCheckQItem",
                    "texto": limpar_html(name) or f"Possuir item {ref}",
                })
        for condition in container.diretos("CDboTSScoutUse"):
            item = numero(condition.props.get("idx"))
            ref = numero(condition.props.get("tidx"))
            target = numero(condition.props.get("tt"))
            if item is None or ref is None or not 0 < item < 4294967295 or not 0 < ref < 4294967295:
                continue
            target_name = nomes.get({0: 5, 1: 6}.get(target), {}).get(ref, str(ref))
            result.append({
                "tipo": "scouter", "id": ref, "item_id": item, "scouter_tipo": target,
                "quantidade": 1, "container_id": cid, "texto": f"Analisar {limpar_html(target_name)} com o Scouter",
            })
    return sorted(result, key=lambda row: (row["container_id"] is None, row["container_id"] or 0))


def _referencias_npc(numbers: Iterable[int], names: dict[int, str], spawns: dict) -> list[dict]:
    return [{"id": idx, "nome": names.get(idx, f"NPC {idx}"), "posicoes": spawns.get(idx, [])} for idx in numbers]


def missao_do_trigger(
    root: No, path: Path, fonts: dict, npc_names: dict, npc_spawns: dict,
    fields: CamposDoMundo | None, worlds: dict
) -> dict:
    group = selecionar_grupo(root)
    start_containers = group.diretos("CDboTSContStart")
    main_starts = [node for node in start_containers if node.props.get("cid") == 0]
    start_containers = main_starts or start_containers
    props = root.props
    quest_id = numero(props.get("tid"))
    if not quest_id or not start_containers:
        raise ValueError("O gatilho não declara início ou ID de missão.")
    registers = list(group.todos("CDboTSActRegQInfo"))
    proposals = group.diretos("CDboTSContProposal")
    rewards = group.diretos("CDboTSContReward")
    first_info = (proposals or registers or [root])[0].props
    text_id = numero(first_info.get("title") or props.get("title"))
    texts: dict[int, str] = fonts["quest"]
    names = fonts["texts"]
    starts = ids_npc(start_containers)
    ends = ids_npc(rewards)
    start_positions = _referencias_npc(starts, npc_names, npc_spawns)
    end_positions = _referencias_npc(ends, npc_names, npc_spawns)
    conditions = [{"tipo": child.tipo, **child.props} for start in start_containers for child in start.filhos]
    markers = [marker for reg in registers for marker in marcadores(reg, fields, worlds, names.get(10, {}))]
    objectives = objetivos_do_grupo(group, names, texts, fonts["mob"])
    npc_steps = set(ids_npc(group.filhos))
    npc_steps.update(row["id"] for row in objectives if row["tipo"] == "scouter" and row["scouter_tipo"] == 1)
    premios = []
    for reward in rewards:
        p = reward.props
        table_id = numero(p.get("rwdtbl"))
        data = fonts.get("reward", {}).get(table_id) if p.get("usetbl") == 1 else None
        if data is not None:
            premios.append(dict(data, container_id=p.get("cid")))
        elif p.get("usetbl") != 1:
            premios.append({"container_id": p.get("cid"), "exp_base": numero(p.get("rwdexp")),
                            "zeni_base": numero(p.get("rwdzeny"))})
    return {
        "id": quest_id, "texto_id": text_id,
        "nome": expandir_texto(texts.get(text_id, ""), names, npc_names) or f"Missão {quest_id}",
        "area_descricao": expandir_texto(texts.get(first_info.get("area"), ""), names, npc_names),
        "objetivo_descricao": expandir_texto(texts.get(first_info.get("goal"), ""), names, npc_names),
        "npc_inicio": start_positions, "npc_entrega": end_positions,
        "npc_intermediario": _referencias_npc(sorted(npc_steps), npc_names, npc_spawns),
        "objetivos": objectives, "marcadores": markers,
        "recompensas": premios,
        "condicoes": conditions,
        "variantes_inicio": len(start_containers),
        "repetivel": props.get("rq") == 1,
        "condicao_repeticao": "Nova oferta do servidor após as condições de início."
        if props.get("rq") == 1 else None,
        "fonte": path.name,
    }


def carregar_catalogo(
    raiz_execucao_servidor: Path | str, raiz_cliente: Path | str | None = None,
    fonte_cpp: Path | str | None = None,
) -> Catalogo:
    server = Path(raiz_execucao_servidor)
    resource = server / "resource" if (server / "resource").is_dir() else server
    directory = resource / "server_data/table/rdf"
    nome_bin = directory / "table_text_all_data.rdf"
    mundos_bin = directory / "Table_World_Data.rdf"
    npc_bin = directory / "Table_NPC_Data.rdf"
    mob_bin = directory / "Table_MOB_Data.rdf"
    reward_bin = directory / "Table_Quest_Reward_Data.rdf"
    catalogo = Catalogo()
    names = tabelas_textos(nome_bin.read_bytes())
    mundos = ler_mundos(mundos_bin)
    npc_names = ler_nomes_npc(npc_bin, names.get(6, {}))
    catalogo.grupos_monstro = grupos_de_monstro(mob_bin, names.get(5, {}))
    catalogo.fontes.update({p.name: digest(p) for p in (nome_bin, mundos_bin, npc_bin, mob_bin)})
    reward_data = {}
    if reward_bin.is_file():
        reward_data = ler_recompensas(reward_bin)
        catalogo.fontes[reward_bin.name] = digest(reward_bin)
    else:
        catalogo.pendencias.append("A tabela de recompensas das missões não está disponível.")
    texts = {}
    fields = None
    if raiz_cliente is not None and fonte_cpp is not None:
        key = chave_empacotador(Path(fonte_cpp))
        pack_dir = Path(raiz_cliente) / "pack"
        try:
            tables = PacoteLocal(pack_dir, "tbl", key)
            item = "data/table_quest_text_data.rdf"
            blob = tables.ler(item)
            texts = tabela_textos(blob)
            catalogo.fontes[item] = sha256(blob).hexdigest()
            terrain = PacoteLocal(pack_dir, "ter", key)
            fields = CamposDoMundo(terrain)
            catalogo.fontes[terrain.indice.name] = digest(terrain.indice)
        except (FileNotFoundError, OSError, KeyError, ValueError) as exc:
            catalogo.pendencias.append(f"Recursos do cliente indisponíveis: {exc}")
    else:
        catalogo.pendencias.append("Sem a pasta do cliente e sua fonte não há nomes de missão nem ID de área do terreno.")

    spawns = spawn_de_mundos(directory, mundos, fields, names.get(10, {}), "npc")
    for positions in spawns.values():
        for p in positions:
            if p["map_id"] is not None:
                catalogo.mapas.setdefault(p["map_id"], {
                    "id": p["map_id"], "world_id": p["world_id"], "nome": p["mapa"],
                })
    fonts = {"quest": texts, "texts": names, "mob": catalogo.grupos_monstro, "reward": reward_data}
    identity = sha256()
    for path in sorted((resource / "ts/quests").glob("*.t")):
        raw = path.read_bytes()
        identity.update(path.name.encode("utf-8"))
        identity.update(sha256(raw).digest())
        try:
            root = ler_trigger(raw)
            mission = missao_do_trigger(root, path, fonts, npc_names, spawns, fields, mundos)
            quest_id = mission["id"]
            if quest_id in catalogo.missoes:
                raise ValueError(f"ID {quest_id} duplicado.")
            catalogo.missoes[quest_id] = mission
        except ValueError as exc:
            catalogo.pendencias.append(f"{path.name}: {exc}")
    catalogo.fontes["ts/quests/*.t"] = identity.hexdigest()
    return catalogo


def _conjunto(value: Any) -> set[int]:
    if not isinstance(value, (list, tuple, set, frozenset)):
        return set()
    return {i for row in value if (i := numero(row.get("id") if isinstance(row, dict) else row)) is not None}


def _same_map(place: dict, selected: Any) -> bool:
    if selected is None:
        return True
    if isinstance(selected, dict):
        world, area = numero(selected.get("world_id")), numero(selected.get("map_id", selected.get("id")))
        return ((world is None or place.get("world_id") == world)
                and (area is None or _same_map(place, area)))
    area = numero(selected)
    if area is not None:
        actual = lugar_mapa_id(place)
        return actual is not None and actual % 100000000 == area % 100000000
    return str(place.get("mapa") or "").casefold() == str(selected).casefold()


def lugar_mapa_id(place: dict) -> int | None:
    return numero(place.get("map_id"))


def _localizacoes(references: list[dict]) -> list[dict]:
    return [{"npc_id": npc["id"], "nome": npc["nome"], **position}
            for npc in references for position in npc["posicoes"]]


def _distancia(place: dict, estado: dict) -> float:
    pos = estado.get("posicao", {})
    if place.get("world_id") != estado.get("mundo_id", estado.get("world_id")):
        return float("inf")
    try:
        distance = hypot(float(place["x"]) - float(pos["x"]), float(place["z"]) - float(pos["z"]))
        return distance if isfinite(distance) else float("inf")
    except (KeyError, TypeError, ValueError):
        return float("inf")


def _estado_inicial(missao: dict, estado: dict, selecionadas: set[int] | None,
                    conhecidos: bool, entregues: set[int]) -> tuple[list[str], list[str]]:
    bloqueios, pendencias = [], []
    for cond in missao["condicoes"]:
        kind = cond["tipo"]
        if kind == "CDboTSClickNPC":
            continue
        if kind == "CDboTSCheckLvl":
            level = numero(estado.get("nivel"))
            minimum = numero(cond.get("minlvl"), 0)
            maximum = numero(cond.get("maxlvl"), 255)
            if level is None:
                pendencias.append("Nível não observado.")
            elif not minimum <= level <= maximum:
                bloqueios.append(f"Exige nível {minimum} a {maximum}.")
        elif kind in {"CDboTSCheckPCCls", "CDboTSCheckPCRace"}:
            is_class = kind == "CDboTSCheckPCCls"
            flag = numero(estado.get("classe_flag" if is_class else "raca_flag"))
            mask = numero(cond.get("clsflg" if is_class else "raceflg"))
            label = "Classe" if is_class else "Raça"
            if flag is None or mask is None:
                pendencias.append(f"{label} não confirmada pelo cliente.")
            elif (flag & mask) == 0:
                bloqueios.append(f"{label} incompatível.")
        elif kind == "CDboTSCheckClrQst":
            if not conhecidos:
                pendencias.append("Histórico de entregas não recebido.")
                continue
            all_deps, any_deps = set(ids(cond.get("and"))), set(ids(cond.get("or")))
            forbidden = set(ids(cond.get("flinknextqid"))) if cond.get("flink") == 1 else set()
            if cond.get("not", 0) != 0:
                pendencias.append("A condição de missão anterior é invertida e precisa de confirmação no cliente.")
                continue
            falta = all_deps - entregues
            if falta:
                ext = falta - selecionadas if selecionadas is not None else set()
                prefix = "Pré-requisito fora da seleção" if ext else "Pré-requisito pendente"
                bloqueios.append(f"{prefix} ({', '.join(map(str, sorted(ext or falta)))}).")
            if any_deps and not (any_deps & entregues):
                prefix = ("Pré-requisitos fora da seleção" if selecionadas is not None and not any_deps & selecionadas
                          else "Exige uma das missões")
                bloqueios.append(f"{prefix} ({', '.join(map(str, sorted(any_deps)))}).")
            if forbidden & entregues:
                bloqueios.append(f"Uma sequência posterior já foi entregue ({', '.join(map(str, sorted(forbidden & entregues)))}).")
        else:
            pendencias.append(f"A condição de início {kind} depende da oferta do cliente.")
    if missao["variantes_inicio"] > 1:
        pendencias.append("Há mais de um gatilho de início.")
    return list(dict.fromkeys(bloqueios)), list(dict.fromkeys(pendencias))


def _npc_acao(missao: dict, refs: list[dict], estado: dict, area: Any, sair: bool, tipo: str) -> tuple[dict | None, str]:
    candidates = _localizacoes(refs)
    if not candidates:
        return None, "Local do NPC ainda não confirmado."
    allowed = [row for row in candidates if _same_map(row, area)]
    if not allowed and not sair:
        target = min(candidates, key=lambda p: _distancia(p, estado))
        return None, f"Requer sair para {target['mapa'] or 'outro mapa'}."
    place = min(allowed or candidates, key=lambda p: _distancia(p, estado))
    world = estado.get("mundo_id", estado.get("world_id"))
    if world is not None and place["world_id"] != world:
        return None, f"Destino no mundo {place['world_id']}. A rota de transição não foi confirmada."
    return {"tipo": tipo, "missao_id": missao["id"], "alvo": place}, ""


def _objetivo_acao(missao: dict, active: dict, estado: dict, mapa: Any, sair: bool) -> tuple[dict | None, str]:
    observed = active.get("objetivos", [])
    if not observed:
        scouts = [objective for objective in missao["objetivos"] if objective["tipo"] == "scouter"]
        progress_container = numero(active.get("container_id"))
        if scouts and progress_container is None:
            return None, "O diário ainda precisa identificar a etapa de análise com o Scouter."
        scout_steps = [obj for obj in scouts if obj["container_id"] == progress_container]
        if scout_steps:
            if len(scout_steps) != 1 or scout_steps[0]["scouter_tipo"] != 1:
                return None, "O alvo da análise com o Scouter ainda não foi confirmado."
            objective = scout_steps[0]
            refs = [npc for npc in missao.get("npc_intermediario", []) if npc["id"] == objective["id"]]
            action, note = _npc_acao(missao, refs, estado, mapa, sair, "analisar_scouter")
            if action is not None:
                action.update(item_id=objective["item_id"], container_id=progress_container)
            return action, note
        candidate_id = numero(active.get("next_npc_table_id"))
        references = [npc for npc in missao.get("npc_intermediario", []) if npc["id"] == candidate_id]
        if references:
            action, note = _npc_acao(missao, references, estado, mapa, sair, "prosseguir_missao")
            return action, note
        return None, "O diário ainda não informou o objetivo atual."
    for objective in observed:
        total = numero(objective.get("quantidade"))
        current = numero(objective.get("atual"))
        if total is not None and current is not None and current >= total:
            continue
        kind = objective.get("tipo")
        if total is None or current is None or kind not in {"matar", "visita"}:
            return None, "O objetivo atual precisa de dados ou controle ainda indisponível."
        place = objective.get("local")
        if kind == "visita":
            target_type = numero(objective.get("objeto_tipo"))
            if target_type == OBJTYPE_NPC:
                candidate_id = numero(objective.get("id"))
                candidates = [npc for npc in missao.get("npc_intermediario", []) if npc["id"] == candidate_id]
                return _npc_acao(missao, candidates, estado, mapa, sair, "prosseguir_missao")
            if target_type != OBJTYPE_TOBJECT:
                return None, "O tipo de visita do diário ainda não está disponível no controlador."
        if place and not sair and not _same_map(place, mapa):
            return None, f"O objetivo fica em {place.get('mapa') or 'outro mapa'} e a saída está desativada."
        if not place:
            places = [p for p in missao["marcadores"] if _same_map(p, mapa)]
            if not places and missao["marcadores"] and not sair:
                target = missao["marcadores"][0]
                return None, f"O diário indica {target.get('mapa') or 'outro mapa'} e a saída está desativada."
            candidates = places or missao["marcadores"]
            if len(candidates) == 1:
                place = candidates[0]
        if kind == "visita" and not place:
            return None, "O local da visita ainda não foi confirmado."
        if place and (world := estado.get("mundo_id", estado.get("world_id"))) is not None:
            if place.get("world_id", world) != world:
                return None, f"Objetivo no mundo {place['world_id']}. A rota de transição não foi confirmada."
        target_id = objective.get("id")
        known = next((entry for entry in missao["objetivos"] if entry["id"] == target_id
                      and entry["tipo"] == kind), {})
        if kind == "matar" and not known.get("monstros"):
            return None, "A tabela local ainda não ligou o grupo do objetivo a monstros."
        action = {
            "tipo": "procurar_monstro" if kind == "matar" else "visitar",
            "missao_id": missao["id"], "alvo": place,
        }
        if kind == "matar":
            action.update(grupo_id=target_id, table_ids=known["monstros"])
        else:
            action["table_id"] = target_id
        return action, ""
    return None, "Objetivos informados completos. Aguardando o diário indicar a entrega."


def _normalizar_ativa(row: dict, mission: dict) -> dict:
    """Junta os slots do controlador nativo aos objetivos do mesmo container e ação."""
    result = dict(row)
    result["estado"] = row.get("estado") or {
        "ready": "pronta", "in_progress": "em_andamento", "failed": "falhou",
    }.get(row.get("state"), "em_andamento")
    if "objetivos" in row:
        return result
    values = row.get("event_values")
    container = numero(row.get("event_container"))
    action = numero(row.get("event_action"))
    if not isinstance(values, (list, tuple)) or container is None or action is None:
        return result
    objectives = []
    for obj in mission["objetivos"]:
        slot = numero(obj.get("slot"))
        if obj.get("container_id") != container or obj.get("action_id") != action or slot is None:
            continue
        if 0 <= slot < len(values) and (count := numero(values[slot])) is not None and count >= 0:
            objectives.append(dict(obj, atual=count))
    result["objetivos"] = objectives
    return result


def listar_missoes(catalogo: Catalogo, estado: dict, mapa: Any = None,
                  selecionadas: Iterable[int] | None = None, sair_do_mapa: bool = False,
                  repetidas: Iterable[int] = (), ofertas_consultadas: Iterable[int] = ()) -> list[dict]:
    diario = estado.get("missoes", {})
    conhece_entregues = diario.get("conhecidas") is True or diario.get("entregues_conhecidas") is True
    entregues = _conjunto(diario.get("entregues"))
    ativas = {row["id"]: row for row in diario.get("ativas", []) if isinstance(row, dict) and isinstance(row.get("id"), int)}
    disponiveis = _conjunto(diario.get("disponiveis"))
    escolhidas = set(selecionadas) if selecionadas is not None else None
    repetidas_na_sessao = set(repetidas)
    consultadas = set(ofertas_consultadas)
    resultado = []
    for m in catalogo.missoes.values():
        quest_id = m["id"]
        starts = _localizacoes(m["npc_inicio"])
        no_mapa = mapa is None or any(_same_map(p, mapa) for p in starts)
        escolhida = escolhidas is not None and quest_id in escolhidas
        if not no_mapa and not escolhida and quest_id not in ativas:
            continue
        ativo = _normalizar_ativa(ativas[quest_id], m) if quest_id in ativas else None
        selected = (escolhidas is None and no_mapa) or escolhida
        next_action = None
        if ativo is not None:
            status = ativo["estado"]
            if status == "pronta_para_entregar":
                status = "pronta"
            if status == "pronta":
                next_action, note = _npc_acao(m, m["npc_entrega"], estado, mapa, sair_do_mapa, "entregar_missao")
                if next_action is not None:
                    reward_rows = m.get("recompensas", [])
                    container = numero(ativo.get("container_id"))
                    reward = next((r for r in reward_rows if container == r["container_id"]), None)
                    if reward is not None:
                        next_action["recompensa"] = reward
                    elif container is None and len(reward_rows) == 1:
                        next_action["recompensa"] = reward_rows[0]
                    elif container is not None and reward_rows:
                        next_action, note = None, "Aguardando o contêiner de entrega indicado pelo diário."
                reason = note or "O diário indica que já pode entregar."
            elif status == "falhou":
                status, reason = "bloqueada", "O cliente marcou a missão atual como falha."
            else:
                next_action, note = _objetivo_acao(m, ativo, estado, mapa, sair_do_mapa)
                reason = note or "Cumprindo o objetivo atual do diário."
        elif m["repetivel"] and escolhidas is None and quest_id in repetidas_na_sessao:
            status, reason = "entregue", "Repetível já entregue nesta execução."
        elif quest_id in entregues and (not m["repetivel"] or quest_id not in disponiveis):
            status, reason = "entregue", "Entrega confirmada no histórico."
        else:
            bloqueios, pendentes = _estado_inicial(m, estado, escolhidas, conhece_entregues, entregues)
            if bloqueios:
                status, reason = "bloqueada", " ".join(bloqueios)
            elif quest_id in disponiveis:
                status = "disponivel"
                next_action, note = _npc_acao(m, m["npc_inicio"], estado, mapa, sair_do_mapa, "aceitar_missao")
                reason = note or "O cliente oferece a missão."
            elif diario.get("ofertas_conhecidas") is True and not pendentes:
                status, reason = "bloqueada", "O cliente não oferece a missão nesta área e neste estado."
            else:
                status = "pendente"
                reason = " ".join(pendentes) or "Requisitos conhecidos atendidos. Falta confirmar a oferta no cliente."
                if no_mapa and conhece_entregues and not pendentes and quest_id not in consultadas:
                    next_action, _ = _npc_acao(m, m["npc_inicio"], estado, mapa, sair_do_mapa, "consultar_npc")
        if not selected:
            next_action = None
        progresso = ativo.get("objetivos", []) if ativo else []
        result = dict(m, estado=status, motivo=reason, progresso=progresso,
                      no_mapa=no_mapa, selecionada=selected, proxima_acao=next_action)
        if next_action is not None and next_action.get("alvo"):
            dist = _distancia(next_action["alvo"], estado)
            result["distancia"] = dist if dist != float("inf") else None
        resultado.append(result)
    return resultado


def nivel_minimo_missao(missao: dict) -> int:
    return max((numero(cond.get("minlvl"), 1) for cond in missao.get("condicoes", [])
                if cond.get("tipo") == "CDboTSCheckLvl"), default=1)


def escolher_proxima(linhas: Iterable[dict], estado: dict, *, por_nivel: bool = False) -> dict | None:
    """Ordena as missões elegíveis e permite priorizar a faixa mínima do roteiro."""
    candidates = [row for row in linhas if row.get("proxima_acao") is not None]
    levels = {e.get("table_id"): numero(e.get("level")) for e in estado.get("entities", [])
              if isinstance(e, dict) and e.get("kind") == "mob" and numero(e.get("level")) is not None}
    level = numero(estado.get("nivel"), 1)

    def key(row: dict) -> tuple:
        status = {"pronta": 0, "em_andamento": 1, "disponivel": 2}.get(row.get("estado"), 3)
        objectives = row.get("progresso") or row.get("objetivos", [])
        difficulty = sum(
            numero(o.get("quantidade"), 1) + (
                max(0, min((levels[ref] for ref in o.get("monstros", []) if ref in levels),
                           default=min(o.get("nivel_monstros") or [level])) - level) * 3
                if o.get("tipo") == "matar" else 0
            )
            for o in objectives if o.get("tipo") not in {"visita"}
        )
        distance = row.get("distancia")
        distance = float("inf") if distance is None else distance
        if por_nivel:
            return nivel_minimo_missao(row), status, distance, difficulty, row["id"]
        return status, difficulty, distance, row["id"]

    return min(candidates, key=key, default=None)
