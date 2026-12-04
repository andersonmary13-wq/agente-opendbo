# Integration and setup

## Dependencies

- Windows, Python 3.11 or later, and Tk for the interface. Install Pillow in your Python environment if you want to decode and display local textures.
- An authorized OpenDBO x64 test installation. The catalog reads resources from this installation, including quest scripts, terrain data, and server tables. The source code for the installation’s packer is required to read the local indexes.
- For native navigation, compile `Rotas/ConsultarPathEngine.cpp` for x64 with MSVC and the PathEngine SDK header from your installation. The helper loads the DLL at runtime. Use the header and DLL from your licensed installation. [OpenDBO-Core](https://github.com/OpenDBO/OpenDBO-Core) · [PathEngine](https://pathengine.com/pricing/)

In Visual Studio Developer PowerShell configured for x64, set the path to the directory containing `i_pathengine.h` and compile the helper.

```powershell
$pathEngineIncludes = 'C:\OpenDBO\PathEngine\include'
New-Item -ItemType Directory -Force .estado-local | Out-Null
cl.exe /nologo /std:c++17 /EHsc /I $pathEngineIncludes Rotas\ConsultarPathEngine.cpp /Fo:.estado-local\ConsultarPathEngine.obj /Fe:.estado-local\ConsultarPathEngine.exe
```

## Local runner

Use a disposable character named `AgenteTeste` or `AgenteTeste2`. Look up the character ID in your test database. The runner targets a specific protocol version and requires the authentication, character selection, and game server addresses to use IPv4 loopback. It reads the authentication settings from the client directory and prompts for the password when it runs. Update the paths, character ID, and quest ID in the examples for your installation.

```powershell
$cliente = 'C:\OpenDBO\Cliente'
$fonte = 'C:\OpenDBO\OpenDBO-Core'
$servidor = Join-Path $fonte 'DboServer/ExecutionEnv'
$consulta = Join-Path $PWD '.estado-local/ConsultarPathEngine.exe'
$idFicha = 700002
$idMissao = 4
New-Item -ItemType Directory -Force .estado-local | Out-Null

py -3 -B rodar_missoes.py `
  --cliente $cliente --servidor $servidor --fonte $fonte `
  --consulta $consulta --personagem AgenteTeste2 --identidade $idFicha `
  --prova .estado-local/prova-01.jsonl --observacao .estado-local/estado-nativo.json `
  --missoes $idMissao

py -3 -B painel.py --cliente $cliente --servidor $servidor --fonte $fonte
```

To run the quest queue for a map, see `--todas-do-mapa`, `--mapa`, `--permitir-viagem`, and `--treinar-para-missoes` in the runner’s help. Set `--prova` to a new filename for each run. Use `provar_tutorial.py --help` to see the options for the separate tutorial demo runner.

## C++ integrations

`Servidor/gameserver-posicao-propria.patch` is an experimental patch from the integrated x64 source tree. Over loopback, it exposes only the position of the current session’s character. After applying the patch, building the compatible GameServer, and validating it, use `--movimento-observado` to enable position reads. Port the patch to the source revision used in each environment. The patch failed the context check on an unmodified OpenDBO checkout.

`Servidor/charserver-saida-segura.patch` addresses a race condition during session shutdown in the integrated source tree. The fragments in `Cliente/` provide an experimental bridge for compatible client source code, including hooks for the game world and UI. The automated bridge build from a public checkout is still pending.

The dashboard can read state from the client bridge, native observations, or a compatible VIP API. To try the VIP adapter, use `painel.py --endpoint <URL-HTTPS>` with your actual HTTPS URL and supply `AGENTE_DBO_VIP_TOKEN` to the process. Keep the token outside the repository. The emulator’s VIP service requires a separate implementation.
