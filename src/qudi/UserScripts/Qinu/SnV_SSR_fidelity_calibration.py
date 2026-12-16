"""Queue-owned SSR fidelity calibration from transition-tracker settings."""
from qudi.logic.recording_storage import MeasurementStorage
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear=SnVCalibration('ssr',__file__)

MEASUREMENT_STORAGE = MeasurementStorage(trace="external")


def prepare_measurement(*, queue, **options):
    nuclear.configure(queue, **options)
