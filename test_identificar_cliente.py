import struct
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from identificar_cliente import identificar, ler_configuracao


class IdentificacaoTest(unittest.TestCase):
    def test_pastas_com_executaveis_e_enderecos_distintos(self):
        with TemporaryDirectory() as temp:
            raiz = Path(temp)
            for nome, host, porta, maquina, arquitetura in (
                ("pc", "localhost", 20200, 0x8664, "x64"),
                ("alternativo", "login-vps.example", 25200, 0x14C, "x86"),
            ):
                pasta = raiz / nome
                (pasta / "pack").mkdir(parents=True)
                dos = bytearray(64)
                dos[:2] = b"MZ"
                struct.pack_into("<I", dos, 60, 64)
                (pasta / "Client.exe").write_bytes(dos + b"PE\0\0" + struct.pack("<H", maquina))
                (pasta / "ConfigOptions.xml").write_text(
                    f'<config_options><op ip="{host}" port="{porta}" ver="0.1"/></config_options>',
                    encoding="utf-8",
                )
                (pasta / "pack/tbl.pak").write_bytes(b"indice")
                (pasta / "pack/tbl0.pak").write_bytes(b"dados")
                resultado = identificar(pasta)
                self.assertEqual(resultado["configuracao"]["login_host"], host)
                self.assertEqual(resultado["configuracao"]["login_porta"], porta)
                self.assertEqual(resultado["cliente"]["arquitetura"], arquitetura)
                self.assertEqual(resultado["recursos"]["tabelas"]["volumes_encontrados"], 1)

    def test_porta_invalida_e_cfg_que_nao_e_do_jogo(self):
        with TemporaryDirectory() as temp:
            cfg = Path(temp) / "ConfigOptions.xml"
            self.assertEqual(ler_configuracao(cfg), {})
            cfg.write_text('<config_options><op ip="localhost" port="65536"/></config_options>')
            self.assertIsNone(ler_configuracao(cfg)["login_porta"])
            cfg.write_text('<outra><op ip="localhost" port="25200"/></outra>')
            self.assertEqual(ler_configuracao(cfg), {})
