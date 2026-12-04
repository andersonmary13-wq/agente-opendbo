import io
import json
import unittest
from http.client import IncompleteRead
from urllib.parse import urlsplit

from ponte import Estado, agora_ms
from ponte_servidor import PonteServidor, endpoint_valido


class ServicoSimulado:
    def __init__(self, versao=1):
        self.versao = versao
        self.pedidos = []

    def abrir(self, req, timeout):
        path = urlsplit(req.full_url)
        corpo = json.loads(req.data) if req.data else {}
        self.pedidos.append((path.hostname, path.path, corpo))
        if path.path.endswith("/personagens"):
            dados = {"server_id": "open-dbo-teste", "characters": [{"id": 42, "name": "Fighter"}],
                     "maps": [{"id": 200101011, "name": "Water Storage"}]}
        elif path.path.endswith("/sessoes"):
            dados = {"session": "s-42", "character_id": corpo["character_id"]}
        elif path.path.endswith("/estado"):
            dados = {"state": {"schema": 1, "session": "s-42", "server_id": "open-dbo-teste",
                               "map_version": "water-06", "timestamp_ms": agora_ms(),
                               "control_allowed": True, "world_id": 1, "map_id": 200101011,
                               "character": {"id": 42, "name": "Fighter", "x": 3, "z": 8}}}
        elif path.path.endswith("/comandos"):
            dados = {"session": "s-42", "seq": corpo["seq"]}
        elif path.path.endswith("/encerrar"):
            dados = {"session": "s-42", "closed": True}
        else:
            raise AssertionError(path.path)
        dados.setdefault("server_id", "open-dbo-teste")
        return io.BytesIO(json.dumps(dict(dados, api_version=self.versao)).encode())


class TransporteTest(unittest.TestCase):
    def test_lista_malformada_nao_vincula_instalacao(self):
        def abrir(req, timeout):
            return io.BytesIO(b'{"api_version": 1, "server_id": "teste", "characters": null}')

        ponte = PonteServidor("https://laboratorio.example", "token", abrir_url=abrir)
        with self.assertRaisesRegex(RuntimeError, "lista.*inválida"):
            ponte.listar_personagens()
        self.assertIsNone(ponte.servidor_id)

    def test_recusa_rotulos_ambiguos_antes_de_escolher_personagem(self):
        def abrir(req, timeout):
            dados = {"api_version": 1, "server_id": "teste",
                     "characters": [{"id": 1, "name": "Fighter"}, {"id": 2, "name": "Fighter"}]}
            return io.BytesIO(json.dumps(dados).encode())

        ponte = PonteServidor("https://laboratorio.example", "token", abrir_url=abrir)
        with self.assertRaisesRegex(RuntimeError, "duplicados"):
            ponte.listar_personagens()
        self.assertIsNone(ponte.servidor_id)

    def test_trata_resposta_interrompida(self):
        def abrir(req, timeout):
            raise IncompleteRead(b'{"api_version"', 30)

        ponte = PonteServidor("https://laboratorio.example", "token", abrir_url=abrir)
        with self.assertRaisesRegex(RuntimeError, "indisponível"):
            ponte.listar_personagens()

    def test_estado_sem_posicao_nao_chega_ao_painel(self):
        servico = ServicoSimulado()

        def abrir(req, timeout):
            resposta = servico.abrir(req, timeout)
            if req.full_url.endswith("/estado"):
                dados = json.load(resposta)
                del dados["state"]["character"]["x"]
                return io.BytesIO(json.dumps(dados).encode())
            return resposta

        ponte = PonteServidor("https://laboratorio.example", "token", abrir_url=abrir)
        ponte.listar_personagens()
        ponte.abrir_sessao(42)
        self.assertIsNone(ponte.ler())
        self.assertTrue(ponte.ultima_falha)

    def test_mesmo_fluxo_em_outro_dns_sem_cliente_local(self):
        servico = ServicoSimulado()
        for url in ("https://laboratorio-a.example", "https://laboratorio-b.example"):
            ponte = PonteServidor(url, "token-simulado", abrir_url=servico.abrir)
            self.assertEqual(ponte.listar_personagens()[0]["name"], "Fighter")
            self.assertEqual(ponte.servidor_id, "open-dbo-teste")
            ponte.abrir_sessao(42)
            estado = ponte.ler()
            self.assertEqual(estado.ponto, (3, 8))
            self.assertTrue(estado.focado)
            self.assertGreater(ponte.enviar(estado, "move", 5, 8), 0)
            ponte.encerrar()
            self.assertIsNone(ponte.sessao)
        self.assertEqual({p[0] for p in servico.pedidos}, {"laboratorio-a.example", "laboratorio-b.example"})

    def test_versao_incompativel_interrompe_antes_de_abrir_sessao(self):
        s = ServicoSimulado(versao=2)
        ponte = PonteServidor("https://laboratorio.example", "token", abrir_url=s.abrir)
        with self.assertRaisesRegex(RuntimeError, "incompatível"):
            ponte.listar_personagens()
        self.assertIsNone(ponte.sessao)
        self.assertEqual(len(s.pedidos), 1)

    def test_estado_de_outro_personagem_nao_pode_emitir_comando(self):
        s = ServicoSimulado()
        ponte = PonteServidor("https://laboratorio.example", "token", abrir_url=s.abrir)
        ponte.listar_personagens()
        ponte.abrir_sessao(42)
        dados = ponte.ler().dados
        dados["character"]["id"] = 55
        with self.assertRaisesRegex(RuntimeError, "outra sessão"):
            ponte.enviar(Estado(dados), "attack", 123)
        self.assertFalse(any(path.endswith("/comandos") for _, path, _ in s.pedidos))

    def test_tls_para_conexao_remota(self):
        self.assertEqual(endpoint_valido("http://127.0.0.1:8080/"), "http://127.0.0.1:8080")
        for endereco in ("http://laboratorio.example", "https://user:pass@laboratorio.example", "ftp://127.0.0.1"):
            with self.subTest(endereco=endereco), self.assertRaises(ValueError):
                endpoint_valido(endereco)

    def test_rejeita_estado_de_outra_instalacao_sem_enviar(self):
        s = ServicoSimulado()
        ponte = PonteServidor("https://laboratorio.example", "token", abrir_url=s.abrir)
        ponte.listar_personagens()
        ponte.abrir_sessao(42)
        dados = ponte.ler().dados
        dados["server_id"] = "outra-instalacao"
        with self.assertRaisesRegex(RuntimeError, "outra instalação"):
            ponte.enviar(Estado(dados), "stop")
        self.assertFalse(any(path.endswith("/comandos") for _, path, _ in s.pedidos))


if __name__ == "__main__":
    unittest.main()
