"""Decisões em cima de observações normalizadas do cliente de testes.

Não executa tecla, evento ou transação. O integrador valida precondições
novamente no momento da execução e confirma o resultado pelo cliente.
"""

from math import isfinite


# eITEM_RANK, NtlItem.h. O valor 0 é ITEM_RANK_NOTHING.
QUALIDADES = {1: "Normal", 2: "Superior", 3: "Excellent", 4: "Rare", 5: "Legendary"}

# ePC_CLASS, NtlCharacter.h, e regras Dbo_CheckClass de NtlItem.cpp.
_CLASSE_BASE = (0, 1, 2, 3, 4, 5, 6, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6)
_MASCARA_HUMANA = sum(1 << classe for classe in (0, 1, 2, 7, 8, 9, 10, 11, 12))

FILTROS = {
    "todos": "Todos os equipamentos",
    "minha_classe": "Equipamentos compatíveis com minha classe",
    "qualidades": "Só as qualidades selecionadas, de qualquer classe",
    "minha_classe_mais_qualidades": "Minha classe em qualquer qualidade e outras nas qualidades selecionadas",
}


def _decisao(acao, motivo, *, confirmar=False, **argumentos):
    return {
        "acao": acao,
        "motivo": motivo,
        "argumentos": argumentos,
        "requer_confirmacao": confirmar,
    }


def _inteiro(valor, padrao=None):
    return valor if type(valor) is int and valor >= 0 else padrao


def _num(valor, padrao=None):
    if type(valor) in (int, float) and isfinite(valor) and valor >= 0:
        return valor
    return padrao


def previa_filtro(config):
    filtro = config.get("filtro", "qualidades")
    descricao = FILTROS.get(filtro, "Filtro inválido")
    if filtro in ("qualidades", "minha_classe_mais_qualidades"):
        ranks = [QUALIDADES[rank] for rank in QUALIDADES if rank in config.get("qualidades", ())]
        descricao += " (" + (", ".join(ranks) if ranks else "nenhuma qualidade marcada") + ")"
    descricao += ". Zeni " + ("ativado" if config.get("zeni") is True else "desativado")
    descricao += ". Itens incertos " + (
        "podem ir para identificação" if config.get("identificar_incerto") is True else "ficam no chão"
    )
    return descricao + "."


def _compatibilidade(item, personagem):
    # O adapter pode fornecer a decisão do caminho nativo, inclusive as regras RO.
    valor = item.get("compativel_classe")
    if type(valor) is bool:
        return valor
    if item.get("universal_classe") is True:
        return True
    classes = item.get("classes_permitidas")
    classe_id = _inteiro(personagem.get("classe_id"))
    if type(classes) is list and classe_id is not None:
        return classe_id in classes
    mascara = _inteiro(item.get("mascara_classe_dbo"))
    if mascara is not None and item.get("dominio") == "dbo":
        perfil = personagem.get("perfil")
        if perfil == "ragnarok":
            # Limitado à relação de classe/raça de RoHumanEquipment.h.
            raca = _inteiro(item.get("raca_especial"))
            if raca is not None:
                return raca in (0, 255) and bool(mascara & _MASCARA_HUMANA)
        if perfil == "dbo" and classe_id is not None and classe_id < len(_CLASSE_BASE):
            return mascara == 127 or bool(mascara & ((1 << classe_id) | (1 << _CLASSE_BASE[classe_id])))
    return None


