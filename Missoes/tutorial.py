"""Roteiro do primeiro tutorial DBO, lido dos recursos locais e do estado real."""

from __future__ import annotations

from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from struct import unpack_from
import re

from .dados import PacoteLocal, chave_empacotador, digest, registros, tabelas_textos
from .missoes import ids_npc, ler_trigger, numero, selecionar_grupo


ACAO_CONDICAO = {
    "MOUSE_DRAG": ("Mover a câmera", "tutorial_camera"),
    "IN_CHECK_POINT": ("Chegar ao ponto indicado", "move"),
    "MAINMENU_OPEN": ("Abrir o menu principal", "tutorial_abrir_menu"),
    "SKILL_OPEN": ("Abrir a janela de habilidades", "tutorial_abrir_habilidades"),
    "QUICK_SLOT_1_REG_SKILL": ("Colocar a habilidade no primeiro atalho", "tutorial_registrar_atalho"),
    "QUICK_SLOT_1_UNREG_SKILL": ("Retirar a habilidade do primeiro atalho", "tutorial_retirar_atalho"),
    "SKILL_CLOSE": ("Fechar a janela de habilidades", "tutorial_fechar_habilidades"),
    "STATUS_OPEN": ("Abrir o estado do personagem", "tutorial_abrir_status"),
    "STATUS_SCOUTER_SLOT_REG": ("Equipar o Scouter", "tutorial_equipar_scouter"),
    "STATUS_SCOUTER_SLOT_UNREG": ("Retirar o Scouter", "tutorial_desequipar_scouter"),
    "STATUS_CLOSE": ("Fechar o estado do personagem", "tutorial_fechar_status"),
    "CAPSULEKIT_OPEN": ("Abrir a bolsa", "tutorial_abrir_bolsa"),
    "CAPSULEKIT_CLOSE": ("Fechar a bolsa", "tutorial_fechar_bolsa"),
    "MOB_TARGET": ("Selecionar o monstro da etapa", "tutorial_selecionar_monstro"),
    "MOB_NORMAL_ATTACK": ("Atacar o monstro normalmente", "attack"),
    "MOB_SKILL_ATTACK": ("Usar a habilidade do primeiro atalho", "tutorial_usar_atalho"),
    "LOOT_ITEM": ("Recolher o item do treinamento", "loot"),
    "SCOUTER_USE": ("Ativar o Scouter", "tutorial_ativar_scouter"),
    "SCOUTER_POWERLEVEL": ("Analisar o monstro com o Scouter", "tutorial_analisar_monstro"),
    "SCOUTER_CLOSE": ("Fechar o Scouter", "tutorial_fechar_scouter"),
    "CINEMATIC_PLAY_FINISH": ("Aguardar o fim da cena", None),
    "QUEST_FINISH": ("Aguardar confirmação da etapa pelo cliente", None),
}

TUTORIAL_WORLD_TEMPLATE = 10000
TUTORIAL_SCRIPT = 100
SCOUTER_INICIAL = 60000000
WATER_STORAGE = 101011


@dataclass
class RoteiroTutorial:
    grupos: list[dict]
    fontes: dict[str, str]
    avisos: list[str]
    gatilhos: dict[int, dict] = field(default_factory=dict)
    kits: dict[tuple[int, int], dict] = field(default_factory=dict)


def ler_grupos_tl(source: bytes) -> list[dict]:
    """O loader C++ cria o grupo 0 implicitamente antes do primeiro TLSyncGroup."""
    body = re.sub(rb"--\[\[.*?\]\]", b"", source, flags=re.S)
    sync = re.compile(rb"^\s*TLSyncGroup\s*\(")
    condition = re.compile(rb"^\s*TLCondition\(\s*ETL_CONDITION_TYPE_([A-Z_0-9]+)\s*(?:,\s*(\d+))?")
    checkpoint = re.compile(rb"^\s*TLCheckPoint\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)")
    quest = re.compile(rb"^\s*TLExcuteQuest\(\s*(\d+)")
    narration = re.compile(rb"^\s*TLGuideMsg_Show\(DST_TUTORIAL_MESSAGE_(\d+)")
    groups: list[dict] = [{"grupo_tl": 0, "condicoes": []}]
    last_checkpoint = None
    for line_number, line in enumerate(body.splitlines(), 1):
        if sync.match(line):
            groups.append({"grupo_tl": len(groups), "condicoes": [], "linha_tl": line_number})
        elif hit := checkpoint.match(line):
            x, y, z = map(float, hit.groups())
            last_checkpoint = {"x": x, "y": y, "z": z}
        elif hit := quest.match(line):
            groups[-1]["gatilho_do_cliente"] = int(hit[1])
        elif hit := narration.match(line):
            groups[-1]["mensagem_id"] = int(hit[1])
        elif hit := condition.match(line):
            kind = hit[1].decode("ascii")
            label, action = ACAO_CONDICAO.get(kind, (f"Aguardar {kind}", None))
            reference = numero(hit[2], 0)
            entry = {
                "tipo": kind, "valor": reference, "nome": label, "acao": action,
                "linha_tl": line_number,
            }
            if kind == "IN_CHECK_POINT" and last_checkpoint is not None:
                entry["destino"] = last_checkpoint.copy()
            groups[-1]["condicoes"].append(entry)
    return groups


