import json
import tempfile
import unittest
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch
import mbxp_fan_quiet as profile

class QuietProfileChecks(unittest.TestCase):
    def test_untested_hardware_needs_an_explicit_opt_in(self):
        with tempfile.TemporaryDirectory() as directory:
            approval = Path(directory) / 'approval.json'
            with patch.object(profile.fan, 'HARDWARE_APPROVAL', approval), patch('sys.stderr'):
                profile.fan.check_hardware('MACH-WX9', '1.37')
                with self.assertRaisesRegex(RuntimeError, '--allow-untested-hardware'):
                    profile.fan.check_hardware('OTHER', '2.0')
                profile.fan.check_hardware('OTHER', '2.0', allow_untested=True)
                self.assertFalse(approval.exists())
                approval.write_text(json.dumps({'model':'OTHER', 'bios':'2.0'}))
                profile.fan.check_hardware('OTHER', '2.0')
                with self.assertRaises(RuntimeError):
                    profile.fan.check_hardware('OTHER', '2.1')
                with self.assertRaises(RuntimeError):
                    profile.fan.check_hardware('DIFFERENT', '2.0')

    def test_busy_debugger_retries_without_losing_hex_arguments(self):
        with tempfile.TemporaryDirectory() as directory:
            replies=[SimpleNamespace(returncode=1,stdout='',stderr='open: Device or resource busy'),SimpleNamespace(returncode=0,stdout='[Integer] = 0000000000000080',stderr='')]
            with patch.object(profile.fan,'ROOT',Path(directory)), patch.object(profile.fan.subprocess,'run',side_effect=replies) as run, patch.object(profile.fan.time,'sleep'):
                self.assertEqual(profile.fan.acpi('RRAM',0x03e8),128)
                self.assertEqual(run.call_count,2)
                self.assertIn('0x3E8',run.call_args.args[0][-1])

    def test_non_busy_write_error_is_not_repeated(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.object(profile.fan,'ROOT',Path(directory)), patch.object(profile.fan.subprocess,'run',return_value=SimpleNamespace(returncode=1,stdout='',stderr='other error')) as run:
                with self.assertRaisesRegex(RuntimeError,'other error'):
                    profile.fan.acpi('WRAM',0x052e,12)
                self.assertEqual(run.call_count,1)

    def test_brief_load_spike_keeps_low_speed(self):
        delay = profile.TargetDelay()
        self.assertEqual(delay.select(4200, 3000, 0), 3000)
        self.assertEqual(delay.select(4200, 3000, 9), 3000)
        self.assertEqual(delay.select(3000, 3000, 10), 3000)
        self.assertEqual(delay.select(4200, 3000, 11), 3000)
        self.assertEqual(delay.select(4200, 3000, 21), 4200)
        self.assertEqual(delay.select(3000, 4200, 22), 4200)
        self.assertEqual(delay.select(3000, 4200, 42), 3000)
        self.assertEqual(delay.select(5000, 3000, 43, urgent=True), 5000)

    def test_empty_read_retries_but_ambiguous_write_does_not(self):
        with tempfile.TemporaryDirectory() as directory:
            blank = SimpleNamespace(returncode=0, stdout='', stderr='')
            good = SimpleNamespace(returncode=0, stdout='[Integer] = 0000000000000080', stderr='')
            with patch.object(profile.fan, 'ROOT', Path(directory)), patch.object(profile.fan.subprocess, 'run', side_effect=[blank, good]) as run, patch.object(profile.fan.time, 'sleep'):
                self.assertEqual(profile.fan.read(0x03e8), 128)
                self.assertEqual(run.call_count, 2)
            with patch.object(profile.fan, 'ROOT', Path(directory)), patch.object(profile.fan.subprocess, 'run', return_value=blank) as run:
                with self.assertRaisesRegex(RuntimeError, 'no response'):
                    profile.fan.write(0x052e, 12)
                self.assertEqual(run.call_count, 1)

    def test_restore_survives_optional_telemetry_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            state = {'id':'test', 'flags':128, 'manual_hi':0, 'manual_lo':0, 'timer':'test-timer'}
            with patch.object(profile.fan,'ROOT',Path(directory)), patch.object(profile.fan,'load_state',return_value=state), patch.object(profile.fan,'save_state') as save, patch.object(profile.fan,'write'), patch.object(profile.fan,'read',return_value=128), patch.object(profile.fan,'word',side_effect=RuntimeError('telemetry failure')), patch.object(profile.fan.time,'sleep'), patch.object(profile.fan,'log'), patch.object(profile.fan.subprocess,'run'):
                profile.fan.restore('test')
                self.assertTrue(save.call_args.args[0]['restored'])

    def test_hot_board_raises_speed_even_with_cool_cpu(self):
        self.assertEqual(profile.target_for(55, 63), 5000)
        self.assertEqual(profile.target_for(55, 61), 4200)
        self.assertEqual(profile.target_for(55, 58), 3500)
        self.assertEqual(profile.target_for(55, 50), 3000)

    def test_higher_cpu_load_raises_speed(self):
        self.assertEqual(profile.target_for(72, 50), 3500)
        self.assertEqual(profile.target_for(76, 50), 4200)
        self.assertEqual(profile.target_for(79, 50), 5000)

    def test_cleanup_only_restores_owned_permanent_control(self):
        for state in [None, {'kind':'timed','restored':False}, {'kind':'permanent','restored':True}]:
            with patch.object(profile.fan, 'load_state', return_value=state), patch.object(profile.fan, 'restore') as restore:
                profile.restore_active()
                restore.assert_not_called()
        with patch.object(profile.fan, 'load_state', return_value={'id':'test','kind':'permanent','restored':False}), patch.object(profile.fan, 'restore') as restore:
            profile.restore_active('test cleanup')
            restore.assert_called_once_with('test','test cleanup')

    def test_missing_sensor_exits_through_restore(self):
        with patch.object(profile.fan,'check_machine'), patch.object(profile,'restore_active') as restore, patch.object(profile,'notify'), patch.object(profile,'live'), patch.object(profile.fan,'snapshot',side_effect=RuntimeError('sensor missing')), patch.object(profile.signal,'signal'):
            with self.assertRaisesRegex(RuntimeError,'sensor missing'):
                profile.run()
            self.assertEqual(restore.call_count,2)
            self.assertEqual(restore.call_args.args,())

if __name__=='__main__':unittest.main()