def classificar_saque(item, personagem, config, *, modo="farm_equipamentos", itens_missao=()):
    """Retorna recolher, identificar ou ignorar, independente da venda."""
    if item.get("tipo") == "zeni":
        return (
            ("recolher", "Zeni ativado.")
            if config.get("zeni") is True else ("ignorar", "A coleta de Zeni está desativada.")
        )

    item_id = _inteiro(item.get("id_item"))
    if modo == "missoes" and item_id is not None and item_id in itens_missao:
        return "recolher", "Item necessário para o objetivo atual."
    if modo == "farm_zeni":
        if item_id is not None and item_id in config.get("coletar_ids", ()):
            return "recolher", "Item selecionado para o farm de Zeni."
        return "ignorar", "Item fora da lista de coleta do farm de Zeni."
    if item.get("tipo") == "equipamento":
        filtro = config.get("filtro", "qualidades")
        qualidade = _inteiro(item.get("qualidade"))
        qualidade_aceita = qualidade in QUALIDADES and qualidade in config.get("qualidades", ())
        compativel = _compatibilidade(item, personagem)
        if filtro == "todos":
            return "recolher", "A política aceita todos os equipamentos."
        if filtro in ("qualidades", "minha_classe_mais_qualidades") and qualidade_aceita:
            return "recolher", f"Qualidade {QUALIDADES[qualidade]} aceita."
        if filtro in ("minha_classe", "minha_classe_mais_qualidades") and compativel is True:
            nivel_minimo = _inteiro(item.get("nivel_minimo"))
            nivel = _inteiro(personagem.get("nivel"))
            if nivel is not None and nivel_minimo is not None and nivel < nivel_minimo:
                return "recolher", f"Classe aceita. Poderá equipar a partir do nível {nivel_minimo}."
            return "recolher", "Compatível com a classe atual."
        classe_incerta = filtro in ("minha_classe", "minha_classe_mais_qualidades") and compativel is None
        qualidade_incerta = filtro in ("qualidades", "minha_classe_mais_qualidades") and qualidade not in QUALIDADES
        if (
            (classe_incerta or qualidade_incerta)
            and item.get("identificado") is not True
            and config.get("identificar_incerto") is True
        ):
            return "identificar", "A classificação depende de identificação autorizada."
        return "ignorar", "O equipamento não satisfaz o filtro confirmado."

    if item.get("tipo") is None and item.get("identificado") is False and config.get("identificar_incerto") is True:
        return "identificar", "Tipo ainda oculto e coleta para identificação autorizada."
    return "ignorar", "A política atual não seleciona esse tipo de item."


def decidir_saque(snapshot, config):
    if snapshot.get("saque") is None:
        return None
    personagem = snapshot["personagem"]
    filtros = config.get("saque", {})
    modo = config.get("modo")
    if modo == "farm_zeni":
        filtros = {**filtros, "coletar_ids": config.get("comercio", {}).get("vender_ids", ())}
    espaco = (snapshot.get("bolsa") or {}).get("vagas")
    candidatos = []
    for drop in snapshot.get("saque", ()):
        if (
            drop.get("id") is None or drop.get("alcancavel") is not True
            or drop.get("na_area") is not True or drop.get("disponivel") is not True
        ):
            continue
        classe, motivo = classificar_saque(
            drop, personagem, filtros, modo=modo, itens_missao=snapshot.get("itens_missao", ())
        )
        if classe == "ignorar":
            continue
        if (
            drop.get("tipo") != "zeni"
            and _inteiro(espaco, 0) < 1
            and drop.get("comporta_empilhamento") is not True
        ):
            continue
        prioridade = 0 if classe == "recolher" else 1
        candidatos.append((prioridade, _num(drop.get("distancia"), float("inf")), drop, classe, motivo))
    if candidatos:
        _, _, drop, classe, motivo = min(candidatos, key=lambda candidato: candidato[:2])
        return _decisao("recolher", motivo, confirmar=True, drop_id=drop["id"], classificacao=classe)
    return None


