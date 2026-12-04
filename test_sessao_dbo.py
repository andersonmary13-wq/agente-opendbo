import errno
import socket
import struct
import time
import unittest
from threading import Event
from unittest.mock import Mock, patch

import sessao_dbo as dbo


def quadro_perfil(conta, char_id, resultado):
    corpo = struct.pack("<HHHIIQQ", 6, 7, resultado, conta, char_id, 1, 1)
    return dbo.Quadro(dbo.CU_PERFIL_LOCAL, corpo.ljust(287, b"\x00"))


def sessao_com_socket(cliente, *, canal="game", observador_conexao=None):
    sessao = dbo.SessaoDBO(("localhost", 20200), observador_conexao=observador_conexao)
    return sessao, ligar_socket(sessao, canal, cliente)


def ligar_socket(sessao, canal, cliente):
    transporte = Mock(wraps=cliente)
    transporte.setsockopt.return_value = None
    with patch.object(dbo.socket, "create_connection", return_value=transporte):
        sessao._conectar(canal, ("127.0.0.1", 20200))
    return sessao._canal(canal)


def ler_exato(sock, tamanho):
    dados = bytearray()
    while len(dados) < tamanho:
        trecho = sock.recv(tamanho - len(dados))
        if not trecho:
            raise EOFError("O par de teste fechou antes de enviar o quadro.")
        dados.extend(trecho)
    return bytes(dados)


