# Regras de combate, saque e comércio

A interface de decisão é `Politicas.politicas.decidir(observacao, configuracao)`. Cada chamada retorna `acao`, `motivo`, `argumentos` e `requer_confirmacao`. Os módulos estimam e classificam ações a partir das observações fornecidas. Movimento, leitura de tabelas em execução, comandos e confirmação ficam com o integrador.

## Configuração

```python
{
    "modo": "farm_equipamentos",
    "saque": {
        "filtro": "minha_classe_mais_qualidades",
        "qualidades": [5],
        "zeni": True,
        "identificar_incerto": False,
    },
    "comercio": {
        "vender_ids": [321],
        "visitar_com_vagas": 1,
        "sair_da_area": False,
        "reserva_zeni": 1200,
        "pocoes": {
            "lp": {"id_item": 18011, "minimo": 3, "alvo": 10},
            "ep": {"id_item": 18021, "minimo": 2, "alvo": 7},
        },
    },
}
```

`modo` aceita `missoes`, `farm_zeni` ou `farm_equipamentos`. Os filtros de equipamento são `todos`, `minha_classe`, `qualidades` e `minha_classe_mais_qualidades`. A última opção usa a união da compatibilidade de classe com as qualidades marcadas. A função `previa_filtro` descreve a regra. `classificar_saque` devolve uma classificação e seu motivo para cada item. No farm de Zeni, `vender_ids` serve de lista explícita para recolher itens destinados à venda. No modo de missões, `itens_missao` preserva os itens do objetivo atual.

## Observações

| Campo | Dados |
|---|---|
| `em_foco`, `pausado`, `acao_pendente` | Valores booleanos confirmados pelo controle da sessão. |
| `sessao`, `observacao_id` | Identidade da conexão e versão de leitura. A compra e a venda exigem ambos. |
| `personagem` | `id`, `nivel`, `perfil` igual a `dbo` ou `ragnarok`, `classe_id`, `lp`, `lp_max`, `ep`, `ep_max` e `zeni`. Os recursos e o saldo se referem ao estado atual. |
| `alvos` | `id`, `hostil`, `vivo`, `na_area`, `alcancavel`, `distancia` em unidades do jogo, `linha_livre` e `em_alcance_basico`. Para ranquear por saque, `chance_documentada` deve vir com `origem_chance="tabela_local"`. |
| `combate` | `alvo_objetivo_id`, `alvo_atual_id`, `atacantes`, `em_acao`, `risco_alto`, `pocao_lp_permite_recuar`, `lp_perda_s`, `lp_natural_s`, `ep_perda_s`, `ep_natural_s`, `inimigos_proximos_confirmados` e `area_ataque_autorizada`. Taxas se baseiam nas observações do mesmo personagem e combate. |
| `habilidades` | `id`, `papel` igual a `dano` ou `buff`, `habilitada`, `alvo`, `efeito_id`, `custo_ep`, `custo_lp`, `recarga_restante_ms`, `alcance`, `area`, `prioridade_observada`, `usar_sob_ataque` e `tentativas_esgotadas`. |
| `efeitos` | Lista de efeitos com `id`, `ativo`, `restante_ms` e `infinito`. `[]` significa efeitos lidos e nenhum ativo. Campo ausente significa que a observação ainda falta. |
| `consumiveis` | `id` de referência para a ação sobre a pilha, `recurso`, `efeito="imediato"`, `restaura`, `estoque`, `habilitado`, `ativacao_ms`, `recarga_restante_ms`, `recarga_base_ms` e `grupo_recarga` pela máscara local. |
| `recargas_consumiveis` | Máscara de cada grupo como chave, tempo de recarga em ms como valor. Chave JSON em texto também funciona. Grupo 0 em um consumível indica ausência confirmada de grupo. |
| `saque` | `id`, `id_item`, `tipo`, `qualidade`, `identificado`, `disponivel`, `na_area`, `alcancavel`, `distancia` e `comporta_empilhamento`. Compatibilidade usa `compativel_classe`, `universal_classe`, `classes_permitidas` ou, para itens DBO, `dominio="dbo"`, `mascara_classe_dbo` e `raca_especial`. `nivel_minimo` informa a progressão. |
| `bolsa` | `completa`, `vagas`, `itens`. Cada pilha informa `id_pilha`, `id_item`, `quantidade`, as características de saque quando conhecidas, `protecoes_confirmadas`, `classificacao_confirmada`, `vendavel`, `preco_venda_unit` e as marcas `equipado`, `favorito`, `bloqueado`, `missao`, `selecionado` e `reservado`. |
| `comercio` | `sincronizado`, `mercador`, `pendente`, `recibo`, `prazo_pendente_excedido`. O mercador confirmado informa `id`, `autorizado`, `na_area`, `aberto` e `ofertas` com `id_item`, `id_oferta`, `preco_unit`, `cabe_quantidade` e `disponivel`. |

