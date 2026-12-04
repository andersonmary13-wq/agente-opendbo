param(
    [Parameter(Mandatory=$true)][string]$Cliente,
    [Parameter(Mandatory=$true)][string]$Saida
)
$ErrorActionPreference = 'Stop'
$bridge = Join-Path $Cliente 'user/AgenteDBO'
$arquivoEstado = Join-Path $bridge 'estado.json'
$arquivoComando = Join-Path $bridge 'comando.txt'
$executavel = Join-Path $Cliente 'Client.exe'
$processo = @(Get-Process -Name Client -ErrorAction SilentlyContinue |
    Where-Object { $_.Path -eq $executavel })
if ($processo.Count -ne 1) { throw 'Abra uma única instância do cliente de teste.' }
$local = @(Get-NetTCPConnection -OwningProcess $processo[0].Id -State Established |
    Where-Object { $_.RemoteAddress -in @('127.0.0.1', '::1') })
if (!$local.Count) { throw 'A conexão de teste local ainda não está ativa.' }
$utf8 = [Text.UTF8Encoding]::new($false)
$global:sequenciaAgentePc = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()

function Ler-Estado {
    try {
        $atual = Get-Content -LiteralPath $arquivoEstado -Raw | ConvertFrom-Json
        if ($atual.schema -eq 1 -and
            [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() - $atual.timestamp_ms -lt 1900) {
            return $atual
        }
    } catch {}
    return $null
}

function Esperar-Estado([scriptblock]$Condicao, [int]$Tentativas = 35) {
    for ($i = 0; $i -lt $Tentativas; $i++) {
        $e = Ler-Estado
        if ($e -and (& $Condicao $e)) { return $e }
        Start-Sleep -Milliseconds 140
    }
    throw 'O cliente não publicou o estado esperado dentro do prazo.'
}

function Enviar-Comando($Estado, [string]$Nome, [object[]]$Argumentos=@()) {
    $global:sequenciaAgentePc = [Math]::Max($global:sequenciaAgentePc + 1, [long]$Estado.result.seq + 1)
    $prazo = [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds() + 2700
    $colunas = @($Estado.session,$global:sequenciaAgentePc,$Estado.world_id,$Estado.character.id,$prazo,$Nome) + $Argumentos
    $linha = ($colunas | ForEach-Object {
        if ($_ -is [IFormattable]) { $_.ToString($null,[Globalization.CultureInfo]::InvariantCulture) }
        else { [string]$_ }
    }) -join [char]9
    $temporario = Join-Path $bridge ('prova-'+[guid]::NewGuid().ToString('N')+'.tmp')
    [IO.File]::WriteAllText($temporario,$linha + [char]10,$utf8)
    if ([IO.File]::Exists($arquivoComando)) { [IO.File]::Replace($temporario,$arquivoComando,$null) }
    else { [IO.File]::Move($temporario,$arquivoComando) }
    $esperada = $global:sequenciaAgentePc
    Esperar-Estado { param($s) $s.result.seq -eq $esperada } 18
}

function Distancia($A, [double]$X, [double]$Z) {
    [Math]::Sqrt([Math]::Pow($A.x - $X,2) + [Math]::Pow($A.z - $Z,2))
}

$inicio = Esperar-Estado { param($s) $s.focused -and $null -ne $s.character }
$pos = $inicio.character
$raio = 15
$escopo = @($pos.x,$pos.z,$raio,$inicio.map_id)
$relatorio = [ordered]@{
    inicio = (Get-Date -Format o)
    cliente_sha256 = (Get-FileHash -LiteralPath $executavel).Hash
    cliente_pid = $processo[0].Id
    personagem = $pos.name
    mapa = $inicio.map_name
    mapa_id = $inicio.map_id
    mundo = $inicio.world_id
    raio = $raio
    centro = [ordered]@{ x = $pos.x; z = $pos.z }
    bolsa_observada = @($inicio.inventory).Count
    entidades_observadas = @($inicio.entities).Count
    provas = @()
}
try {
    $fora = Enviar-Comando $inicio 'probe' (@(($pos.x + 17),$pos.z) + $escopo)
    $relatorio.provas += [ordered]@{ caso='limite_do_raio'; resultado=$fora.result }
    if ($fora.result.status -ne 'rejected') { throw 'A ponte aceitou um destino fora do raio.' }
    $candidato = $null
    foreach ($angulo in @(0,45,90,135,180,225,270,315)) {
        $rad = $angulo * [Math]::PI / 180
        $x = $pos.x + 11 * [Math]::Cos($rad)
        $z = $pos.z + 11 * [Math]::Sin($rad)
        $consulta = Enviar-Comando $inicio 'probe' (@($x,$z) + $escopo)
        $relatorio.provas += [ordered]@{ caso='sondagem_geometrica'; x=$x; z=$z; resultado=$consulta.result }
        if ($consulta.result.status -eq 'accepted') {
            $candidato = @($x,$z)
            break
        }
    }
    if (!$candidato) { throw 'Nenhum trecho de 11 metros foi validado nas oito direções.' }
    $envio = Enviar-Comando $inicio 'move' ($candidato + $escopo)
    if ($envio.result.status -ne 'accepted') { throw "O cliente recusou o movimento: $($envio.result.reason)" }
    $fim = Esperar-Estado { param($s) $s.focused -and (Distancia $s.character $candidato[0] $candidato[1]) -lt 2.2 }
    $relatorio.provas += [ordered]@{
        caso='chegada'
        resultado='confirmada_por_coordenadas'
        distancia=Distancia $fim.character $pos.x $pos.z
        x=$fim.character.x
        z=$fim.character.z
        tempo_ms=$fim.timestamp_ms-$envio.timestamp_ms
    }
    $parou = Enviar-Comando $fim 'stop'
    $congelado = $parou.character
    Start-Sleep -Milliseconds 750
    $resto = Esperar-Estado { param($s) $s.timestamp_ms -gt $parou.timestamp_ms }
    $distanciaDepois = Distancia $resto.character $congelado.x $congelado.z
    $relatorio.provas += [ordered]@{
        caso='parada'; resultado=$parou.result; deslocamento_depois=$distanciaDepois
    }
    if ($distanciaDepois -gt 1) { throw 'A posição continuou avançando após a parada.' }
} catch {
    $relatorio.erro = $_.Exception.Message
    throw
} finally {
    $ultimo = Ler-Estado
    if ($ultimo -and $ultimo.session -eq $inicio.session) {
        try { $null = Enviar-Comando $ultimo 'stop' } catch {}
    }
    $relatorio.termino = Get-Date -Format o
    [IO.File]::WriteAllText($Saida,($relatorio | ConvertTo-Json -Depth 8),$utf8)
}
