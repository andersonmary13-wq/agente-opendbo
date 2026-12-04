"""Treino autorizado de EXP, com alvos do mundo e ganhos confirmados pelo servidor."""

from dataclasses import dataclass
from hashlib import sha256
from math import ceil, dist, floor, isfinite
from pathlib import Path
from struct import unpack_from
from time import monotonic

from acoes_dbo import (AcaoSemConfirmacao, AlvoForaDoAlcance, DeslocamentoInterrompido, ErroAcao, FAINTING,
                       GU_ATTACK, GU_EXP, GU_SKILL_ACTION, STANDING, distancia_horizontal)
from consumiveis_dbo import ErroConsumivel
from Missoes.dados import registros
from rotas_nativas import ErroRota


REGIAO_METROS = 55
MAXIMO_DERROTAS_SEM_EXP = 2
PAUSA_DO_SETOR = 45
PAUSA_DA_ESPECIE = 60
TEMPO_PARA_APARECER = 2.5
HABILIDADES_DIRETAS = {10311, 110111}


@dataclass(frozen=True)
class MonstroDeTreino:
    id: int
    grupo: int
    nivel: int
    lp: int
    exp_base: int


@dataclass(frozen=True)
class LocalDeTreino:
    monstro: MonstroDeTreino
    mundo: int
    area: int
    posicao: tuple[float, float, float]


@dataclass(frozen=True)
class HabilidadeDeTreino:
    id: int
    tipo: int
    dano_fixo: float
    adicional_percentual: float
    ep: int
    recarga_ms: int
    alcance: float
    segundos: float


class HabilidadeSemConfirmacao(ErroAcao):
    """O estado da luta precisa ser relido antes de repetir uma ação de habilidade."""


def _regiao(area, ponto):
    return area, floor(ponto[0] / REGIAO_METROS), floor(ponto[2] / REGIAO_METROS)


def _decodificar_exp(corpo, handle):
    if len(corpo) != 20:
        return None
    origem, atual, ganho, base, bonus = unpack_from("<5I", corpo)
    if origem != handle or ganho != base + bonus:
        return None
    return atual, ganho


def _dano_de_habilidade(quadro, origem, alvo, habilidade):
    corpo = quadro.corpo
    if quadro.opcode != GU_SKILL_ACTION or len(corpo) < 123:
        return None
    handle, codigo, _, id_hab, _, alvo_acao = unpack_from("<IHIIBI", corpo)
    if (handle, codigo, id_hab, alvo_acao, corpo[32], unpack_from("<I", corpo, 33)[0]) != (
            origem, 500, habilidade, alvo, 1, alvo):
        return None
    resultados = [unpack_from("<If", corpo, offset) for offset in (38, 66)]
    danos = [dano for tipo, dano in resultados if tipo == 2]
    if any(not isfinite(dano) or dano < 0 for dano in danos):
        return None
    return sum(danos)