As ações retornadas são `aguardar_estado`, `aguardar`, `pausar`, `explorar`, `recuar`, `aproximar_alvo`, `atacar`, `usar_habilidade`, `usar_pocao`, `recolher`, `buscar_mercador`, `vender`, `comprar`, `aguardar_transacao` e `transacao_confirmada`. `decidir_combate`, `decidir_saque` e `decidir_comercio` podem ser chamados separadamente pela execução. Os classificadores retornam `None` quando não há ação aplicável. `observacoes_consumiveis` fornece a razão por LP e EP para exibir no painel e registrar.

## Confirmação e economia

1. Antes de comprar ou vender, o executor persiste `argumentos.transacao` com o identificador da ação. Confere o mesmo personagem, vendedor, pilha ou oferta, saldo, preço e espaços no instante da execução. Cada autorização vale uma operação.
2. Nas chamadas seguintes, envia o registro persistido em `comercio.pendente`. Informa o recibo quando disponível, com `id` e `estado` igual a `sucesso`, `confirmada`, `falhou` ou `recusada`. Após a ação ou reconexão, `sincronizado` representa uma leitura confiável posterior, especialmente da bolsa e do saldo.
3. O campo pendente permanece até a reconciliação. Saldo e total de itens esperados precisam bater. Uma divergência ou timeout pede pausa. Um recibo explícito de recusa também pede pausa e nova avaliação.
4. `Politicas.economia.resumo_zeni` usa somente eventos confirmados com identidade única. A diferença entre o saldo observado e as entradas/saídas atribuídas aparece como variação sem classificação. Calcule o ganho por área usando o tempo ativo da mesma área.

## Fontes conferidas na versão local

- `DboShared/NtlShared2/NtlItem.h` enumera as qualidades de 1 a 5 como Normal, Superior, Excellent, Rare e Legendary. O valor 0 sinaliza ausência de qualidade. A versão conferida tem cinco qualidades.
- `DboShared/NtlShared2/NtlItem.cpp`, função `Dbo_CheckClass`, inclui a máscara universal 127 e a classe base das evoluções. `DboShared/NtlShared2/RoModule/RoHumanEquipment.h` define a relação humano e raça para equipamento DBO em perfil Ragnarok. A confirmação nativa da compatibilidade prevalece onde estiver disponível. Nível, gênero e slot vêm do item e da ficha quando a ação exige equipar.
- `DboClient/Lib/NtlSimulation/NtlSobWorldItemAttr.cpp` preenche tipo do drop, Zeni, identificação, item de tabela, qualidade, grau, atributo de batalha e opções com dados recebidos pelo cliente. `DboClient/Client/Gui/DropItemInfoGui.cpp` usa a flag de identificação ao montar o tooltip. A disponibilidade efetiva depende da fonte de leitura conectada ao painel.
- `DboShared/NtlGameTable/UseItemTable.h` descreve efeitos, valores, duração e recarga. `DboServer/Server/GameServer/player_item.cpp` verifica a recarga pela máscara do grupo. `DboShared/NtlShared2/RoModule/RoRecoveryItems.h` fixa o contrato local de pílulas DBO aceitas pelo caminho Ragnarok. `catalogo_local.py` extrai 38 registros do cabeçalho conferido. Os itens 18011 e 18021 recuperam respectivamente 750 LP e 530 EP, ambos com 120.000 ms de recarga em grupos distintos.
- `DboClient/Lib/NtlSimulation/NtlSobBuffAttr.h` e `DboShared/NtlGameTable/SkillTable.h` distinguem efeito e recarga. As decisões mantêm um efeito ativo mesmo quando a habilidade volta a ficar disponível.
- `DboServer/Server/GameServer/ItemManager.cpp` junta os grupos de drop de mundo e monstro por nível, aplica as probabilidades das bolsas e depois gera qualidade e opções. `catalogo_local.extrair_rdf` leu 14.731 itens, 3.542 usos, 351 bolsas e 372 grupos do diretório RDF ativo. Os registros extraídos preservam a probabilidade-base de cada linha e os quatro hashes de origem. A chance efetiva por monstro ainda depende das regras selecionadas em execução, sorte, qualidade gerada e demais modificadores. A política já aceita a chance documentada quando a fonte tiver esses dados. Atributos lidos no drop e observações de sessão ficam distintos do catálogo.

### Macro histórico

No `It's DBOG (farmer).mac.bak` de SHA-256 `A7DCDD2C53516A35F87E8BE43353D8B01449A0BCF989C0FDEFBA0D5F1562CB08`, `walkw` (6770) mantém W por um intervalo e busca alvo durante o trecho. `fight` (1724) se baseia na presença do painel do alvo. `buff1` a `buff6` (2676 a 2511) repetem teclas e zeram um contador comum. `back_to_spot` (6141) usa coordenadas fixas e `stuckwalkback` (9680) reinicia contadores e repete coleta. O novo controlador pode aproveitar a ideia de continuar o movimento entre observações e a verificação de presença do alvo. Duração de efeitos, bolsa, coordenadas e confirmação de transações exigem observações adicionais.

### Testes

Execute na pasta `agente-dbo` com `python -B -m unittest Politicas.test_politicas -v`. São cenários simulados sobre a interface pura. Os resultados em mapa, batalha, bandeja de saque e mercador dependem do adapter efetivamente instalado.
