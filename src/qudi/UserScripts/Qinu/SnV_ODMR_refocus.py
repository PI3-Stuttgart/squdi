"""Standalone e1/e2 ODMR refocus; also used by the NuclearOps calibration dock."""
from qudi.logic.recording_storage import MeasurementStorage
from qudi.logic.snv_calibration_nops import SnVCalibration
from qudi.UserScripts.helpers import snippets_awg_OPX as sna

nuclear = SnVCalibration("odmr", __file__)


MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **options):
    nuclear.configure(queue, **options)
