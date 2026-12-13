import json
import tempfile
import unittest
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

    def test_restore_survives_optional_telemetry_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            state = {'id':'test', 'flags':128, 'manual_hi':0, 'manual_lo':0, 'timer':'test-timer'}
            with patch.object(profile.fan,'ROOT',Path(directory)), patch.object(profile.fan,'load_state',return_value=state), patch.object(profile.fan,'save_state') as save, patch.object(profile.fan,'write'), patch.object(profile.fan,'read',return_value=128), patch.object(profile.fan,'word',side_effect=RuntimeError('telemetry failure')), patch.object(profile.fan.time,'sleep'), patch.object(profile.fan,'log'), patch.object(profile.fan.subprocess,'run'):
                profile.fan.restore('test')
                self.assertTrue(save.call_args.args[0]['restored'])

    def test_power_recovers_gradually_and_restores_original_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / str(i) for i in range(3)]
            initial = [0, 15000000, 44000000]
            for path, value in zip(paths, initial):
                path.write_text(str(value))
            with patch.object(profile, 'LIMITS', paths), patch.object(profile, 'POWER_STATE', Path(directory) / 'power.json'), patch.object(profile.fan, 'log'):
                controller = profile.PowerProfile()
                self.assertEqual(controller.update(61, 55, 0), [5, 6])
                self.assertEqual(controller.update(61, 55, 30), [6, 7])
                controller.update(61, 55, 31)
                self.assertEqual(controller.update(61, 55, 61), [8, 10])
                self.assertEqual(controller.update(61, 61, 62), [5, 6])
                profile.restore_power()
                self.assertEqual(profile.power_values(), initial)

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

    @patch.object(profile, 'ADAPTIVE', False)
    @patch.object(profile, 'restore_power')
    def test_missing_sensor_exits_through_restore(self, restore_power):
        with patch.object(profile.fan,'check_machine'), patch.object(profile,'restore_active') as restore, patch.object(profile,'notify'), patch.object(profile,'live'), patch.object(profile.fan,'snapshot',side_effect=RuntimeError('sensor missing')), patch.object(profile.signal,'signal'):
            with self.assertRaisesRegex(RuntimeError,'sensor missing'):
                profile.run()
            self.assertEqual(restore.call_count,2)
            self.assertEqual(restore_power.call_count, 2)
            self.assertEqual(restore.call_args.args,())

if __name__=='__main__':unittest.main()
