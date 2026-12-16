"""Queue-owned optical power Rabi sweep; controls supplied by its calibration tab."""
from qudi.logic.recording_storage import MeasurementStorage
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear = SnVCalibration("optical_power", __file__)

# The calibration selects the histogram policy from the queued readout mode.
MEASUREMENT_STORAGE = MeasurementStorage()


def prepare_measurement(*, queue, **options):
    nuclear.configure(queue, **options)
