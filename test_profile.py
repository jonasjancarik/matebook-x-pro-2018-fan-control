import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import mbxp_fan_quiet as profile

class QuietProfileChecks(unittest.TestCase):
    def setUp(self):
        settings = patch.multiple(profile, ADAPTIVE=False, ADAPTIVE_TURBO=False, BALANCED=False)
        settings.start()
        self.addCleanup(settings.stop)

    @patch.object(profile, 'ADAPTIVE', True)
    def test_balanced_curve_and_legacy_cap(self):
        self.assertEqual(profile.profile_target([55], [63]), 3500)
        with patch.object(profile, 'BALANCED', True):
            for cpu, board, rpm in [(59, 57, 2700), (60, 55, 3000), (66, 55, 3500),
                                    (72, 55, 4200), (79, 55, 5000), (55, 58, 3500),
                                    (55, 61, 4200), (55, 63, 5000)]:
                self.assertEqual(profile.profile_target([cpu], [board]), rpm)
            self.assertEqual(profile.profile_target([55]*30, [50]*9+[63]), 5000)

    @patch.object(profile, 'BALANCED', True)
    @patch.object(profile, 'ADAPTIVE_TURBO', True)
    def test_balanced_limits_keep_turbo_off(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / str(i) for i in range(3)]
            original = [0, 15000000, 44000000]
            for path, value in zip(paths, original):
                path.write_text(str(value))
            with patch.object(profile, 'LIMITS', paths), patch.object(
                    profile, 'POWER_STATE', Path(directory) / 'power.json'), patch.object(profile.fan, 'log'):
                power = profile.PowerProfile()
                for now, cpu, board, limits in [(0, 55, 52, [6, 7]), (30, 55, 52, [8, 10]),
                                                 (31, 55, 52, [8, 10]), (61, 55, 52, [10, 12]),
                                                 (62, 66, 52, [8, 10]), (63, 55, 61, [6, 7])]:
                    self.assertEqual(power.update(cpu, board, now), limits)
                    self.assertEqual(profile.power_values()[0], 1)
                profile.restore_power()
                self.assertEqual(profile.power_values(), original)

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

    def test_rise_and_gradual_cooldown(self):
        delay = profile.TargetDelay()
        self.assertEqual(delay.select(4200, 3000, 0), 4200)
        self.assertEqual(delay.select(3000, 4200, 1), 4200)
        self.assertEqual(delay.select(3000, 4200, 21), 3950)
        self.assertEqual(delay.select(3000, 3950, 32), 3950)
        self.assertEqual(delay.select(3500, 3950, 33), 3700)
        self.assertEqual(delay.select(3500, 3700, 45), 3500)
        self.assertEqual(delay.select(5000, 3500, 46), 5000)
        self.assertEqual(delay.select(3000, 5000, 47), 5000)

    def test_recent_heat_and_sustained_heat(self):
        curve = profile.curve_target
        self.assertEqual(curve([55]*27 + [77]*3, [50]*10), 4200)
        self.assertEqual(curve([77]*27 + [55]*3, [50]*10), 3500)
        self.assertEqual(curve([55]*30, [50]*9 + [63]), 5000)
        self.assertEqual(curve([55]*29 + [79], [50]*10), 3000)

    def test_tracking_grace_recovery_and_missed_target(self):
        speed = profile.fan.SpeedCheck()
        for now in range(10):
            self.assertIsNone(speed.check(5000, 3000, now))
        self.assertIsNone(speed.check(5000, 4900, 10))
        for now in (11, 12):
            self.assertIsNone(speed.check(5000, 3000, now))
        self.assertIn('3000', speed.check(5000, 3000, 13))
        self.assertIsNone(speed.check(3500, 5000, 14))

    def test_sleep_restarts_only_active_profile_once(self):
        fan = profile.fan
        with tempfile.TemporaryDirectory() as directory, patch.object(
                fan, 'RESUME', Path(directory)/'resume'), patch.object(
                fan.subprocess, 'run') as active, patch.object(
                fan, 'command') as cmd, patch.object(fan, 'load_state', return_value=None):
            active.return_value.returncode = 0
            fan.prepare_sleep()
            cmd.assert_called_once_with(['systemctl', 'stop', fan.PROFILE])
            cmd.reset_mock()
            fan.resume()
            fan.resume()
            cmd.assert_called_once_with(['systemctl', '--no-block', 'start', fan.PROFILE])

    def test_sleep_ends_timed_session(self):
        fan = profile.fan
        with patch.object(fan, 'RESUME') as marker, patch.object(
                fan.subprocess, 'run') as active, patch.object(
                fan, 'command') as cmd, patch.object(fan, 'restore') as restore, patch.object(
                fan, 'load_state', return_value={'id':'abc', 'unit':'timed'}):
            active.return_value.returncode = 3
            fan.prepare_sleep()
            cmd.assert_called_once_with(['systemctl', 'stop', 'timed'])
            restore.assert_called_once_with('abc', 'system sleep')
            marker.touch.assert_not_called()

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

    def test_turbo_is_opt_in_and_only_allowed_at_the_cool_tier(self):
        for enabled, initial_flag in [(True, 0), (False, 0), (True, 1)]:
            with self.subTest(enabled=enabled, initial_flag=initial_flag), tempfile.TemporaryDirectory() as directory:
                paths = [Path(directory) / str(i) for i in range(3)]
                original = [initial_flag, 15000000, 44000000]
                for path, value in zip(paths, original):
                    path.write_text(str(value))
                with patch.object(profile, 'LIMITS', paths), patch.object(
                        profile, 'POWER_STATE', Path(directory) / 'power.json'), patch.object(
                        profile, 'ADAPTIVE_TURBO', enabled), patch.object(profile.fan, 'log'):
                    controller = profile.PowerProfile()
                    for now in (0, 30, 31):
                        controller.update(61, 55, now)
                        self.assertEqual(profile.power_values()[0], 1)
                    controller.update(61, 55, 61)
                    self.assertEqual(profile.power_values(), [initial_flag if enabled else 1, 8000000, 10000000])
                    controller.update(66, 55, 62)
                    self.assertEqual(profile.power_values(), [1, 6000000, 7000000])
                    controller.update(61, 61, 63)
                    self.assertEqual(profile.power_values(), [1, 5000000, 6000000])
                    profile.restore_power()
                    self.assertEqual(profile.power_values(), original)

    def test_rejected_cap_prevents_enabling_turbo(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / str(i) for i in range(3)]
            for path, value in zip(paths, [1, 5000000, 6000000]):
                path.write_text(str(value))
            with patch.object(profile, 'LIMITS', paths), patch.object(Path, 'write_text') as write:
                with self.assertRaisesRegex(RuntimeError, 'CPU limit'):
                    profile.apply_power([0, 8000000, 10000000])
                write.assert_called_once_with('8000000')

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