def _avaliar_pocao(snapshot, grupo, situacao):
    personagem = snapshot["personagem"]
    atual = _num(personagem.get(grupo))
    maximo = _num(personagem.get(grupo + "_max"))
    rotulo = grupo.upper()
    if atual is None or maximo is None:
        return None, f"Potencial de recuperação de {rotulo} ainda desconhecido."
    if maximo <= atual:
        return None, f"{rotulo} cheio."
    saldo = maximo - atual
    taxa = _num(situacao.get(f"{grupo}_perda_s"))
    recuperacao = _num(situacao.get(f"{grupo}_natural_s"), 0)
    if taxa is None:
        return None, f"Aguardando a taxa de perda de {rotulo}."
    if taxa <= recuperacao:
        return None, f"Preservando a poção de {rotulo} porque a recuperação natural cobre a perda observada."
    perda_liquida = taxa - recuperacao
    ameacas = _inteiro(situacao.get("atacantes"), 0)
    recargas = snapshot.get("recargas_consumiveis")
    escolhas = []
    causas = set()
    for item in snapshot.get("consumiveis", ()):
        if item.get("habilitado") is not True or item.get("recurso") != grupo:
            continue
        if _inteiro(item.get("estoque"), 0) == 0 or item.get("id") is None:
            continue
        recarga = _num(item.get("recarga_restante_ms"))
        if recarga != 0:
            causas.add("recarga")
            continue
        mascara = _inteiro(item.get("grupo_recarga"))
        if mascara is None:
            causas.add("recarga")
            continue
        if mascara:
            # CPlayer::IsItemCooldown compara a máscara a MAKE_BIT_FLAG(i).
            if mascara & (mascara - 1) or mascara > 0x80000000 or recargas is None:
                causas.add("recarga")
                continue
            restante = recargas.get(str(mascara), recargas.get(mascara))
            if _num(restante) != 0:
                causas.add("recarga")
                continue
        cura = _num(item.get("restaura"))
        if not cura or item.get("efeito") != "imediato":
            continue
        tempo_efeito = _num(item.get("ativacao_ms"), 0) / 1000
        proxima_recarga = _num(item.get("recarga_base_ms"))
        if proxima_recarga is None:
            continue
        projetado = atual - perda_liquida * (tempo_efeito + proxima_recarga / 1000)
        critico = ameacas > 0 and projetado < maximo * (0.26 if grupo == "lp" else 0.10)
        if grupo == "lp" and tempo_efeito and atual <= perda_liquida * tempo_efeito:
            continue
        if saldo < cura * (0.45 if critico else 0.82):
            causas.add("aproveitamento")
            continue
        excesso = max(cura - saldo, 0)
        escolhas.append((excesso, -min(cura, saldo), item, critico))
    if escolhas:
        _, _, item, critico = min(escolhas, key=lambda escolha: escolha[:2])
        motivo = (
            f"Usando {rotulo} porque a perda observada ameaça a margem até a próxima recarga."
            if critico else f"Usando {rotulo} para compensar a perda observada e aproveitar a cura."
        )
        return _decisao("usar_pocao", motivo, confirmar=True, item_id=item["id"], recurso=grupo), motivo
    if "aproveitamento" in causas:
        return None, f"Aguardando maior déficit de {rotulo} para aproveitar a restauração."
    if "recarga" in causas:
        return None, f"Aguardando a recarga confirmada da poção de {rotulo}."
    return None, f"Nenhuma poção de {rotulo} com estoque e efeito confirmados para esta situação."


def observacoes_consumiveis(snapshot):
    if not snapshot.get("personagem"):
        return {}
    situacao = snapshot.get("combate") or {}
    return {grupo: _avaliar_pocao(snapshot, grupo, situacao)[1] for grupo in ("lp", "ep")}


def _habilidade_pronta(skill, ep, lp):
    if skill.get("habilitada") is not True or skill.get("id") is None:
        return False
    if _num(skill.get("recarga_restante_ms")) != 0:
        return False
    custo_ep = _num(skill.get("custo_ep"))
    custo_lp = _num(skill.get("custo_lp"), 0)
    return custo_ep is not None and ep >= custo_ep and lp > custo_lp and not skill.get("tentativas_esgotadas")


def _perigo(personagem, situacao):
    if situacao.get("risco_alto") is True:
        return True
    lp = _num(personagem.get("lp"))
    maximo = _num(personagem.get("lp_max"))
    inimigos = _inteiro(situacao.get("atacantes"))
    if lp is None or not maximo or not inimigos:
        return False
    perda = _num(situacao.get("lp_perda_s"))
    natural = _num(situacao.get("lp_natural_s"), 0)
    return (inimigos >= 3 and lp < maximo * 0.4) or (perda is not None and lp <= 3 * (perda - natural))


