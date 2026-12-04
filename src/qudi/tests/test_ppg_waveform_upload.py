"""Check upload serialization without opening a serial connection."""
import ast
import csv
import os
from pathlib import Path
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock


class PPGUploadTests(unittest.TestCase):
    def test_crc_is_always_two_complete_bytes(self):
        path = Path(__file__).resolve().parents[1]/'hardware/picoquant/ppg512.py'
        tree = ast.parse(path.read_text(encoding='utf-8'))
        method = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == 'write_waveform')
        for checksum, suffix in [('0xf0e', '0x0f;0x0e'), ('0x2962', '0x29;0x62'),
                                 ('0x1', '0x00;0x01'), ('0x0', '0x00;0x00')]:
            with self.subTest(checksum=checksum), tempfile.TemporaryDirectory() as folder:
                Path(folder, 'waveform.txt').write_text(';'.join(['0x00']*512))
                scope = dict(csv=csv, os=os, time=time, get_chck_summ=lambda _: checksum)
                exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), scope)
                driver = SimpleNamespace(path_to_folder=folder, log=Mock(), reset=Mock(),
                    _query=Mock(side_effect=[b'SYS:DATA!\r\r\nACK\r\n', b'ACK']))
                scope['write_waveform'](driver)
                command = driver._query.call_args.args[0]
                self.assertEqual(len(command.split(';')), 514)
                self.assertTrue(command.endswith(suffix), command[-20:])
                driver.reset.assert_not_called()


if __name__ == '__main__':
    unittest.main()
