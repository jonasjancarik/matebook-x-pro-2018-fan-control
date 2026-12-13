import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch
import acpi_debugger as transport
import mbxp_fan as fan


class DebuggerProtocolChecks(unittest.TestCase):
    def test_daemon_reuses_reader_and_reconnects_after_failed_read(self):
        with patch.object(transport.os, 'open', side_effect=[71, 72]) as opened, \
                patch.object(transport.os, 'close') as closed, \
                patch.object(transport, '_send'), patch.object(transport.time, 'sleep'), \
                patch.object(transport, '_reply', side_effect=['sync', 'one', 'two', TimeoutError(), 'sync', 'three']):
            with transport.persistent():
                for expected in ['one', 'two', 'three']:
                    self.assertEqual(transport.evaluate('evaluate test', read_only=True), expected)
                self.assertEqual(opened.call_count, 2)
                closed.assert_called_once_with(71)
            self.assertEqual(closed.call_count, 2)
            closed.assert_called_with(72)

    def test_daemon_discards_failed_write_session_before_recovery(self):
        with patch.object(transport.os, 'open', side_effect=[71, 72]), \
                patch.object(transport.os, 'close'), patch.object(transport, '_send') as send, \
                patch.object(transport, '_reply', side_effect=['sync', TimeoutError(), 'sync', 'ok']):
            with transport.persistent():
                with self.assertRaises(transport.DebuggerError):
                    transport.evaluate('evaluate write')
                self.assertEqual(transport.evaluate('evaluate restore'), 'ok')
            self.assertEqual([x.args[1] for x in send.call_args_list].count(b'evaluate write\n'), 1)

    def test_fragmented_startup_prompt_cannot_finish_the_command(self):
        client, server = socket.socketpair()
        fd = client.detach()
        commands, errors = [], []
        method = r'\_SB.PCI0.LPCB.EC0.RRAM'
        def line():
            value = b''
            while not value.endswith(b'\n'):
                value += server.recv(1024)
            commands.append(value)
        def kernel():
            try:
                server.settimeout(2)
                line()
                for chunk in [b'\n- ', b'Evalu', b'ating \\_REV\n [Integer] = 2\n', b'\n- ']:
                    server.sendall(chunk)
                    time.sleep(0.001)
                line()
                server.sendall(('Evaluating ' + method + '\n [Integer] = 0000000000000080\n\n- ').encode())
            except Exception as exc:
                errors.append(exc)
            finally:
                server.close()
        thread = threading.Thread(target=kernel, daemon=True)
        thread.start()
        with patch.object(transport.os, 'open', return_value=fd):
            output = transport.evaluate('evaluate ' + method + ' 0x3E8', read_only=True)
        thread.join(3)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        self.assertEqual(commands, [b'evaluate \\_REV\n', ('evaluate ' + method + ' 0x3E8\n').encode()])
        self.assertIn('0000000000000080', output)
        self.assertNotIn('[Integer] = 2', output)

    def test_zero_read_during_startup_is_not_eof(self):
        chunks = [b'', b'\n- ', b'Evaluating \\_REV\n', b' [Integer] = 2\n\n- ']
        with patch.object(transport.select, 'select', return_value=([7], [], [])), patch.object(transport.os, 'read', side_effect=chunks), patch.object(transport.time, 'sleep'):
            self.assertIn('[Integer] = 2', transport._reply(7, b'Evaluating \\_REV\n', 1))

    def test_incomplete_response_has_a_deadline(self):
        with patch.object(transport.time, 'monotonic', side_effect=[0, 5]):
            with self.assertRaises(TimeoutError):
                transport._reply(7, b'Evaluating', 1)

    def test_ambiguous_write_is_not_replayed(self):
        with patch.object(transport, '_evaluate', side_effect=transport.DebuggerError('timeout', command_started=True)) as run:
            with self.assertRaises(transport.DebuggerError):
                transport.evaluate('evaluate test')
            self.assertEqual(run.call_count, 1)

    def test_read_and_precommand_failure_can_retry(self):
        for read_only, started in [(True, True), (False, False)]:
            with patch.object(transport, '_evaluate', side_effect=[transport.DebuggerError('timeout', command_started=started), 'result']) as run, patch.object(transport.time, 'sleep'):
                self.assertEqual(transport.evaluate('evaluate test', read_only=read_only), 'result')
                self.assertEqual(run.call_count, 2)

    def test_ec_arguments_are_hex_and_write_is_not_marked_read_only(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(fan, 'ROOT', Path(directory)), patch.object(transport, 'evaluate', return_value='[Integer] = 0000000000000080') as run:
                self.assertEqual(fan.read(0x03e8), 128)
                run.assert_called_once_with(r'evaluate \_SB.PCI0.LPCB.EC0.RRAM 0x3E8', read_only=True)
            with patch.object(fan, 'ROOT', Path(directory)), patch.object(transport, 'evaluate', return_value='[Integer] = 0000000000000001') as run:
                fan.write(0x052e, 12)
                run.assert_called_once_with(r'evaluate \_SB.PCI0.LPCB.EC0.WRAM 0x52E 0xC', read_only=False)


if __name__ == '__main__':
    unittest.main()