def decidir_combate(snapshot, config):
    personagem = snapshot.get("personagem") or {}
    situacao = snapshot.get("combate") or {}
    lp = _num(personagem.get("lp"))
    ep = _num(personagem.get("ep"))
    if lp is None or ep is None:
        return _decisao("aguardar_estado", "A leitura de LP e EP ainda não está disponível.")
    if lp == 0:
        return _decisao("pausar", "O personagem está sem LP.")
    if situacao.get("em_acao") is True:
        return _decisao("aguardar", "Aguardando o resultado da ação atual.")
    pocao_lp, _ = _avaliar_pocao(snapshot, "lp", situacao)
    alto_risco = _perigo(personagem, situacao)
    if alto_risco:
        if pocao_lp and situacao.get("pocao_lp_permite_recuar") is True:
            return pocao_lp
        return _decisao("recuar", "O risco observado pede recuperação antes de procurar outro alvo.", confirmar=True)
    if pocao_lp:
        return pocao_lp
    pocao_ep, _ = _avaliar_pocao(snapshot, "ep", situacao)
    if pocao_ep:
        return pocao_ep

    habilidades = snapshot.get("habilidades") or ()
    efeitos = snapshot.get("efeitos")
    if efeitos is not None:
        ativos = {
            efeito["id"] for efeito in efeitos
            if efeito.get("ativo") is True and "id" in efeito
            and (efeito.get("infinito") is True or _num(efeito.get("restante_ms")) != 0)
        }
        for skill in habilidades:
            efeito_id = skill.get("efeito_id")
            if (
                skill.get("papel") == "buff" and efeito_id is not None and efeito_id not in ativos
                and skill.get("alvo") == "si"
                and _habilidade_pronta(skill, ep, lp)
                and (situacao.get("atacantes", 0) == 0 or skill.get("usar_sob_ataque") is True)
            ):
                return _decisao(
                    "usar_habilidade", "Buff ausente e habilidade disponível.", confirmar=True,
                    habilidade_id=skill["id"], efeito_esperado=efeito_id
                )

    alvos = [
        alvo for alvo in snapshot.get("alvos", ())
        if alvo.get("hostil") is True and alvo.get("vivo") is True and alvo.get("alcancavel") is True
        and alvo.get("na_area") is True and alvo.get("id") is not None
    ]
    if not alvos:
        return None
    objetivo = situacao.get("alvo_objetivo_id")
    atual = situacao.get("alvo_atual_id")

    def prioridade(alvo):
        chance = alvo.get("chance_documentada")
        chance_conhecida = _num(chance, 0) if alvo.get("origem_chance") == "tabela_local" else 0
        return (
            alvo["id"] != objetivo,
            alvo["id"] != atual,
            -chance_conhecida if config.get("modo") == "farm_equipamentos" else 0,
            _num(alvo.get("distancia"), float("inf")),
        )

    alvo = min(alvos, key=prioridade)
    distancia = _num(alvo.get("distancia"))
    ofensivas = []
    for skill in habilidades:
        if skill.get("papel") != "dano" or not _habilidade_pronta(skill, ep, lp):
            continue
        alcance = _num(skill.get("alcance"))
        if distancia is None or alcance is None or distancia > alcance:
            continue
        if alvo.get("linha_livre") is not True:
            continue
        numero_alvos = max(1, _inteiro(situacao.get("inimigos_proximos_confirmados"), 1))
        if skill.get("area") is True and (
            numero_alvos < 2 or situacao.get("area_ataque_autorizada") is not True
        ):
            continue
        ofensivas.append(skill)
    if ofensivas:
        skill = max(ofensivas, key=lambda escolha: _num(escolha.get("prioridade_observada"), 0))
        return _decisao(
            "usar_habilidade", "Alvo ao alcance e habilidade disponível com LP e EP suficientes.",
            confirmar=True, habilidade_id=skill["id"], alvo_id=alvo["id"]
        )
    if alvo.get("em_alcance_basico") is True:
        return _decisao("atacar", "Atacando o alvo alcançável selecionado.", confirmar=True, alvo_id=alvo["id"])
    return _decisao("aproximar_alvo", "Aproximando do alvo pela rota permitida.", confirmar=True, alvo_id=alvo["id"])


def _saldo(snapshot):
    return _inteiro((snapshot.get("personagem") or {}).get("zeni"))


def _contar_item(bolsa, id_item):
    return sum(_inteiro(pilha.get("quantidade"), 0) for pilha in bolsa if pilha.get("id_item") == id_item)