def ler_acoes_tqs(source: bytes) -> tuple[dict[int, dict], tuple[int, ...]]:
    # O TQS usa --[ e --] como delimitadores da sua própria sintaxe.
    npcs = {}
    events = []
    content = source.decode("ascii", errors="replace")
    action_parts = re.split(r'^\s*Action\s*\(\s*"([^"]+)"\s*\)', content, flags=re.M)
    for name, body in zip(action_parts[1::2], action_parts[2::2]):
        if name == "wait" and re.search(r'Condition\s*\(\s*"recv ts event"\s*\)', body):
            if event := re.search(r'^\s*Param\s*\(\s*"event id"\s*,\s*(\d+)\s*\)', body, re.M):
                events.append(int(event[1]))
        if name != "add npc":
            continue
        params = {key: value for key, value in re.findall(
            r'^\s*Param\s*\(\s*"(index|loc x|loc z)"\s*,\s*(-?\d+(?:\.\d+)?)\s*\)', body, re.M,
        )}
        if params.keys() >= {"index", "loc x", "loc z"}:
            idx = int(params["index"])
            npcs[idx] = {"table_id": idx, "x": float(params["loc x"]), "z": float(params["loc z"])}
    return npcs, tuple(events)


def ler_gatilho_tutorial(raw: bytes) -> dict:
    root = ler_trigger(raw)
    group = selecionar_grupo(root)
    steps = {}
    for node in group.filhos:
        p = node.props
        cid = numero(p.get("cid"))
        if cid is None:
            continue
        kind = node.tipo
        step = {"tipo": kind}
        if kind == "CDboTSContUsrSel":
            indices = sorted(int(key[3:]) for key in p if re.fullmatch(r"nid\d+", key))
            step["opcoes"] = [{"index": i, "next_container_id": p[f"nid{i}"], "text_id": p.get(f"ndesc{i}")}
                              for i in indices]
        elif kind == "CDboTSContNarration":
            step.update(proximo=p.get("oklnk"), text_id=p.get("dg"))
        elif kind == "CDboTSContEnd":
            step["entregue"] = p.get("type") == 1
        else:
            step["proximo"] = p.get("nextlnk", p.get("yeslnk"))
        sources = [i.props.get("id") for i in node.diretos("CDboTSActSendSvrEvt")]
        if sources:
            step["eventos_emitidos"] = sources
        received = [i.props.get("id") for i in node.diretos("CDboTSRcvSvrEvt")]
        if received:
            step["eventos_aguardados"] = received
        steps[cid] = step
    return {"id": root.props["tid"], "npcs": ids_npc(group.diretos("CDboTSContStart")), "passos": steps}


def _ler_kits(directory: Path) -> dict[tuple[int, int], dict]:
    names = tabelas_textos((directory / "table_text_all_data.rdf").read_bytes()).get(7, {})
    attacks = {}
    for row in registros((directory / "Table_Skill_Data.rdf").read_bytes(), 348):
        # sSKILL_TBLDAT: válida, DD/DOT, alvo selecionado e inimigo.
        if row[90] == 1 and row[99] in (0, 1) and row[108] == 1 and row[109] == 1:
            idx, title = unpack_from("<II", row)
            attacks[idx] = names.get(title, f"Habilidade {idx}")
    kits = {}
    for row in registros((directory / "table_newbie_data.rdf").read_bytes(), 200):
        _, race, job, world, tutorial = unpack_from("<IBB2xII", row)
        if race != 0 or tutorial != TUTORIAL_WORLD_TEMPLATE:
            continue
        skills = [i for i in unpack_from("<7I", row, 128) if i in attacks]
        items = unpack_from("<10I", row, 64)
        kits[(race, job)] = {
            "scouter": SCOUTER_INICIAL if SCOUTER_INICIAL in items else None,
            "destino_mundo_id": world,
            "local_exterior": dict(zip(("x", "y", "z"), unpack_from("<3f", row, 16))),
            "habilidades": [{"id": i, "nome": attacks[i]} for i in skills],
        }
    return kits


