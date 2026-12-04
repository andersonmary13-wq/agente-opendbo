# Missões e tutorial do DBO

O catálogo cruza gatilhos do servidor, tabelas de NPCs, monstros, recompensas e mundos com os textos e campos de terreno do cliente instalado. Os SHA-256 ficam registrados em `catalogo.fontes` e `roteiro.fontes`. Os recursos locais usam inglês para os nomes de missões.

`listar_missoes` usa o diário observado para confirmar disponibilidade, progresso e conclusão. Um contador só é associado ao objetivo quando contêiner, ação e slot coincidem com o gatilho. `escolher_proxima` prioriza entregas e missões em andamento, depois estima dificuldade e usa distância para desempatar. A recompensa indicativa do catálogo vem da tabela base. O pagamento se confirma no cliente depois da entrega.

## Conferência nos arquivos do PC

- Interpretados 2.886 gatilhos de missão com 187 áreas identificadas por posição de NPC. Outros 345 ficaram sem área inicial confirmada por NPC. Essas missões entram na lista de uma área quando o diário as mostra ativas ou foram selecionadas manualmente.
- O tutorial DBO usa `script/tl.lua`, o TQS `00100.tqs` e os monstros de `Spawn_MOB_Dungeon_000.rdf`. Extraídos 174 grupos, 35 condições e os 16 gatilhos invocados pelo roteiro.

## Roteiro do personagem DBO humano

| Grupo em Kame House | Entrada pelo controle do jogo | Confirmação necessária |
| --- | --- | --- |
| 1 e 3 | Aguardar a cena inicial e o gatilho 11015. | Próximo grupo do roteiro. |
| 45 e 48 | Arrastar a câmera e caminhar ao ponto `(-97, 50, -156)`. | Movimento da câmera e chegada processados pelo cliente. |
| 60, 62, 67 e 75 | Abrir menu e habilidades. Registrar no primeiro atalho um ataque aprendido do kit e fechar habilidades. Martial Artist tem Double Strike 10311. Spiritualist tem Rapid Shot 110111 e Double Bleed 110011. | Janelas e atalho mudam, e o roteiro avança. |
| 83, 85, 93, 95, 97 e 99 | Abrir menu, status e bolsa. Tirar e equipar o Scouter 60000000. Fechar status e bolsa. | O jogo aceita a troca de slot e as duas janelas fecham no grupo 99. |
| 104, 105, 112, 114 e 117 | Aguardar a criação pelo evento 1100001. Selecionar e atacar normalmente o monstro 1411104 em `(-105.06, 49.36, -155.07)`. | O ataque normal confirma o grupo. Os gatilhos 11001 e 11002 transitam pelo jogo. |
| 119, 121 e 124 | Usar o primeiro atalho de ataque no monstro 4911110 em `(-95.86, 48.94, -157.37)`. | A habilidade foi aplicada. Os gatilhos 11003 e 11004 transitam pelo jogo. |
| 126, 129 e 153 | Derrotar o monstro 7211113 em `(-83.46, 47.40, -157.59)`, recolher o item visível e aguardar. | O servidor confirma a coleta e os gatilhos 11005 e 11006 avançam. |
| 156, 163 e 171 | Falar com Great Sea Turtle 7611104 em `(-77.78, -138.33)`, Trunks 7511101 em `(-101.64, -143.82)` e Hope 2413107 em `(-111.25, -96.93)`. Avançar as falas e escolher uma opção válida de cada página. | Os diálogos 11007, 11009 e 11012 chegam ao fim. Entre eles, o jogo controla as cenas e transições. |
| 173 | Aguardar a saída comandada pelo roteiro 11013. | Gatilho concluído, fim do tutorial e presença no mundo principal. |

Ao chegar a Water Storage, mundo 1 e área 200101011, o humano Martial Artist encontra YangYang 3171106 em `(4988.20, -48.78, 4007.64)`. O Spiritualist encontra Shiro 3221202 em `(4701.54, -52.46, 4478.79)`. O agente consulta o NPC, confirma a oferta, aceita a missão 1923 ou 1, usa o Scouter 60000000 no próprio NPC no contêiner 3 e volta ao diálogo de entrega no 100. As linhas 192301 e 101 dão 52 EXP e 2 Zeni na configuração de taxas da instalação consultada. A prova no jogo é a entrada da missão no histórico, o pagamento e o desbloqueio da missão seguinte, 1924 ou 2.

## Dados necessários na ponte

- Ações de Kame House dependem de `tutorial.script_id`, `grupo_tl` e `condicoes_pendentes` observados. As permissões do cliente controlam movimento, seleção e ataques. Para a barra, o planejador usa `habilidades_aprendidas` e `atalho_1`. `item_de_treino` identifica um drop presente na lista de entidades da sessão atual, depois do combate.
- As falas usam `dialog.kind`, `quest_id`, `container_id` e `epoch` da página aberta. O planejador retorna `narration_next` para fala e `narration_choose` para escolha. Na escolha, cruza índice com `next_container_id` ou `text_id` e verifica se o ramo chega ao fim. Confirme a mudança da página ou da condição antes da próxima ação.
- A entrega exterior usa o contêiner real da missão. `event_container` é a referência do contador de um evento e tem significado diferente de `container_id`, que acompanha a etapa ativa.

Os arquivos, o catálogo e o planejamento foram verificados por leitura real e com 18 testes automatizados. Em simulação sobre os recursos locais, 20 condições produziram uma ação e 15 aguardaram o jogo. Também foram percorridas 37 páginas de narração e nove escolhas nos três diálogos finais. Os dois ramos de Water Storage chegaram à oferta seguinte após a confirmação simulada da entrega. A execução completa no cliente requer a ponte publicar o grupo e oferecer os controles normais das janelas, da barra e da narração. No diretório `agente-dbo`, rode `python -B -m unittest Missoes.test_missoes -v` para repetir os testes.

A revisão independente aprovou catálogo e planejador para integração após repetir os casos de opção contraditória do diálogo, drop ausente ou de outro mundo, lista de habilidades indisponível, contêiner de entrega divergente e saída em mapa diferente de Water Storage.