def _reconciliar(snapshot):
    comercio = snapshot.get("comercio") or {}
    pendente = comercio.get("pendente")
    if pendente is None:
        return None
    tx_id = pendente.get("id")
    recibo = comercio.get("recibo") or {}
    if tx_id is not None and recibo.get("id") == tx_id and recibo.get("estado") in ("falhou", "recusada"):
        return _decisao("pausar", "O mercador recusou a operação. Conferir o estado antes de outra tentativa.", transacao_id=tx_id)
    bolsa = snapshot.get("bolsa") or {}
    personagem = snapshot.get("personagem") or {}
    if personagem.get("id") is None or personagem.get("id") != pendente.get("personagem_id"):
        return _decisao("pausar", "A operação pendente pertence a outro personagem.", transacao_id=tx_id)
    sincronizado = comercio.get("sincronizado") is True and bolsa.get("completa") is True
    if sincronizado and bolsa.get("itens") is not None:
        saldo = _saldo(snapshot)
        quantidade = _contar_item(bolsa["itens"], pendente.get("id_item"))
        if saldo is not None and saldo == pendente.get("saldo_esperado") and quantidade == pendente.get("quantidade_esperada"):
            recebido = tx_id is not None and recibo.get("id") == tx_id and recibo.get("estado") in ("sucesso", "confirmada")
            origem = "recibo e estado" if recebido else "saldo e pilha reconciliados"
            return _decisao("transacao_confirmada", f"Operação confirmada por {origem}.", transacao_id=tx_id)
    if comercio.get("prazo_pendente_excedido") is True:
        return _decisao("pausar", "A operação ainda diverge do saldo ou da bolsa esperada. Reenvio suspenso.", transacao_id=tx_id)
    return _decisao("aguardar_transacao", "Aguardando saldo e quantidade confirmados.", transacao_id=tx_id)


def _venda_autorizada(item, config, contexto):
    id_item = _inteiro(item.get("id_item"))
    protegidos = contexto.get("itens_missao", ())
    politica = config.get("comercio", {})
    reservas = {p.get("id_item") for p in politica.get("pocoes", {}).values()}
    if config.get("modo") == "farm_equipamentos" and classificar_saque(
        item, contexto["personagem"], config.get("saque", {})
    )[0] in ("recolher", "identificar"):
        return False
    return (
        id_item is not None and id_item in politica.get("vender_ids", ())
        and id_item not in protegidos and id_item not in reservas
        and item.get("protecoes_confirmadas") is True
        and item.get("classificacao_confirmada") is True
        and not any(item.get(flag) for flag in ("equipado", "favorito", "bloqueado", "missao", "selecionado", "reservado"))
        and item.get("vendavel") is True and item.get("id_pilha") is not None
    )


def _transacao(acao, snapshot, item, quantidade, preco, motivo):
    item_id = item["id_item"]
    saldo = _saldo(snapshot)
    sinal = 1 if acao == "comprar" else -1
    inventario = snapshot["bolsa"]["itens"]
    antes = _contar_item(inventario, item_id)
    contexto = {
        "personagem_id": snapshot["personagem"]["id"],
        "sessao": snapshot.get("sessao"),
        "observacao_id": snapshot.get("observacao_id"),
        "mercador_id": snapshot["comercio"]["mercador"]["id"],
        "id_item": item_id,
        "quantidade": quantidade,
        "preco_unit": preco,
        "saldo_antes": saldo,
        "quantidade_antes": antes,
        "saldo_esperado": saldo - sinal * preco * quantidade,
        "quantidade_esperada": antes + sinal * quantidade,
    }
    chave = "id_oferta" if acao == "comprar" else "id_pilha"
    return _decisao(acao, motivo, confirmar=True, **{chave: item[chave]}, transacao=contexto)