def carregar_tutorial(
    raiz_execucao_servidor: Path | str, raiz_cliente: Path | str,
    fonte_cpp: Path | str,
) -> RoteiroTutorial:
    root = Path(raiz_execucao_servidor)
    server = root / "resource" if (root / "resource").is_dir() else root
    client = Path(raiz_cliente)
    source = Path(fonte_cpp)
    loose = client / "script/tl.lua"
    data = loose.read_bytes() if loose.is_file() else PacoteLocal(
        client / "pack", "scr", chave_empacotador(source)
    ).ler("script/tl.lua")
    groups = ler_grupos_tl(data)
    hashes = {"script/tl.lua": sha256(data).hexdigest()}
    warnings = []
    tqs = server / "server_data/tqs/tqs/00100.tqs"
    tqs_data = tqs.read_bytes()
    hashes["00100.tqs"] = sha256(tqs_data).hexdigest()
    tqs_npcs, tqs_events = ler_acoes_tqs(tqs_data)
    tables = server / "server_data/table/rdf"
    spawn = tables / "Spawn_MOB_Dungeon_000.rdf"
    hashes[spawn.name] = digest(spawn)
    groups_spawn = {}
    for row in registros(spawn.read_bytes(), 84):
        _, mob, x, y, z = unpack_from("<IIfff", row)
        group = unpack_from("<I", row, 80)[0]
        if 1 <= group <= 3:
            groups_spawn[group] = {"table_id": mob, "x": x, "y": y, "z": z}
    if set(groups_spawn) != {1, 2, 3}:
        warnings.append("O template 10000 não confirmou os três grupos de treino.")
    triggers = {}
    for quest_id in sorted({g["gatilho_do_cliente"] for g in groups if "gatilho_do_cliente" in g}):
        try:
            raw = (server / f"ts/quests/{quest_id}.t").read_bytes()
            trigger = ler_gatilho_tutorial(raw)
            if trigger["id"] != quest_id:
                raise ValueError("O ID do gatilho difere do roteiro.")
            triggers[quest_id] = trigger
            hashes[f"{quest_id}.t"] = sha256(raw).hexdigest()
        except (FileNotFoundError, OSError, ValueError) as exc:
            warnings.append(f"Gatilho {quest_id} indisponível ({exc}).")
    if tqs_events[-2:] != (1101301, 1101303):
        warnings.append("O TQS local não confirmou a sequência de saída.")
    for group in groups:
        for condition in group["condicoes"]:
            kind, ref = condition["tipo"], condition["valor"]
            if kind == "QUEST_FINISH" and ref in triggers:
                npcs = triggers[ref]["npcs"]
                if len(npcs) == 1 and npcs[0] in tqs_npcs:
                    condition.update(npc_id=npcs[0], local=tqs_npcs[npcs[0]],
                                     nome=f"Concluir o diálogo do tutorial ({ref})")
                elif npcs:
                    warnings.append(f"Posição do NPC do gatilho {ref} indisponível no TQS.")
            elif kind in {"MOB_TARGET", "MOB_NORMAL_ATTACK"}:
                condition["monstro"] = groups_spawn.get(1)
            elif kind == "MOB_SKILL_ATTACK":
                condition["monstro"] = groups_spawn.get(2)
            elif kind == "LOOT_ITEM":
                condition["monstro"] = groups_spawn.get(3)
    kits = _ler_kits(tables)
    for table in ("table_text_all_data.rdf", "Table_Skill_Data.rdf", "table_newbie_data.rdf"):
        hashes[table] = digest(tables / table)
    return RoteiroTutorial(groups, hashes, warnings, triggers, kits)


def _condicao_confirmada(tutorial: dict, condition: dict) -> bool:
    pending = tutorial.get("condicoes_pendentes")
    if not isinstance(pending, list):
        return False
    return any(
        isinstance(p, dict) and str(p.get("tipo", "")).removeprefix("ETL_CONDITION_TYPE_") == condition["tipo"]
        and numero(p.get("valor"), 0) == condition["valor"]
        for p in pending
    )


