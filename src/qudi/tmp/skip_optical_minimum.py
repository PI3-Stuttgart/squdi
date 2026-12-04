from pathlib import Path
p=Path('logic/snv_calibration_nops.py');s=p.read_text(encoding='utf-8');needle='''        tolerance = max(1e-6, limits[1]*1e-9)
''';replacement='''        skipped_first = bool(options.get("use_calibrated_limits", False))
        if skipped_first:
            powers = powers[1:]  # Avoid the sometimes unreliable calibrated minimum.
        if len(powers) < 12:
            raise ValueError("Use at least 11 intermediate points when skipping the calibrated minimum.")
        tolerance = max(1e-6, limits[1]*1e-9)
''';assert needle in s;s=s.replace(needle,replacement,1)
s=s.replace('calibrated_limits_nw=limits, pulse_shape_ppg="gaussian"','calibrated_limits_nw=limits, skipped_calibrated_minimum=skipped_first, pulse_shape_ppg="gaussian"',1);p.write_text(s,encoding='utf-8')
p=Path('gui/queue/snv_calibration.py');s=p.read_text(encoding='utf-8').replace('Use the loaded Laser_620_pi power calibration at run start.','Use the loaded Laser_620_pi power calibration at run start; skip its first power point.')
s=s.replace('    def toggle_limits(self, checked):\n        for key', '    def toggle_limits(self, checked):\n        self.controls["intermediate_points"].setMinimum(11 if checked else 10)\n        for key',1)
s=s.replace('            powers = optical_power_axis(start, stop, options["intermediate_points"], options["spacing"])','''            powers = optical_power_axis(start, stop, options["intermediate_points"], options["spacing"])
            if self.use_limits.isChecked():
                powers = powers[1:]
            if len(powers) < 12:
                raise ValueError("Need at least 12 acquired power settings for the fit.")''',1);p.write_text(s,encoding='utf-8')
p=Path('tests/test_optical_power_calibration.py');s=p.read_text(encoding='utf-8').replace('self.assertEqual(nuclear.expected_rows,100)','self.assertEqual(nuclear.expected_rows,98)\n        self.assertTrue(json.loads(nuclear.file_notes)["skipped_calibrated_minimum"])',1)
s=s.replace("power.assert_any_call('Laser_620_pi',100.)","power.assert_any_call('Laser_620_pi',float(optical_power_axis(100,25000)[1]))",1)
s=s.replace('        powers=optical_power_axis(100,25000)\n        data=', '        powers=optical_power_axis(100,25000)[1:]\n        data=',1)
s=s.replace("        # Out-of-range manual requests are rejected before acquisition.",'''        # Manual ranges retain their starting point.
        nuclear.configure(queue,power_start_nw=100,power_stop_nw=25000,intermediate_points=48,sweeps=2)
        self.assertEqual(nuclear.expected_rows,100)
        self.assertEqual(nuclear.parameters['Laser_620_pi_power'][0],100)
        # Out-of-range manual requests are rejected before acquisition.''',1)
p.write_text(s,encoding='utf-8')
p=Path('UserScripts/Qinu/SnV_calibration.md');s=p.read_text(encoding='utf-8');s+='''
When **Use power-calibration minimum and maximum** is checked, the generated
first (minimum-power) point is omitted from acquisition and fitting. For example,
48 intermediate settings generate 50 points and acquire 49. Manual endpoint
scans retain all points. Overall progress uses the reduced acquired-point count.
''';p.write_text(s,encoding='utf-8')
