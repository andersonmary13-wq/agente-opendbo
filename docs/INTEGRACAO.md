# Integração e execução

## Dependências

- Windows, Python 3.11+ e Tk para a interface. Para decodificar e exibir texturas locais, pode-se instalar Pillow no ambiente Python.
- Uma instalação de teste autorizada do OpenDBO x64. O catálogo lê os recursos dessa instalação, como os roteiros de missões, o terreno e as tabelas de servidor. O código-fonte do empacotador do ambiente deve estar disponível para ler os índices locais.
- Para navegação nativa, compile `Rotas/ConsultarPathEngine.cpp` para x64 com MSVC e o cabeçalho do SDK PathEngine da sua instalação. O auxiliar carrega a DLL em tempo de execução. Obtenha os dois artefatos PathEngine pelo seu ambiente licenciado. [OpenDBO-Core](https://github.com/OpenDBO/OpenDBO-Core) · [PathEngine](https://pathengine.com/pricing/)

No Developer PowerShell do Visual Studio para x64, ajuste o caminho para o diretório que contém `i_pathengine.h` e compile o auxiliar.

```powershell
$pathEngineIncludes = 'C:\OpenDBO\PathEngine\include'
New-Item -ItemType Directory -Force .estado-local | Out-Null
cl.exe /nologo /std:c++17 /EHsc /I $pathEngineIncludes Rotas\ConsultarPathEngine.cpp /Fo:.estado-local\ConsultarPathEngine.obj /Fe:.estado-local\ConsultarPathEngine.exe
```

## Executor local

Use uma ficha descartável chamada AgenteTeste ou AgenteTeste2. Informe o ID confirmado na sua base de teste. O executor está vinculado a uma versão de protocolo e valida que os endereços de autenticação, seleção e jogo ficam em loopback IPv4. Ele lê a configuração de autenticação da pasta do cliente. A senha é solicitada durante a execução. Ajuste os caminhos, o ID da ficha e o ID da missão dos exemplos à sua instalação.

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

py -3 -B painel.py --cliente $cliente --fonte $fonte
```

Para usar a fila de um mapa, veja `--todas-do-mapa`, `--mapa`, `--permitir-viagem` e `--treinar-para-missoes` no comando de ajuda. Use um novo nome de arquivo em `--prova` a cada execução. `provar_tutorial.py --help` mostra o executor separado de demonstração do tutorial.

## Integrações C++

`Servidor/gameserver-posicao-propria.patch` é um candidato da árvore integrada x64. Ele expõe somente a posição da própria sessão em loopback. Quando o patch estiver aplicado, compilado e validado no GameServer compatível, acione essa leitura com `--movimento-observado`. O patch precisa ser portado para a revisão usada em cada ambiente. Sua aplicação direta no OpenDBO limpo foi reprovada no teste de contexto.

`Servidor/charserver-saida-segura.patch` registra a correção defensiva de uma corrida no encerramento da sessão da árvore integrada. Os fragmentos em `Cliente/` são a ponte experimental para fontes de cliente compatíveis, incluindo os ganchos de mundo e interface. A compilação automatizada da ponte em um checkout público continua pendente.

O painel lê o estado da ponte, a observação nativa ou uma API VIP compatível. Para ensaiar o adaptador VIP, use `painel.py --endpoint <URL-HTTPS>` e forneça `AGENTE_DBO_VIP_TOKEN` ao processo, mantendo o token fora do repositório. O serviço VIP do emulador precisa ser implementado separadamente.