def _chega_ao_fim(passos: dict, origem: int) -> bool:
    fronteira, vistos = [origem], set()
    while fronteira:
        cid = fronteira.pop()
        if cid in vistos or cid not in passos:
            continue
        vistos.add(cid)
        passo = passos[cid]
        if passo.get("entregue") is True:
            return True
        if "proximo" in passo:
            fronteira.append(passo["proximo"])
        fronteira.extend(opcao["next_container_id"] for opcao in passo.get("opcoes", []))
    return False


def _dialogo_tutorial(roteiro: RoteiroTutorial, condition: dict, dialogo: dict, base: dict) -> dict:
    quest_id = condition["valor"]
    kind = dialogo.get("kind")
    if not kind:
        return dict(base, acao={"tipo": "npc", "table_id": condition["npc_id"], "local": condition.get("local")})
    epoch = numero(dialogo.get("epoch"))
    if epoch is None or epoch <= 0:
        return dict(base, motivo="Falta identificar a página atual do diálogo.")
    if kind == "multi":
        ofertas = [o for o in dialogo.get("options", []) if o.get("id") == quest_id and o.get("enabled") is True]
        if len(ofertas) == 1 and (index := numero(ofertas[0].get("index"))) is not None:
            return dict(base, acao={"tipo": "dialog_choose", "epoch": epoch, "index": index, "quest_id": quest_id})
    if dialogo.get("quest_id") != quest_id:
        return dict(base, motivo="O diálogo aberto pertence a outra etapa.")
    passos = roteiro.gatilhos.get(quest_id, {}).get("passos", {})
    cid = numero(dialogo.get("container_id"))
    passo = passos.get(cid, {})
    if kind == "narration" and passo.get("tipo") == "CDboTSContNarration" and dialogo.get("can_confirm") is True:
        if _chega_ao_fim(passos, passo.get("proximo")):
            return dict(base, acao={"tipo": "narration_next", "epoch": epoch, "quest_id": quest_id,
                                    "container_id": cid, "next_container_id": passo["proximo"]})
    if kind == "narration_choice" and passo.get("tipo") == "CDboTSContUsrSel":
        options = {o["index"]: o for o in dialogo.get("options", [])
                   if isinstance(o.get("index"), int) and o.get("enabled") is True}
        for opcao in passo["opcoes"]:
            seen = options.get(opcao["index"], {})
            matches = [seen[key] == opcao[key] for key in ("next_container_id", "text_id")
                       if seen.get(key) is not None and opcao.get(key) is not None]
            if matches and all(matches):
                if _chega_ao_fim(passos, opcao["next_container_id"]):
                    return dict(base, acao={"tipo": "narration_choose", "epoch": epoch, "quest_id": quest_id,
                                            "container_id": cid, **opcao})
    return dict(base, motivo="A página atual precisa de uma opção válida e observada.")


def _kit_atual(roteiro: RoteiroTutorial, estado: dict) -> dict:
    personagem = estado.get("character") or {}
    race, job = numero(personagem.get("race_id")), numero(personagem.get("class_id"))
    return roteiro.kits.get((race, job), {})


def _drop_do_treino(estado: dict, tutorial: dict) -> dict | None:
    drop = tutorial.get("item_de_treino")
    if not isinstance(drop, dict):
        return None
    handle = numero(drop.get("id"))
    if handle is None or not 0 < handle < 4294967295:
        return None
    if any(key in drop and drop[key] != estado.get(key) for key in ("session", "world_id")):
        return None
    if "grupo_tl" in drop and drop["grupo_tl"] != tutorial.get("grupo_tl"):
        return None
    return next((e for e in estado.get("entities") or [] if isinstance(e, dict)
                 and e.get("id") == handle and e.get("kind") == "drop"
                 and not e.get("dead") and ("table_id" not in drop or e.get("table_id") == drop["table_id"])), None)


