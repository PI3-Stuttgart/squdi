import sys,unittest,os
sys.path.insert(0,'tests')
import test_optical_power_calibration as optical
import test_snv_calibration_integration as integration
import test_snv_calibration_settings as settings
suite=unittest.TestSuite([unittest.defaultTestLoader.loadTestsFromModule(optical)])
for name in ['test_tracker_run_defaults_and_delays_apply_before_thread_start','test_measurement_delay_and_refocus_editors_persist','test_calibration_start_binds_snapshot_through_real_connector','test_real_qua_helpers_use_snapshot_and_local_overrides','test_default_qua_helpers_do_not_repeat_startup_power_writes']:
 suite.addTest(integration.IntegrationTests(name))
suite.addTest(settings.SettingsTests('test_measurement_and_delay_defaults_migrate_and_persist'))
result=unittest.TextTestRunner(verbosity=1).run(suite)
sys.exit(not result.wasSuccessful())