def decidir_comercio(snapshot, config):
    reconciliacao = _reconciliar(snapshot)
    if reconciliacao:
        return reconciliacao
    politica = config.get("comercio", {})
    comercio = snapshot.get("comercio") or {}
    bolsa = snapshot.get("bolsa") or {}
    vagas = _inteiro(bolsa.get("vagas"))
    if not bolsa or vagas is None:
        return None
    itens = bolsa.get("itens")
    if bolsa.get("completa") is not True or itens is None:
        return _decisao("pausar", "A bolsa precisa ser relida antes de comprar, vender ou liberar espaço.")
    estoques = []
    for recurso, reposicao in politica.get("pocoes", {}).items():
        id_item = _inteiro(reposicao.get("id_item"))
        minimo = _inteiro(reposicao.get("minimo"))
        alvo = _inteiro(reposicao.get("alvo"))
        if id_item is None or minimo is None or alvo is None or alvo < minimo:
            continue
        quantidade = _contar_item(itens, id_item)
        if quantidade < minimo:
            estoques.append((recurso, id_item, alvo - quantidade))

    limite = _inteiro(politica.get("visitar_com_vagas"), 1)
    precisa_espaco = vagas <= limite
    if not precisa_espaco and not estoques:
        return None
    vendas = [item for item in itens if _venda_autorizada(item, config, snapshot)]
    if precisa_espaco and not vendas and vagas == 0:
        return _decisao("pausar", "A bolsa está cheia e não há venda autorizada.")
    if not vendas and not estoques:
        return None

    mercador = comercio.get("mercador") or {}
    if mercador.get("autorizado") is not True or mercador.get("id") is None:
        return _decisao("pausar", "Nenhum mercador acessível e autorizado foi identificado.")
    if mercador.get("na_area") is not True and politica.get("sair_da_area") is not True:
        return _decisao("pausar", "O mercador identificado está fora da área permitida.")
    if mercador.get("aberto") is not True:
        motivo = f"Indo ao mercador porque restam {vagas} vagas na bolsa." if precisa_espaco else "Indo repor poções abaixo do mínimo."
        return _decisao("buscar_mercador", motivo, confirmar=True, mercador_id=mercador["id"])
    if (
        comercio.get("sincronizado") is not True or _saldo(snapshot) is None
        or not (snapshot.get("personagem") or {}).get("id") or not snapshot.get("sessao")
        or snapshot.get("observacao_id") is None
    ):
        return _decisao("aguardar_estado", "Aguardando confirmação de mercador, saldo e bolsa.")

    if precisa_espaco:
        for item in vendas:
            preco = _inteiro(item.get("preco_venda_unit"))
            quantidade = _inteiro(item.get("quantidade"), 0)
            if preco and quantidade:
                return _transacao("vender", snapshot, item, quantidade, preco, "Vendendo exclusivamente a pilha autorizada para liberar espaço.")
        if vagas == 0:
            return _decisao("pausar", "A bolsa está cheia e falta confirmar o valor das vendas autorizadas.")
    reserva = _inteiro(politica.get("reserva_zeni"), 0)
    for recurso, id_item, precisa in estoques:
        for oferta in mercador.get("ofertas", ()):
            if oferta.get("id_item") != id_item or oferta.get("id_oferta") is None:
                continue
            preco = _inteiro(oferta.get("preco_unit"))
            capacidade = _inteiro(oferta.get("cabe_quantidade"), 0)
            if not preco or capacidade == 0 or oferta.get("disponivel") is not True:
                continue
            quantidade = min(precisa, capacidade, max((_saldo(snapshot) - reserva) // preco, 0))
            if quantidade > 0:
                return _transacao(
                    "comprar", snapshot, oferta, quantidade, preco,
                    f"Repondo poções de {recurso.upper()} dentro da reserva de Zeni e do espaço disponível."
                )
    if estoques:
        return _decisao("pausar", "Falta oferta, espaço ou saldo acima da reserva para repor as poções.")
    return None


def decidir(snapshot, config):
    """Prioriza segurança, verificação de transação e ações observáveis."""
    if snapshot.get("em_foco") is not True:
        return _decisao("pausar", "A janela do personagem não está em foco. Os controles devem ser soltos.")
    if not (snapshot.get("personagem") or {}).get("id"):
        return _decisao("aguardar_estado", "Aguardando a identificação do personagem no mapa.")
    if snapshot.get("pausado") is True:
        return _decisao("pausar", "Sessão pausada pelo jogador. A operação em andamento será relida ao retomar.")
    reconciliacao = _reconciliar(snapshot)
    if reconciliacao:
        return reconciliacao
    if snapshot.get("acao_pendente") is True:
        return _decisao("aguardar", "Aguardando a confirmação da ação anterior.")
    if _perigo(snapshot["personagem"], snapshot.get("combate") or {}):
        return decidir_combate(snapshot, config)
    if _inteiro((snapshot.get("combate") or {}).get("atacantes"), 0) == 0:
        comercio = decidir_comercio(snapshot, config)
        if comercio:
            return comercio
        saque = decidir_saque(snapshot, config)
        if saque:
            return saque
    combate = decidir_combate(snapshot, config)
    if combate:
        return combate
    if config.get("modo") in ("farm_zeni", "farm_equipamentos"):
        return _decisao("explorar", "Nenhum alvo alcançável observado. Procurando dentro da área permitida.")
    return _decisao("aguardar_estado", "Aguardando o objetivo observado da missão.")