class TreinoDBO:
    def __init__(self, tabelas, spawns_mob):
        tabelas = Path(tabelas)
        exp = (tabelas / "table_exp_data.rdf").read_bytes()
        mobs = (tabelas / "Table_MOB_Data.rdf").read_bytes()
        classes = (tabelas / "Table_PC_Data.rdf").read_bytes()
        habilidades = (tabelas / "Table_Skill_Data.rdf").read_bytes()
        efeitos = (tabelas / "Table_System_Effect_Data.rdf").read_bytes()
        self.fontes = {"table_exp_data.rdf": sha256(exp).hexdigest(),
                       "Table_MOB_Data.rdf": sha256(mobs).hexdigest(),
                       "Table_PC_Data.rdf": sha256(classes).hexdigest(),
                       "Table_Skill_Data.rdf": sha256(habilidades).hexdigest(),
                       "Table_System_Effect_Data.rdf": sha256(efeitos).hexdigest()}
        self.faixas = {}
        for linha in registros(exp, 52):
            nivel, acumulada, limite = unpack_from("<III", linha)
            self.faixas[nivel] = acumulada, limite

        self.ataques_de_classe = {}
        for linha in registros(classes, 248):
            self.ataques_de_classe.setdefault((linha[60], linha[62]), set()).add(linha[34])

        self.habilidades = {}
        efeito_direto = {unpack_from("<I", linha)[0] for linha in registros(efeitos, 172)
                         if linha[4:86].decode("utf-16-le", errors="replace").split("\0", 1)[0] == "ACTIVE_DIRECT_DAMAGE"
                         and unpack_from("<I", linha, 168)[0] == 42}
        for linha in registros(habilidades, 348):
            idx, = unpack_from("<I", linha)
            if (idx not in HABILIDADES_DIRETAS or linha[90] != 1 or linha[98] not in (1, 2) or linha[99] != 0
                    or linha[108:112] != bytes((1, 1, 1, 0)) or linha[216:218] != b"\xff\xff"
                    or unpack_from("<I", linha, 252)[0] != 0 or unpack_from("<I", linha, 264)[0] != 0
                    or linha[284] != 0):
                continue
            primeiro, segundo, tipo1, tipo2, valor, percentual = unpack_from("<II2B2x2d", linha, 116)
            ep, = unpack_from("<H", linha, 256)
            recarga, = unpack_from("<I", linha, 272)
            alcance, = unpack_from("<f", linha, 296)
            animacao, = unpack_from("<I", linha, 312)
            if (primeiro in efeito_direto and segundo in efeito_direto and (tipo1, tipo2) == (0, 1)
                    and all(isfinite(n) and n > 0 for n in (valor, percentual, alcance)) and ep and recarga and animacao):
                self.habilidades[idx] = HabilidadeDeTreino(idx, linha[98] - 1, valor, percentual, ep, recarga,
                                                           min(3.0, alcance), animacao / 1000)

        self.monstros = {}
        for linha in registros(mobs, 584):
            idx, lp = unpack_from("<Ii", linha)
            nivel, grau = linha[183:185]
            comportamento, = unpack_from("<I", linha, 188)
            grupo, = unpack_from("<I", linha, 444)
            premio, = unpack_from("<I", linha, 460)
            # O tipo de ataque (quatro bits baixos) precisa ser defensivo ou tímido.
            if linha[60] == 1 and grau == 0 and (comportamento & 0xF) in (1, 2) and lp > 0 and premio:
                self.monstros[idx] = MonstroDeTreino(idx, grupo, nivel, lp, premio)

        self.locais = []
        for idx, monstro in self.monstros.items():
            for spawn in spawns_mob.get(idx, ()):
                ponto = spawn["x"], spawn["y"], spawn["z"]
                if spawn["map_id"] is not None and all(map(isfinite, ponto)):
                    self.locais.append(LocalDeTreino(monstro, spawn["world_id"], spawn["map_id"], ponto))

        self._avatar_recargas = None
        self._recargas = {}
        self._recusadas = set()

    def _faltam(self, nivel, exp, nivel_alvo):
        if nivel >= nivel_alvo:
            return 0
        if exp is None or nivel not in self.faixas or nivel_alvo not in self.faixas:
            return None
        # CPlayer::UpdateExp sobe com `>` e conserva o excedente na faixa seguinte.
        return max(1, self.faixas[nivel_alvo][0] - self.faixas[nivel][0] - exp + 1)

    def _exp_coerente(self, nivel_anterior, exp_anterior, nivel, exp_atual, ganho):
        if nivel not in self.faixas or not nivel_anterior <= nivel <= nivel_anterior + 1:
            return False
        if exp_anterior is None:
            return exp_atual <= self.faixas[nivel][1] + ganho
        antes = self.faixas[nivel_anterior][0] + exp_anterior
        agora = self.faixas[nivel][0] + exp_atual
        return agora == antes + ganho

    def _opcoes_habilidade(self, acoes):
        modificador_ep = getattr(acoes, "modificacao_ep", None)
        modificador_recarga = getattr(acoes, "modificacao_recarga", None)
        if (acoes.ep is None or modificador_ep is None or modificador_recarga is None or
                not isfinite(modificador_ep) or not isfinite(modificador_recarga) or acoes.ataque is None):
            return []
        opcoes = []
        agora = monotonic()
        for id_hab, habilidade in self.habilidades.items():
            if (id_hab not in acoes.habilidades or id_hab not in acoes.recarga_ate or id_hab in self._recusadas or
                    agora < max(acoes.recarga_ate[id_hab], self._recargas.get(id_hab, 0))):
                continue
            ep = max(0, int(habilidade.ep * (1 + modificador_ep / 100)))
            recarga = max(0, habilidade.recarga_ms * (1 + modificador_recarga / 100)) / 1000
            potencia = acoes.ataque[habilidade.tipo]
            if acoes.ep >= ep and potencia > 0:
                dano_nominal = habilidade.dano_fixo + potencia * (1 + habilidade.adicional_percentual / 100)
                opcoes.append((habilidade, dano_nominal, ep, recarga))
        return opcoes

    def _plano_de_combate(self, monstro, acoes, tipo_ataque, *, alvo=None):
        lp = alvo.lp if alvo is not None and alvo.lp is not None and alvo.lp > 0 else monstro.lp
        potencia = acoes.ataque[tipo_ataque] if acoes.ataque and tipo_ataque in (0, 1) else 0
        por_golpe = max(20, potencia)
        melhor_tempo = max(1, ceil(lp / por_golpe)) * 2.0
        plano = None
        for habilidade, dano, ep, recarga in self._opcoes_habilidade(acoes):
            if alvo is not None and dist(acoes.posicao, alvo.posicao) > habilidade.alcance:
                continue
            tempo = habilidade.segundos + max(0, ceil((lp - dano) / por_golpe)) * 2.0
            if tempo < melhor_tempo:
                melhor_tempo, plano = tempo, (habilidade, dano, ep, recarga)
        return melhor_tempo, plano

    def _usar_no_alvo(self, acoes, alvo, habilidade, ep, recarga, consumiveis, registrar):
        consumiveis.verificar_risco()
        desde = acoes.sequencia
        try:
            quadro = acoes.usar_habilidade(habilidade.id, alvo.handle, timeout=4,
                                           verificar_risco=consumiveis.verificar_risco)
        except AlvoForaDoAlcance:
            raise
        except AcaoSemConfirmacao as erro:
            raise HabilidadeSemConfirmacao(str(erro)) from erro
        except ErroAcao as erro:
            self._recusadas.add(habilidade.id)
            if acoes.estado != STANDING:
                raise HabilidadeSemConfirmacao(str(erro)) from erro
            registrar("habilidade recusada, retomando ataque normal", alvo=alvo.tblidx,
                       habilidade=habilidade.id, motivo=str(erro))
            return None
        self._recargas[habilidade.id] = monotonic() + recarga
        dano = _dano_de_habilidade(quadro, acoes.handle, alvo.handle, habilidade.id)
        sequencia = next((seq for seq, q in acoes.eventos if seq > desde and q is quadro), None)
        if dano is None or sequencia is None:
            raise HabilidadeSemConfirmacao("O servidor não confirmou o resultado da habilidade para este alvo.")
        registrar("habilidade confirmada pelo servidor", alvo=alvo.tblidx, habilidade=habilidade.id,
                   dano_informado=round(dano, 2), custo_ep_estimado=ep,
                   ep_atual=acoes.ep, recarga_estimada_ms=round(recarga * 1000))
        return sequencia if dano > 0 else None

    @staticmethod
    def _avaliar(monstro, posicao, quantidade, acoes, observacoes, tipo_ataque, taxa_exp, tempo_planejado=None):
        """Ordena alvos. O custo inicial é estimado e se adapta aos abates observados."""
        nivel = acoes.nivel
        medicao = observacoes.get((monstro.id, nivel))
        velocidade = acoes.velocidade_corrida if acoes.velocidade_corrida and acoes.velocidade_corrida > 0 else 4.0
        deslocamento = distancia_horizontal(acoes.posicao, posicao) / velocidade / quantidade
        if medicao:
            quantidade_medida, ganho, combate = medicao
            segundos = combate / quantidade_medida + deslocamento
            exp = ganho / quantidade_medida
        else:
            potencia = acoes.ataque[tipo_ataque] if acoes.ataque and tipo_ataque in (0, 1) else 0
            # A luta reaproveitada é ataque normal. Defesa e crítico são descobertos na medição.
            golpes = ceil(monstro.lp / max(20, potencia))
            segundos = (tempo_planejado if tempo_planejado is not None else max(1, golpes) * 2.0) + deslocamento
            # A faixa escolhida tem diferença de nível abaixo do corte de CalcExp.
            exp = monstro.exp_base * taxa_exp
        return exp * 60 / max(1, segundos)

    def executar(self, motor, nivel_alvo, *, consumiveis, limite_abates=None) -> bool:
        """Volta ao chamador ao alcançar o nível ou quando a sessão ficar sem ação segura."""
        if (type(nivel_alvo) is not int or nivel_alvo not in self.faixas or
                (limite_abates is not None and (type(limite_abates) is not int or limite_abates < 0))):
            raise ValueError("Nível de treino ou limite de abates inválido.")
        acoes = motor.acoes
        registrar = motor.registrar

        def pendente(motivo, **dados):
            registrar("treino de EXP pendente", motivo=motivo, nivel=acoes.nivel, nivel_alvo=nivel_alvo, **dados)
            return False

        if acoes.nivel is None or acoes.nivel not in self.faixas:
            return pendente("O servidor ainda não informou o nível da ficha.")
        if acoes.nivel >= nivel_alvo:
            return True
        if consumiveis is None:
            return pendente("Ainda falta a política de sobrevivência e consumíveis.")

        mundo, instancia = acoes.mundo_tabela, acoes.mundo_id
        area_inicio = motor.rota.localizar(mundo, acoes.posicao)[0]
        area_origem = motor.mapa if motor.mapa is not None else area_inicio
        if area_origem is None:
            return pendente("A área da posição inicial ainda não foi identificada.")
        exp = getattr(acoes, "exp_atual", None)
        if exp is None:
            exp = motor.sessao.exp_inicial
            for _, quadro in reversed(acoes.eventos):
                if quadro.opcode == GU_EXP and (leitura := _decodificar_exp(quadro.corpo, acoes.handle)) is not None:
                    exp = leitura[0]
                    break
        ficha = motor.sessao.personagem
        tipos = self.ataques_de_classe.get((ficha.raca, ficha.classe), set())
        tipo_ataque = next(iter(tipos)) if len(tipos) == 1 else None
        if self._avatar_recargas is not acoes:
            self._avatar_recargas = acoes
            self._recargas.clear()
            self._recusadas.clear()
        prontas = [opcao[0].id for opcao in self._opcoes_habilidade(acoes)]
        registrar("treino de EXP iniciado", nivel=acoes.nivel, nivel_alvo=nivel_alvo,
                 area=area_origem, exp_atual=exp, exp_faltante=self._faltam(acoes.nivel, exp, nivel_alvo),
                 classe=ficha.classe, ataque_observado=acoes.ataque,
                 tipo_ataque_normal={0: "físico", 1: "energético"}.get(tipo_ataque),
                 arma=acoes.itens.get((6, 0)), habilidades_aprendidas=sorted(acoes.habilidades),
                 habilidades_na_estimativa=prontas,
                 combate="ataque normal e habilidade direta quando pronta", origem_catalogo=self.fontes)

        def pode_ir(area, ponto):
            return (area is not None and (motor.permitir_viagem or area == area_origem)
                    and motor.rota.permite_posicao(ponto))

        def elegivel(monstro):
            return acoes.nivel - 4 <= monstro.nivel <= acoes.nivel + 1

        rejeitados = {}
        setores_visitados = set()
        setores_sem_exp = set()
        pausas_de_setor = {}
        pausas_de_especie = {}
        falhas_de_setor = {}
        falhas_de_especie = {}
        observacoes = {}
        abates = sem_exp = exp_somada = exp_base_somada = 0
        inicio_treino = monotonic()

        def avaliar(monstro, ponto, quantidade):
            taxa = exp_somada / exp_base_somada if exp_base_somada else 1.0
            tempo, _ = self._plano_de_combate(monstro, acoes, tipo_ataque)
            return self._avaliar(monstro, ponto, quantidade, acoes, observacoes, tipo_ataque, taxa, tempo)

        def em_pausa(monstro, setor, agora):
            return agora < pausas_de_setor.get(setor, 0) or agora < pausas_de_especie.get(monstro.id, 0)

        def alvos_visiveis():
            resultado = []
            agora = monotonic()
            for objeto in acoes.objetos.values():
                monstro = self.monstros.get(objeto.tblidx)
                if (monstro is None or objeto.tipo != "mob" or not objeto.vivo or objeto.estado in (0, 1)
                        or rejeitados.get(objeto.handle) is objeto or not elegivel(monstro)):
                    continue
                area = motor.rota.localizar(mundo, objeto.posicao)[0]
                setor = _regiao(area, objeto.posicao)
                if pode_ir(area, objeto.posicao) and setor not in setores_sem_exp and not em_pausa(monstro, setor, agora):
                    resultado.append((objeto, monstro, area))
            return resultado

        while acoes.nivel < nivel_alvo:
            if (acoes.mundo_tabela, acoes.mundo_id) != (mundo, instancia):
                return pendente("A instância mudou durante o treino.")
            if limite_abates is not None and abates >= limite_abates:
                return pendente("A sessão atingiu o limite de abates configurado.", abates=abates)
            if acoes.estado == FAINTING or not consumiveis.preparar():
                return pendente("A política de sobrevivência interrompeu o treino.")
            if acoes.nivel >= nivel_alvo:
                break

            alvos = alvos_visiveis()
            if not alvos:
                setores = {}
                agora = monotonic()
                for local in self.locais:
                    if local.mundo != mundo or not elegivel(local.monstro) or not pode_ir(local.area, local.posicao):
                        continue
                    chave = _regiao(local.area, local.posicao)
                    if chave not in setores_visitados and chave not in setores_sem_exp and not em_pausa(local.monstro, chave, agora):
                        setores.setdefault(chave, []).append(local)
                if not setores:
                    return pendente("Não há outro setor elegível dentro da área permitida nesta tentativa.",
                                    setores_visitados=len(setores_visitados),
                                    setores_em_pausa=sum(prazo > agora for prazo in pausas_de_setor.values()))

                candidatas = []
                for chave, locais in setores.items():
                    proximos = min(4, len(locais))
                    avaliacao = lambda loc: avaliar(loc.monstro, loc.posicao, proximos)
                    local = max(locais, key=avaliacao)
                    candidatas.append((avaliacao(local), chave, local))
                estimativa, chave, local = max(candidatas, key=lambda op: op[0])
                setores_visitados.add(chave)
                registrar("procurando monstros em setor do catálogo", alvo=local.monstro.id, grupo=local.monstro.grupo,
                         area=local.area, destino=local.posicao, xp_por_minuto_estimada=round(estimativa, 1),
                         taxa_exp_confirmada=round(exp_somada / exp_base_somada, 2) if exp_base_somada else None,
                         motivo="Sem alvo ativo ao alcance. Buscando outro setor com ganho e trajeto estimados.")
                try:
                    motor.rota.chegar(local.posicao, tolerancia=3.0)
                except (ErroRota, DeslocamentoInterrompido) as erro:
                    registrar("setor de treino inacessível nesta tentativa", area=local.area, motivo=str(erro))
                    continue
                acoes.aguardar(lambda: bool(alvos_visiveis()), timeout=TEMPO_PARA_APARECER)
                continue

            objeto, monstro, area = max(alvos, key=lambda op: avaliar(op[1], op[0].posicao, 1))
            setor = _regiao(area, objeto.posicao)
            desde, antes, nivel_anterior = acoes.sequencia, monotonic(), acoes.nivel
            _, previsao = self._plano_de_combate(monstro, acoes, tipo_ataque)
            seq_habilidade = None
            id_habilidade = None
            tentou_habilidade = False

            def antes_de_atacar(handle):
                nonlocal seq_habilidade, id_habilidade, tentou_habilidade
                if tentou_habilidade:
                    return False  # Uma ação de habilidade por luta, inclusive em retomada da aproximação.
                alvo = acoes.objetos.get(handle)
                if alvo is None or not alvo.vivo or alvo.tblidx != monstro.id:
                    return False
                _, plano = self._plano_de_combate(monstro, acoes, tipo_ataque, alvo=alvo)
                if plano is None:
                    return False
                habilidade, dano_estimado, ep, recarga = plano
                tentou_habilidade = True
                registrar("usando habilidade de treino", alvo=monstro.id, habilidade=habilidade.id,
                           poder_nominal=round(dano_estimado, 2), ep_disponivel=acoes.ep, custo_ep_estimado=ep)
                seq_habilidade = self._usar_no_alvo(acoes, alvo, habilidade, ep, recarga, consumiveis, registrar)
                if seq_habilidade is not None:
                    id_habilidade = habilidade.id
                return seq_habilidade is not None and acoes.derrota_confirmada(handle)

            registrar("alvo de treino observado", alvo=monstro.id, monstro_nivel=monstro.nivel, area=area,
                     grupo=monstro.grupo, habilidade_prevista=previsao[0].id if previsao else None,
                     motivo="Alvo normal de risco baixo segundo o catálogo e a posição observada.")
            try:
                opcoes = {"antes_de_atacar": antes_de_atacar} if previsao else {}
                derrotou = motor._perseguir_alvo(objeto.handle, verificar_risco=consumiveis.verificar_risco, **opcoes)
            except ErroConsumivel as erro:
                return pendente(str(erro), alvo=monstro.id, abates=abates)
            except HabilidadeSemConfirmacao as erro:
                return pendente(str(erro), alvo=monstro.id, abates=abates)
            except (ErroRota, AlvoForaDoAlcance, DeslocamentoInterrompido) as erro:
                registrar("alvo de treino descartado", alvo=monstro.id, motivo=str(erro))
                derrotou = False
            if not derrotou:
                rejeitados[objeto.handle] = objeto
                falhas_de_setor[setor] = falhas_de_setor.get(setor, 0) + 1
                falhas_de_especie[monstro.id] = falhas_de_especie.get(monstro.id, 0) + 1
                if falhas_de_setor[setor] >= 2:
                    pausas_de_setor[setor] = monotonic() + PAUSA_DO_SETOR
                    registrar("setor de treino adiado", alvo=monstro.id, area=area, setor=setor,
                             motivo="Dois alvos do setor não confirmaram derrota. Buscando outra região.")
                if falhas_de_especie[monstro.id] >= 3:
                    pausas_de_especie[monstro.id] = monotonic() + PAUSA_DA_ESPECIE
                    registrar("espécie de treino adiada", alvo=monstro.id,
                             motivo="A espécie falhou em três tentativas. Buscando outros monstros elegíveis.")
                continue

            abates += 1
            seq_ataque = next((seq for seq, q in acoes.eventos if seq > desde and q.opcode == GU_ATTACK
                              and len(q.corpo) >= 8 and unpack_from("<II", q.corpo) == (acoes.handle, objeto.handle)),
                               None)
            if seq_habilidade is not None:
                seq_ataque = min(seq_ataque, seq_habilidade) if seq_ataque is not None else seq_habilidade
            ganhos = []
            if seq_ataque is not None:
                try:
                    acoes.resposta(GU_EXP, seq_ataque, lambda corpo: _decodificar_exp(corpo, acoes.handle) is not None,
                                   timeout=3.5)
                except AcaoSemConfirmacao:
                    pass
                ganhos = [leitura for seq, q in acoes.eventos if seq > seq_ataque and q.opcode == GU_EXP
                          and (leitura := _decodificar_exp(q.corpo, acoes.handle)) is not None]
            if len(ganhos) != 1 or ganhos[0][1] == 0:
                sem_exp += 1
                setores_sem_exp.add(_regiao(area, objeto.posicao))
                registrar("derrota observada sem ganho de EXP verificável", alvo=monstro.id, area=area,
                         respostas=len(ganhos), motivo="Faltou uma confirmação inequívoca de EXP da ficha.")
                if sem_exp >= MAXIMO_DERROTAS_SEM_EXP:
                    return pendente("O treino parou após derrotas sem ganho verificável.", abates=abates)
                continue

            exp_confirmada, ganho = ganhos[0]
            if not self._exp_coerente(nivel_anterior, exp, acoes.nivel, exp_confirmada, ganho):
                return pendente("A EXP atual não confere com o ganho e o nível informados. Releia a ficha antes de continuar.",
                                abates=abates, exp_anterior=exp, exp_informada=exp_confirmada, ganho_informado=ganho)
            exp = exp_confirmada
            n, premio, segundos = observacoes.get((monstro.id, nivel_anterior), (0, 0, 0.0))
            observacoes[monstro.id, nivel_anterior] = n + 1, premio + ganho, segundos + monotonic() - antes
            exp_somada += ganho
            exp_base_somada += monstro.exp_base
            sem_exp = 0
            falhas_de_setor.pop(setor, None)
            falhas_de_especie.pop(monstro.id, None)
            setores_visitados.clear()
            decorrido = max(0.01, monotonic() - inicio_treino)
            exp_minuto = exp_somada * 60 / decorrido
            falta = self._faltam(acoes.nivel, exp, nivel_alvo)
            registrar("EXP confirmada após abate", alvo=monstro.id, area=area, abates=abates, ganho=ganho,
                     exp_atual=exp, exp_faltante=falta, nivel=acoes.nivel, nivel_alvo=nivel_alvo,
                     habilidade_confirmada=id_habilidade,
                     xp_por_minuto_observada=round(exp_minuto, 1),
                     taxa_exp_confirmada=round(exp_somada / exp_base_somada, 2),
                     segundos_restantes_estimados=round(falta * 60 / exp_minuto, 1) if falta is not None else None)
        registrar("nível de treino confirmado", nivel=acoes.nivel, nivel_alvo=nivel_alvo,
                 abates=abates, exp_confirmada=exp_somada)
        return True
