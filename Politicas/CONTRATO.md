# Combat, Loot, and Trading Rules

The decision interface is `Politicas.politicas.decidir(observacao, configuracao)`. Each call returns `acao`, `motivo`, `argumentos`, and `requer_confirmacao`. The modules estimate outcomes and classify actions from the observations supplied. The integration layer handles movement, runtime table reads, commands, and confirmation.

## Configuration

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

`modo` accepts `missoes`, `farm_zeni`, or `farm_equipamentos`. The equipment filters are `todos`, `minha_classe`, `qualidades`, and `minha_classe_mais_qualidades`. The last filter includes equipment compatible with the character's class and equipment of any selected quality. `previa_filtro` describes the selected rule. `classificar_saque` returns a classification and reason for each item. In Zeni farming, `vender_ids` explicitly lists the items to pick up for sale. In quest mode, `itens_missao` protects items needed for the current objective.

## Observations

| Field | Data |
| --- | --- |
| `em_foco`, `pausado`, `acao_pendente` | Boolean values confirmed by the session controller. |
| `sessao`, `observacao_id` | Connection identity and observation revision. Purchases and sales require both. |
| `personagem` | `id`, `nivel`, `perfil` set to `dbo` or `ragnarok`, `classe_id`, `lp`, `lp_max`, `ep`, `ep_max`, and `zeni`. Resources and balance refer to the current state. |
| `alvos` | `id`, `hostil`, `vivo`, `na_area`, `alcancavel`, `distancia` in game units, `linha_livre`, and `em_alcance_basico`. To rank targets by loot, `chance_documentada` must come with `origem_chance="tabela_local"`. |
| `combate` | `alvo_objetivo_id`, `alvo_atual_id`, `atacantes`, `em_acao`, `risco_alto`, `pocao_lp_permite_recuar`, `lp_perda_s`, `lp_natural_s`, `ep_perda_s`, `ep_natural_s`, `inimigos_proximos_confirmados`, and `area_ataque_autorizada`. Rates come from observations of the same character in the same fight. |
| `habilidades` | `id`, `papel` set to `dano` or `buff`, `habilitada`, `alvo`, `efeito_id`, `custo_ep`, `custo_lp`, `recarga_restante_ms`, `alcance`, `area`, `prioridade_observada`, `usar_sob_ataque`, and `tentativas_esgotadas`. |
| `efeitos` | List of effects with `id`, `ativo`, `restante_ms`, and `infinito`. `[]` means effects were read and none are active. An absent field means the observation is still missing. |
| `consumiveis` | `id` identifying the action on the stack, `recurso`, `efeito="imediato"`, `restaura`, `estoque`, `habilitado`, `ativacao_ms`, `recarga_restante_ms`, `recarga_base_ms`, and `grupo_recarga` using the local group mask. |
| `recargas_consumiveis` | Each group's mask is the key, and its cooldown in milliseconds is the value. String keys in JSON are also accepted. A group of 0 explicitly indicates that a consumable has no cooldown group. |
| `saque` | `id`, `id_item`, `tipo`, `qualidade`, `identificado`, `disponivel`, `na_area`, `alcancavel`, `distancia`, and `comporta_empilhamento`. Class compatibility uses `compativel_classe`, `universal_classe`, `classes_permitidas`, or, for DBO items, `dominio="dbo"`, `mascara_classe_dbo`, and `raca_especial`. `nivel_minimo` specifies the minimum level requirement. |
| `bolsa` | `completa`, `vagas`, and `itens`. Each stack provides `id_pilha`, `id_item`, `quantidade`, known loot attributes, `protecoes_confirmadas`, `classificacao_confirmada`, `vendavel`, `preco_venda_unit`, and the flags `equipado`, `favorito`, `bloqueado`, `missao`, `selecionado`, and `reservado`. |
| `comercio` | `sincronizado`, `mercador`, `pendente`, `recibo`, and `prazo_pendente_excedido`. A confirmed merchant provides `id`, `autorizado`, `na_area`, `aberto`, and `ofertas` with `id_item`, `id_oferta`, `preco_unit`, `cabe_quantidade`, and `disponivel`. |

The returned actions are `aguardar_estado`, `aguardar`, `pausar`, `explorar`, `recuar`, `aproximar_alvo`, `atacar`, `usar_habilidade`, `usar_pocao`, `recolher`, `buscar_mercador`, `vender`, `comprar`, `aguardar_transacao`, and `transacao_confirmada`. The executor can call `decidir_combate`, `decidir_saque`, and `decidir_comercio` separately. The classifiers return `None` when no action applies. `observacoes_consumiveis` provides a separate reason for LP and EP decisions for the panel and logs.

