# DBO Quests and Tutorial

The catalog combines server quest triggers and NPC, monster, reward, and world tables with text and terrain fields from the installed client. SHA-256 hashes are recorded in `catalogo.fontes` and `roteiro.fontes`. The local resources provide quest names in English.

`listar_missoes` uses the observed quest journal to confirm availability, progress, and completion. It associates a counter with an objective only when the container, action, and slot match the trigger. `escolher_proxima` prioritizes turn-ins and quests in progress, then estimates difficulty and breaks ties by distance. The catalog lists the base reward from the table. The client confirms the actual reward after turn-in.

## Verified Against the PC Installation Files

- The catalog parsed 2,886 quest triggers and identified 187 areas from NPC positions. Another 345 quests had no starting area confirmed by an NPC. These quests appear in an area's list when the journal shows them as active or when they are selected manually.
- The DBO tutorial uses `script/tl.lua`, the TQS file `00100.tqs`, and the monsters in `Spawn_MOB_Dungeon_000.rdf`. The extraction identified 174 groups, 35 conditions, and the 16 triggers invoked by the script.

## Walkthrough for Human DBO Characters

| Kame House group | In-game input | Required confirmation |
| --- | --- | --- |
| 1 and 3 | Wait for the opening cutscene and trigger 11015. | The script advances to the next group. |
| 45 and 48 | Drag the camera and walk to `(-97, 50, -156)`. | The client processes camera movement and arrival. |
| 60, 62, 67, and 75 | Open the menu and the skills window. Assign a learned attack from the starting kit to the first hotbar slot and close the skills window. Martial Artist has Double Strike 10311. Spiritualist has Rapid Shot 110111 and Double Bleed 110011. | The windows and hotbar state change, and the script advances. |
| 83, 85, 93, 95, 97, and 99 | Open the menu, character status, and inventory. Unequip and re-equip Scouter 60000000. Close character status and inventory. | The game accepts the slot change, and both windows are closed in group 99. |
| 104, 105, 112, 114, and 117 | Wait for event 1100001 to spawn the monster. Select and attack monster 1411104 at `(-105.06, 49.36, -155.07)` with a basic attack. | The basic attack clears the group. The game advances through triggers 11001 and 11002. |
| 119, 121, and 124 | Use the attack in the first hotbar slot on monster 4911110 at `(-95.86, 48.94, -157.37)`. | The skill takes effect. The game advances through triggers 11003 and 11004. |
| 126, 129, and 153 | Defeat monster 7211113 at `(-83.46, 47.40, -157.59)`, pick up the visible item, and wait. | The server confirms the pickup, and triggers 11005 and 11006 advance. |
| 156, 163, and 171 | Talk to Great Sea Turtle 7611104 at `(-77.78, -138.33)`, Trunks 7511101 at `(-101.64, -143.82)`, and Hope 2413107 at `(-111.25, -96.93)`. Advance the dialogue and select a valid option on each choice page. | Dialogues 11007, 11009, and 11012 finish. The game controls the cutscenes and transitions between them. |
| 173 | Wait for script 11013 to initiate the exit. | The trigger completes, the tutorial ends, and the character appears in the main world. |

In Water Storage, world 1 and area 200101011, a human Martial Artist meets YangYang 3171106 at `(4988.20, -48.78, 4007.64)`. A Spiritualist meets Shiro 3221202 at `(4701.54, -52.46, 4478.79)`. The agent talks to the NPC, confirms the offer, accepts quest 1923 or 1, uses Scouter 60000000 on that NPC in container 3, and returns to the turn-in dialogue in container 100. Reward rows 192301 and 101 grant 52 EXP and 2 Zeni at the rates configured in the installation examined. In-game proof consists of the quest appearing in the completed journal, the reward being paid, and the next quest, 1924 or 2, unlocking.

## Required Bridge Data

- Kame House actions rely on observed `tutorial.script_id`, `grupo_tl`, and `condicoes_pendentes` values. Client permissions govern movement, targeting, and attacks. The planner uses `habilidades_aprendidas` and `atalho_1` for the hotbar. `item_de_treino` identifies a drop in the current session's entity list after combat.
- Dialogue uses `dialog.kind`, `quest_id`, `container_id`, and `epoch` from the open page. The planner returns `narration_next` to advance a dialogue page and `narration_choose` to select an option. For a choice, it matches the option index against `next_container_id` or `text_id` and verifies that the branch reaches an ending. Confirm the page or condition change before taking the next action.
- Turn-in outside the tutorial uses the quest's actual container. `event_container` identifies the container associated with an event counter. `container_id` tracks the active quest step.

Verification covered direct inspection of the files, catalog, and planner and 18 automated tests. In simulations using the local resources, 20 conditions produced an action and 15 waited for the game. The simulations also traversed 37 narration pages and nine choices across the three final dialogues. Both Water Storage branches reached the next quest offer after simulated turn-in confirmation. A complete run in the client requires a bridge that publishes the current group and exposes normal controls for windows, the hotbar, and narration.

Run the following command from the repository root to repeat the tests.

```sh
python -B -m unittest Missoes.test_missoes -v
```

Independent review approved the catalog and planner for integration after retesting conflicting dialogue choices, absent drops or drops from another world, an unavailable skill list, a mismatched turn-in container, and arrival on a map other than Water Storage.
