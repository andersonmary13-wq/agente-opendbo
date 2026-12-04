# OpenDBO Agent

**Development preview.** An experimental questing and training agent for OpenDBO test installations. The repository includes a local game runner, a dashboard with a live map, navigation tools, combat and trade policies, integration sources, and tests.

## Current status

- The native runner uses standard authentication on local servers. On the test server, it completed the tutorial and early quests, trained from level 6 to 10, returned to the quest queue, and used recovery potions.
- The **Original Map** tab (_Mapa original_ in the Portuguese interface) displays the character, route, and progress reported by the native session. The dashboard's execution controls currently use the client bridge or experimental VIP adapter.
- Target selection across hunting sectors, native loot collection, and automatic equipment upgrades are open areas of development. The VIP adapter needs a compatible API. Quest and map coverage depends on the server version and its data.

## Getting started

Use Windows with Python 3.11 or newer. The dashboard uses Tk. Pillow is optional for displaying textures from a local installation.

```powershell
py -3 -B -m unittest discover -q
py -3 -B rodar_missoes.py --help
py -3 -B painel.py --help
```

Launch the dashboard with **Abrir painel.cmd**, or set the paths to your installation and run the following command.

```powershell
$client = 'C:\OpenDBO\Client'
$source = 'C:\OpenDBO\OpenDBO-Core'
$server = Join-Path $source 'DboServer/ExecutionEnv'
py -3 -B painel.py --cliente $client --servidor $server --fonte $source
```

The dashboard and runner use files from a compatible OpenDBO installation that you provide. See the [integration guide](docs/INTEGRACAO.md) for setup instructions, the test character requirements, and the navigation helper build.

## Contributing

Open an issue with the scenario, your OpenDBO version, and the result. Pull requests are welcome. See the [contribution guide](CONTRIBUTING.md) for test and reporting instructions.

This code is distributed under the [GNU AGPL v3](LICENSE), the same license as [OpenDBO-Core](https://github.com/OpenDBO/OpenDBO-Core/blob/master/LICENSE). This project is independent of OpenDBO upstream. The game files and PathEngine are separate dependencies.
