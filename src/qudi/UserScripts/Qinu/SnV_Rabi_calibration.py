"""Sweep pulse duration at fixed OPX amplitudes and calibrate e1/e2 Ω(A)."""
from qudi.logic.recording_storage import MeasurementStorage
from qudi.logic.snv_calibration_nops import SnVCalibration
from qudi.UserScripts.helpers import snippets_awg_OPX as sna

nuclear = SnVCalibration("rabi", __file__)


MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **options):
    nuclear.configure(queue, **options)
