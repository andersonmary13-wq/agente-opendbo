# Agente OpenDBO

**Em desenvolvimento.** Agente experimental de missões e treino para instalações de teste OpenDBO. O repositório reúne um executor nativo local, um painel em português, navegação, políticas de combate e comércio, fontes de integração e testes.

## Estado atual

- O executor nativo usa autenticação normal em servidores locais. Já demonstrou tutorial, missões iniciais, treino do nível 6 ao 10, retorno automático à fila de missões e uso de poções no servidor de teste.
- A aba **Mapa original** acompanha a ficha, o trajeto e o progresso publicado pela sessão nativa. Os controles de execução do painel pertencem à ponte de cliente ou ao adaptador VIP experimental.
- A busca de alvos por setor, a coleta no executor nativo e as melhorias automáticas de equipamento são frentes abertas. O adaptador VIP requer uma API compatível. A cobertura de missões e mapas depende dos dados e da versão do servidor.

## Começar pelo código

Use Windows com Python 3.11 ou mais recente. Tk é necessário para o painel. Pillow é opcional para a visualização das texturas locais.

```powershell
py -3 -B -m unittest discover -q
py -3 -B rodar_missoes.py --help
py -3 -B painel.py --help
```

Para abrir o painel, execute **Abrir painel.cmd** ou use os parâmetros abaixo com os caminhos da sua instalação.

```powershell
$cliente = 'C:\OpenDBO\Cliente'
$fonte = 'C:\OpenDBO\OpenDBO-Core'
$servidor = Join-Path $fonte 'DboServer/ExecutionEnv'
py -3 -B painel.py --cliente $cliente --servidor $servidor --fonte $fonte
```

O painel e o executor usam arquivos de uma instalação OpenDBO compatível que você fornece. Para montar o ambiente, usar uma ficha descartável e compilar o auxiliar de navegação, veja [Integração e execução](docs/INTEGRACAO.md).

## Contribuir

Abra uma issue com o cenário, a versão do OpenDBO e o resultado. Mudanças acompanhadas de um teste e de uma descrição da reprodução facilitam a revisão. Veja o [guia de contribuição](CONTRIBUTING.md).

O código é distribuído sob a [GNU AGPL v3](LICENSE), a mesma licença do [OpenDBO-Core](https://github.com/OpenDBO/OpenDBO-Core/blob/master/LICENSE). O projeto é independente do upstream. Os arquivos do jogo e o PathEngine são dependências obtidas separadamente.