def planejar_tutorial(roteiro: RoteiroTutorial, estado: dict) -> dict:
    tutorial = estado.get("tutorial") or {}
    dialogo = estado.get("dialog") or {}
    if not tutorial.get("ativo", tutorial.get("active", False)):
        world = numero(estado.get("world_table_id", estado.get("world_id")))
        area = numero(estado.get("map_id"))
        confirmed = tutorial.get("concluido") is True and world == 1 and area is not None and area % 100000000 == WATER_STORAGE
        return {
            "estado": "concluido" if confirmed else "inativo",
            "motivo": "Saída normal do tutorial confirmada." if confirmed else "O cliente não está no tutorial DBO.",
            "acao": None,
        }
    if tutorial.get("ro") is True or tutorial.get("script_id") == 900100:
        return {"estado": "inativo", "motivo": "Este é o fluxo próprio do personagem Ragnarok.", "acao": None}
    if tutorial.get("script_id") != TUTORIAL_SCRIPT:
        return {"estado": "pendente", "motivo": "Falta confirmar o script 100 do tutorial DBO.", "acao": None}
    template = numero(estado.get("world_table_id"))
    if template is not None and template != TUTORIAL_WORLD_TEMPLATE:
        return {"estado": "pendente", "motivo": "O roteiro não corresponde ao mundo de tutorial observado.", "acao": None}
    index = numero(tutorial.get("grupo_tl"), -1)
    if not 0 <= index < len(roteiro.grupos):
        return {"estado": "pendente", "motivo": "O cliente ainda não informou o grupo atual do tutorial.", "acao": None}
    group = roteiro.grupos[index]
    base = {"grupo_tl": index, "total_grupos": len(roteiro.grupos), "acao": None, "estado": "em_andamento",
            "motivo": "Aguardando a evolução normal do roteiro."}
    for condition in group["condicoes"]:
        if not _condicao_confirmada(tutorial, condition):
            continue
        base["motivo"] = condition["nome"]
        opcode = condition["acao"]
        if "npc_id" in condition:
            return _dialogo_tutorial(roteiro, condition, dialogo, base)
        if opcode is None:
            return base
        if opcode == "move" and not tutorial.get("movement_allowed", False):
            return dict(base, motivo="O tutorial ainda restringe o movimento.")
        if opcode == "attack" and not tutorial.get("basic_attack_allowed", False):
            return dict(base, motivo="O tutorial ainda restringe o ataque normal.")
        if opcode == "tutorial_selecionar_monstro" and not tutorial.get("targeting_allowed", False):
            return dict(base, motivo="O tutorial ainda restringe a seleção de alvos.")
        if opcode == "loot":
            if drop := _drop_do_treino(estado, tutorial):
                return dict(base, acao={"tipo": "loot", "id": drop["id"], "local": {
                    axis: drop[axis] for axis in ("x", "y", "z") if axis in drop
                }})
            mob = condition.get("monstro")
            entities = estado.get("entities") or []
            if mob and tutorial.get("basic_attack_allowed") is True and any(
                isinstance(e, dict) and e.get("table_id") == mob["table_id"]
                and e.get("kind") in {"monster", "mob"} and e.get("dead") is False
                for e in entities
            ):
                return dict(base, motivo="Derrotar o monstro do treino de coleta.",
                            acao={"tipo": "attack", "table_id": mob["table_id"], "local": mob})
            return dict(base, motivo="Aguardando o alvo do treino ou o item confirmado no chão.")
        if opcode in {"tutorial_equipar_scouter", "tutorial_desequipar_scouter"}:
            if not (scouter := _kit_atual(roteiro, estado).get("scouter")):
                return dict(base, motivo="O Scouter inicial do personagem ainda não foi confirmado.")
            return dict(base, acao={"tipo": opcode, "table_id": scouter})
        if opcode == "tutorial_registrar_atalho":
            options = _kit_atual(roteiro, estado).get("habilidades", [])
            learned = tutorial.get("habilidades_aprendidas")
            if not isinstance(learned, (list, tuple, set)):
                learned = ()
            skill = next((p for p in options if p["id"] in learned), None)
            if not skill:
                return dict(base, motivo="Aguardando a habilidade inicial de ataque na lista do personagem.")
            return dict(base, acao={"tipo": opcode, "table_id": skill["id"], "slot": 1})
        if opcode in {"attack", "tutorial_selecionar_monstro", "tutorial_usar_atalho"}:
            mob = condition.get("monstro")
            if not mob:
                return dict(base, estado="pendente", motivo="O alvo do treinamento está sem grupo confirmado.")
            action = {"tipo": opcode, "table_id": mob["table_id"], "local": mob}
            if opcode == "tutorial_usar_atalho":
                allowed = {p["id"] for p in _kit_atual(roteiro, estado).get("habilidades", [])}
                skill = numero(tutorial.get("atalho_1"))
                if skill not in allowed or tutorial.get("skill_attack_allowed") is not True:
                    return dict(base, motivo="Aguardando o primeiro atalho de ataque e a permissão para usá-lo.")
                action.update(skill_id=skill, slot=1)
            return dict(base, acao=action)
        return dict(base, acao={"tipo": opcode, **condition.get("destino", {})})
    if group["condicoes"] and "condicoes_pendentes" not in tutorial:
        return dict(base, estado="pendente", motivo="Falta observar as condições pendentes do grupo atual.")
    return base