class SessaoNativaTest(unittest.TestCase):
    def test_saida_do_lobby_confirmada_antes_de_fechar_e_bind_da_ficha(self):
        ficha = dbo.Personagem(700002, "AgenteTeste2", 3, 0, 0, 1, 1, (4, 1, 2), True, False, False)
        sessao = dbo.SessaoDBO(("127.0.0.1", 20200), confirmar_perfil_local=False)
        sessao._conta = 77
        sessao.canais = (dbo.Canal(0, 1, 20),)
        selecao = struct.pack("<HI16s65sH", 200, ficha.id, b"chave", b"127.0.0.1", 30000)
        avatar = bytearray(1442)
        struct.pack_into("<I", avatar, 0, 77)
        struct.pack_into("<I", avatar, 11, ficha.id)
        struct.pack_into("<BII", avatar, 409, 1, 1, 6)
        mundo = bytearray(154)
        struct.pack_into("<fff", mundo, 0, 4, 1, 2)
        struct.pack_into("<II", mundo, 24, 1, 1)
        respostas = {
            (dbo.CU_CONNECT_WAIT_CHECK_RES, dbo.CU_CONNECT_WAIT_COUNT_NFY):
                dbo.Quadro(dbo.CU_CONNECT_WAIT_CHECK_RES, struct.pack("<H", 200)),
            dbo.CU_CHARACTER_SELECT_RES: dbo.Quadro(dbo.CU_CHARACTER_SELECT_RES, selecao),
            dbo.GU_GAME_ENTER_RES: dbo.Quadro(dbo.GU_GAME_ENTER_RES, struct.pack("<H", 500).ljust(77, b"\0")),
            dbo.CU_CHARACTER_EXIT_RES: dbo.Quadro(dbo.CU_CHARACTER_EXIT_RES, struct.pack("<H", 200).ljust(20, b"\0")),
            dbo.GU_AVATAR_CHAR_INFO: dbo.Quadro(dbo.GU_AVATAR_CHAR_INFO, bytes(avatar)),
            dbo.GU_AVATAR_WORLD_INFO: dbo.Quadro(dbo.GU_AVATAR_WORLD_INFO, bytes(mundo)),
        }
        eventos = []

        def receber(opcode, *, canal="game", **kwargs):
            eventos.append(("receber", canal, opcode))
            return respostas.get(opcode)

        with patch.object(sessao, "listar_personagens", return_value=(ficha,)), \
                patch.object(sessao, "_confirmar_dbo"), patch.object(sessao, "_conectar"), \
                patch.object(sessao, "_canal"), patch.object(sessao, "enviar"), \
                patch.object(sessao, "aguardar", side_effect=receber), \
                patch.object(sessao, "_desconectar", side_effect=lambda canal: eventos.append(("fechar", canal))):
            self.assertEqual(sessao.entrar(ficha.nome), ficha)
        self.assertLess(eventos.index(("receber", "char", 3011)), eventos.index(("fechar", "char")))
        self.assertEqual(sessao.ponto_retorno, (1, 1, 6))

    def test_tcp_parcial_depois_do_timeout_e_fila_preservada(self):
        cliente, servidor = socket.socketpair()
        with cliente, servidor:
            servidor.settimeout(0.5)
            sessao, _ = sessao_com_socket(cliente)
            sessao.enviar(dbo.UG_CHAR_READY, b"\x00")
            self.assertEqual(ler_exato(servidor, 19),
                             struct.pack("<HH4xQHB", 3, 0, 0, dbo.UG_CHAR_READY, 0))
            sessao.enviar(dbo.UG_ENTER_WORLD)
            self.assertEqual(ler_exato(servidor, 18),
                             struct.pack("<HH4xQH", 2, 1, 0, dbo.UG_ENTER_WORLD))

            movimento = struct.pack("<HH4xQH", 2, 0, 0, 5100)
            confirmacao = struct.pack("<HH4xQH", 2, 1, 0, dbo.GU_ENTER_WORLD_COMPLETE)
            servidor.sendall(movimento[:9])
            with self.assertRaises(TimeoutError):
                sessao.receber(timeout=0.03)
            espera = sessao.telemetria_conexao()[-1]
            self.assertEqual((espera["evento"], espera["canal"], espera["erro"]),
                             ("aguardando_dados", "game", "prazo_local"))
            self.assertGreaterEqual(espera["desde_leitura_ms"], 0)
            self.assertIsNone(espera["desde_sinal_ms"])
            servidor.sendall(movimento[9:] + confirmacao)
            self.assertEqual(sessao.aguardar(dbo.GU_ENTER_WORLD_COMPLETE).opcode, dbo.GU_ENTER_WORLD_COMPLETE)
            self.assertEqual(sessao.receber().opcode, 5100)

            servidor.sendall(struct.pack("<HH4xQH", 2, 7, 0, 5101))
            with self.assertRaisesRegex(dbo.ErroSessao, "Cabeçalho nativo incompatível"):
                sessao.receber()

    def test_keepalive_enviado_durante_espera_e_contabilizado_na_sequencia(self):
        cliente, servidor = socket.socketpair()
        with cliente, servidor:
            servidor.settimeout(0.5)
            sessao, fio = sessao_com_socket(cliente)
            fio.proximo_alive = time.monotonic() + 0.02

            with self.assertRaises(TimeoutError):
                sessao.receber(timeout=0.3)
            self.assertEqual(ler_exato(servidor, 18),
                             struct.pack("<HH4xQH", 2, 0, 0, 1))
            sessao.enviar(dbo.UG_ENTER_WORLD)
            self.assertEqual(ler_exato(servidor, 18),
                             struct.pack("<HH4xQH", 2, 1, 0, dbo.UG_ENTER_WORLD))

            servidor.sendall(struct.pack("<HH4xQH", 2, 0, 0, dbo.GU_ENTER_WORLD_COMPLETE))
            self.assertEqual(sessao.receber().opcode, dbo.GU_ENTER_WORLD_COMPLETE)

    def test_relatorio_do_jogo_usa_tempo_medido_e_camera_inexistente(self):
        cliente, servidor = socket.socketpair()
        with cliente, servidor:
            servidor.settimeout(0.5)
            sessao, fio = sessao_com_socket(cliente)
            fio.proximo_alive = 1000.0
            fio.info_jogo = dbo._InfoJogo(10.0, 120.0)
            with patch.object(dbo.time, "time", side_effect=[1120, 1210]), \
                    patch.object(dbo.time, "monotonic", side_effect=[120.125, 230.250]):
                fio._manter_vivo(119.5, 0.5)
                fio._manter_vivo(120.0, 0.5)
                fio._manter_vivo(230.0, 0.5)
            estrutura = "<HH4xQHf?I"
            primeiro = struct.unpack(estrutura, ler_exato(servidor, 27))
            segundo = struct.unpack(estrutura, ler_exato(servidor, 27))
            self.assertEqual(primeiro, (11, 0, 0, 4328, 110.0, False, 0))
            self.assertEqual(segundo, (11, 1, 0, 4328, 220.0, True, 0))
            ultimo = sessao.telemetria_conexao()[-1]
            self.assertEqual(ultimo["evento"], "relatorio_enviado")
            self.assertEqual(ultimo["intervalo_relatorio_ms"], 110125)
            self.assertEqual(ultimo["desde_relatorio_ms"], 0)

    def test_relatorio_acorda_espera_antes_do_proximo_sinal(self):
        cliente, servidor = socket.socketpair()
        with cliente, servidor:
            sessao, fio = sessao_com_socket(cliente)
            servidor.settimeout(0.5)
            agora = time.monotonic()
            fio.proximo_alive = agora + 10
            fio.info_jogo = dbo._InfoJogo(agora, agora + 0.015)
            with self.assertRaises(TimeoutError):
                sessao.receber(timeout=0.1)
            tamanho, seq, _, opcode, *_ = struct.unpack("<HH4xQHf?I", ler_exato(servidor, 27))
            self.assertEqual((tamanho, seq, opcode), (11, 0, dbo.UG_CLIENT_INFO_NFY))
            eventos = sessao.telemetria_conexao()
            self.assertEqual([e["evento"] for e in eventos],
                             ["conectado", "relatorio_enviado", "aguardando_dados"])
            self.assertGreaterEqual(eventos[-1]["desde_relatorio_ms"], 0)

    def test_recalcula_prazo_de_leitura_apos_manutencao_da_conexao(self):
        cliente, servidor = socket.socketpair()
        with cliente, servidor:
            sessao, fio = sessao_com_socket(cliente)
            agora = time.monotonic()
            with patch.object(fio, "_manter_vivo") as manter, \
                    patch.object(dbo.time, "monotonic", side_effect=[agora, agora + 0.2, agora + 0.2]):
                with self.assertRaises(TimeoutError):
                    fio._carregar(16, agora + 0.1)
            manter.assert_called_once()
            fio.sock.recv.assert_not_called()
            self.assertEqual(sessao.telemetria_conexao()[-1]["erro"], "prazo_local")

    def test_envios_com_mesmo_vencimento_dividem_o_orcamento(self):
        cliente, servidor = socket.socketpair()
        with cliente, servidor:
            sessao, fio = sessao_com_socket(cliente)
            servidor.settimeout(0.5)
            agora = time.monotonic()
            fio.proximo_alive = agora
            fio.info_jogo = dbo._InfoJogo(agora - 110, agora)
            with patch.object(dbo.time, "monotonic", side_effect=[agora + 0.075, agora + 0.085]):
                fio._manter_vivo(agora, 0.1)
            timeouts = [chamada.args[0] for chamada in fio.sock.settimeout.call_args_list]
            self.assertAlmostEqual(timeouts[0], 0.1, places=4)
            self.assertAlmostEqual(timeouts[1], 0.025, places=4)
            self.assertEqual(ler_exato(servidor, 18), struct.pack("<HH4xQH", 2, 0, 0, 1))
            relatorio = struct.unpack("<HH4xQHf?I", ler_exato(servidor, 27))
            self.assertEqual(relatorio[:4], (11, 1, 0, dbo.UG_CLIENT_INFO_NFY))
            self.assertEqual(sessao.telemetria_conexao()[-1]["evento"], "relatorio_enviado")

    def test_relatorio_pendente_quando_sinal_ja_consumiu_o_prazo(self):
        cliente, servidor = socket.socketpair()
        with cliente, servidor:
            sessao, fio = sessao_com_socket(cliente)
            agora = time.monotonic()
            fio.proximo_alive = agora
            fio.info_jogo = dbo._InfoJogo(agora - 110, agora)
            with patch.object(dbo.time, "monotonic", return_value=agora + 0.2):
                fio._manter_vivo(agora, 0.1)
                self.assertEqual(fio.info_jogo.proximo, agora)
                self.assertEqual(sessao.telemetria_conexao()[-1]["evento"], "sinal_enviado")
                fio._manter_vivo(agora + 0.2, 0.1)
            self.assertEqual(sessao.telemetria_conexao()[-1]["evento"], "relatorio_enviado")

    def test_lobby_permanece_ativo_ao_aguardar_resposta_lenta_do_game(self):
        cli_char, srv_char = socket.socketpair()
        cli_game, srv_game = socket.socketpair()
        with cli_char, srv_char, cli_game, srv_game:
            srv_char.settimeout(0.5)
            agora = 100.0
            with patch.object(dbo.time, "monotonic", side_effect=lambda: agora):
                sessao, lobby = sessao_com_socket(cli_char, canal="char")
                mapa = ligar_socket(sessao, "game", cli_game)
                lobby.proximo_alive = 101.0
                mapa.proximo_alive = 121.0

                def receber_game(_):
                    nonlocal agora
                    agora += mapa.sock.settimeout.call_args.args[0]
                    if agora < 117:
                        raise TimeoutError
                    return struct.pack("<HH4xQH", 2, 0, 0, dbo.GU_GAME_ENTER_RES)

                mapa.sock.recv.side_effect = receber_game
                self.assertEqual(sessao.aguardar(dbo.GU_GAME_ENTER_RES, timeout=20).opcode,
                                 dbo.GU_GAME_ENTER_RES)
            sinais = [ev for ev in sessao.telemetria_conexao() if ev["evento"] == "sinal_enviado"]
            self.assertEqual([(ev["canal"], ev["instante_monotonico_ms"]) for ev in sinais],
                             [("char", 101000), ("char", 106000), ("char", 111000), ("char", 116000)])
            for sequencia in range(4):
                self.assertEqual(ler_exato(srv_char, 18), struct.pack("<HH4xQH", 2, sequencia, 0, 1))
            self.assertLessEqual(agora, 120.0)
            self.assertTrue(all(c.args[0] <= 0.05 for c in lobby.sock.settimeout.call_args_list))

    def test_erro_game_secundario_nao_mascara_resposta_do_char(self):
        cli_char, srv_char = socket.socketpair()
        cli_game, srv_game = socket.socketpair()
        with cli_char, srv_char, cli_game, srv_game:
            sessao, lobby = sessao_com_socket(cli_char, canal="char")
            mapa = ligar_socket(sessao, "game", cli_game)
            mapa.proximo_alive = time.monotonic() - 1
            erro = ConnectionResetError(errno.ECONNRESET, "secundario")
            mapa.sock.sendall.side_effect = erro
            srv_char.sendall(struct.pack("<HH4xQH", 2, 0, 0, dbo.CU_CHARACTER_EXIT_RES))

            self.assertEqual(sessao.aguardar(dbo.CU_CHARACTER_EXIT_RES, canal="char").opcode,
                             dbo.CU_CHARACTER_EXIT_RES)
            lobby.sock.close.assert_not_called()
            mapa.sock.close.assert_not_called()
            mapa.sock.sendall.assert_called_once()
            registro = sessao.telemetria_conexao()[-1]
            self.assertEqual((registro["canal"], registro["evento"], registro["operacao"]),
                             ("game", "falha", "enviar"))
            with self.assertRaises(ConnectionResetError) as falha:
                sessao.enviar(dbo.UG_ENTER_WORLD)
            self.assertIs(falha.exception, erro)

    def test_falha_do_char_preserva_intervalo_medido_e_remove_dados_sensiveis(self):
        cliente, servidor = socket.socketpair()
        with cliente, servidor:
            sessao, fio = sessao_com_socket(cliente, canal="char")
            origem = time.monotonic() - 6
            fio._inicio = origem
            fio.proximo_alive = origem
            with patch.object(dbo.time, "monotonic", side_effect=[origem + 0.025, origem + 5.4]):
                fio._manter_vivo(origem, 0.5)
                fio._manter_vivo(origem + 5.3, 0.5)
            servidor.sendall(struct.pack("<HH4xQH", 2, 0, 0, dbo.CU_LOGIN_RES))
            sessao.receber(canal="char")

            falha = ConnectionResetError(errno.ECONNRESET, "SENTINELA PRIVADA")
            fio.sock.recv.side_effect = falha
            with self.assertRaises(ConnectionResetError):
                sessao.receber(canal="char")
            eventos = sessao.telemetria_conexao()
            self.assertEqual(eventos[-1]["canal"], "char")
            self.assertEqual(eventos[-1]["operacao"], "receber")
            self.assertEqual(eventos[-1]["erro"], "ConnectionResetError")
            self.assertEqual(eventos[-1]["errno"], errno.ECONNRESET)
            self.assertEqual(eventos[-1]["intervalo_sinal_ms"], 5375)
            self.assertGreaterEqual(eventos[-1]["desde_sinal_ms"], 600)
            self.assertGreaterEqual(eventos[-1]["desde_leitura_ms"], 0)
            self.assertNotIn("SENTINELA", repr(eventos))

    def test_observador_lento_ou_com_falha_nao_segura_sessao(self):
        iniciou = Event()
        liberar = Event()
        falhou = Event()

        def observar(evento):
            if evento["evento"] == "conectado":
                iniciou.set()
                liberar.wait(3)
                raise RuntimeError("falha deliberada do log")
            if evento["evento"] == "fechado":
                falhou.set()

        cliente, servidor = socket.socketpair()
        with cliente, servidor:
            servidor.settimeout(0.5)
            sessao, _ = sessao_com_socket(cliente, observador_conexao=observar)
            try:
                self.assertTrue(iniciou.wait(1))
                sessao.enviar(dbo.UG_ENTER_WORLD)
                self.assertEqual(ler_exato(servidor, 18),
                                 struct.pack("<HH4xQH", 2, 0, 0, dbo.UG_ENTER_WORLD))
                sessao.fechar()
                self.assertEqual(sessao.telemetria_conexao()[-1]["evento"], "fechado")
                self.assertFalse(falhou.is_set())
            finally:
                liberar.set()
            self.assertTrue(falhou.wait(1))

    def test_perfil_pendente_ou_de_outra_conta_recusa_selecao(self):
        ficha = dbo.Personagem(900021, "AgenteTeste", 1, 0, 0, 1, 1, (0.0, 0.0, 0.0), False, False, False)
        for resposta in (quadro_perfil(88, ficha.id, 1), quadro_perfil(77, ficha.id, 5)):
            sessao = dbo.SessaoDBO(("127.0.0.1", 20200))
            sessao._conta = 77
            sessao._lista = (ficha,)
            sessao.canais = (dbo.Canal(0, 1, 20),)
            with patch.object(sessao, "aguardar", return_value=resposta), patch.object(sessao, "enviar") as enviar:
                with self.assertRaises(dbo.ErroSessao):
                    sessao.entrar(ficha.nome)
                enviar.assert_not_called()

    def test_confirma_apenas_ficha_nativa_solicitada(self):
        ficha = dbo.Personagem(900021, "AgenteTeste", 1, 0, 0, 1, 1, (0.0, 0.0, 0.0), False, False, False)
        sessao = dbo.SessaoDBO(("127.0.0.1", 20200))
        sessao._conta = 77
        respostas = [quadro_perfil(77, 900001, 0), quadro_perfil(77, ficha.id, 1)]
        with patch.object(sessao, "aguardar", side_effect=respostas) as aguardar:
            sessao._confirmar_dbo(ficha)
            self.assertEqual(aguardar.call_count, 2)
        self.assertEqual(sessao._perfis[ficha.id], 1)

    def test_recusa_endpoint_externo(self):
        with self.assertRaises(dbo.ErroSessao):
            dbo.SessaoDBO(("192.0.2.1", 20200))

    def test_entrada_apos_criacao_exige_nova_sessao(self):
        sessao = dbo.SessaoDBO(("127.0.0.1", 20200))
        sessao._tentou_criar = True
        with patch.object(sessao, "listar_personagens") as listar:
            with self.assertRaisesRegex(dbo.ErroSessao, "nova sessão"):
                sessao.entrar("AgenteTeste2")
            listar.assert_not_called()

    def test_lista_vazia_tambem_e_reutilizada(self):
        sessao = dbo.SessaoDBO(("127.0.0.1", 20200))
        sessao._conta = 77
        respostas = [dbo.Quadro(dbo.CU_CHARACTER_LOAD_RES, bytes(7)),
                     dbo.Quadro(dbo.CU_CHARACTER_INFO, bytes(65)),
                     dbo.Quadro(dbo.CU_SERVER_CHANNEL_INFO, bytes(1))]
        with patch.object(sessao, "_escolher_farm", return_value=0), \
                patch.object(sessao, "enviar") as enviar, \
                patch.object(sessao, "aguardar", side_effect=respostas), \
                patch.object(dbo, "_sucesso"):
            self.assertEqual(sessao.listar_personagens(), ())
            self.assertEqual(sessao.listar_personagens(), ())
            enviar.assert_called_once()

    def test_leitura_incompleta_nao_reenvia_pedido_no_mesmo_lobby(self):
        sessao = dbo.SessaoDBO(("127.0.0.1", 20200))
        sessao._conta = 77
        with patch.object(sessao, "_escolher_farm", return_value=0), \
                patch.object(sessao, "enviar") as enviar, \
                patch.object(sessao, "aguardar", side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                sessao.listar_personagens()
            with self.assertRaisesRegex(dbo.ErroSessao, "nova sessão"):
                sessao.listar_personagens()
            enviar.assert_called_once()


if __name__ == "__main__":
    unittest.main()