## Confirmation and Economy

1. Before buying or selling, the executor persists `argumentos.transacao` with the action identifier. At execution time, it verifies the character, vendor, stack or offer, balance, price, and free inventory slots. Each authorization applies to one operation.
2. On subsequent calls, the executor sends the persisted record in `comercio.pendente`. When a receipt becomes available, it provides `id` and `estado` set to `sucesso`, `confirmada`, `falhou`, or `recusada`. After the action or a reconnect, `sincronizado` indicates a reliable new observation, especially of inventory and balance.
3. The pending record remains until reconciliation. The observed balance and item totals must match expectations. A discrepancy or timeout calls for a pause. An explicit rejection also calls for a pause and reassessment.
4. `Politicas.economia.resumo_zeni` counts confirmed events with unique identifiers. The difference between the observed balance and attributed inflows and outflows is reported as an unclassified change. Use the active time spent in an area to calculate earnings for that area.

## Sources Verified in the Local Version

- `DboShared/NtlShared2/NtlItem.h` defines qualities 1 through 5 as Normal, Superior, Excellent, Rare, and Legendary. A value of 0 indicates no quality. The version examined has five qualities.
- `Dbo_CheckClass` in `DboShared/NtlShared2/NtlItem.cpp` includes universal mask 127 and the base class of advancement classes. `DboShared/NtlShared2/RoModule/RoHumanEquipment.h` defines how the DBO human race restriction applies to Ragnarok profiles. Native compatibility confirmation takes precedence when available. Level, gender, and slot come from the item and the character record when the action involves equipping.
- `DboClient/Lib/NtlSimulation/NtlSobWorldItemAttr.cpp` uses data received by the client to populate loot type, Zeni, identification status, item table ID, quality, grade, battle attribute, and options. `DboClient/Client/Gui/DropItemInfoGui.cpp` uses the identification flag to build the tooltip. The availability of these fields depends on the source connected to the panel.
- `DboShared/NtlGameTable/UseItemTable.h` describes effects, amounts, durations, and cooldowns. `DboServer/Server/GameServer/player_item.cpp` checks cooldowns using the group mask. `DboShared/NtlShared2/RoModule/RoRecoveryItems.h` defines which DBO pills the local Ragnarok integration accepts. `catalogo_local.py` extracted 38 records from the verified header. Items 18011 and 18021 restore 750 LP and 530 EP, respectively. Both have 120,000 ms cooldowns in separate groups.
- `DboClient/Lib/NtlSimulation/NtlSobBuffAttr.h` and `DboShared/NtlGameTable/SkillTable.h` distinguish effect duration from cooldown. The policy respects an active effect after the skill becomes available again.
- `DboServer/Server/GameServer/ItemManager.cpp` combines world and monster loot groups by level, applies loot bag probabilities, and then rolls quality and options. `catalogo_local.extrair_rdf` read 14,731 items, 3,542 use entries, 351 bags, and 372 groups from the active RDF directory. The extracted records preserve each entry's base probability and the four source hashes. The effective chance for each monster depends on the runtime rules, luck, the rolled quality, and other modifiers. The policy accepts documented drop chances when the source provides them. Loot attributes observed before pickup and session observations are tracked separately from the catalog.

### Historical Macro

In `It's DBOG (farmer).mac.bak` with SHA-256 `A7DCDD2C53516A35F87E8BE43353D8B01449A0BCF989C0FDEFBA0D5F1562CB08`, `walkw` (6770) holds W for an interval and looks for targets along the way. `fight` (1724) checks whether the target panel is present. `buff1` through `buff6` (2676 to 2511) repeat keystrokes and reset a shared counter. `back_to_spot` (6141) uses fixed coordinates, and `stuckwalkback` (9680) resets counters and repeats pickup. The new controller can reuse the ideas of continuing to move between observations and checking whether a target is present. Effect duration, inventory, coordinates, and transaction confirmation require additional observations.

### Tests

Run the following command from the repository root.

```sh
python -B -m unittest Politicas.test_politicas -v
```

These tests simulate scenarios against the pure policy interface. Actual behavior on the map, in combat, in the loot tray, and at the merchant depends on the installed adapter.
