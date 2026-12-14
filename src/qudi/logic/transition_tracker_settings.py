"""Persistent OPX setup settings owned by TransitionTracker (no hardware imports)."""
import copy
import json
import math
import os
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace


OPTICAL_REFERENCE_LEAD_NS = 320


@dataclass(frozen=True)
class Setting:
    default: object
    unit: str = ""
    minimum: float = 0
    maximum: float = 2_147_483_647
    step: int = 0
    choices: tuple = ()
    description: str = ""


def ns(value, minimum=20, step=4):
    return Setting(value, "ns", minimum, step=step)


def power(value):
    return Setting(float(value), "nW")


# Setting name -> OPX element and digital input. Delays use physical ns,
# independently of the 4 ns clock used for QUA pulse durations.
DIGITAL_DELAY_CHANNELS = {
    "gate_trigger": ("Gate_Trigger", "trigger"),
    "memory_trigger": ("Memory_Trigger", "trigger"),
    "laser_620_det_marker": ("Laser_620_det", "marker"),
    "laser_620_marker": ("Laser_620", "marker"),
    "laser_520_aom": ("Laser_520", "AOM"),
    "laser_520_laser": ("Laser_520", "Laser"),
    "laser_450_laser": ("Laser_450", "Laser"),
    "laser_620_pi_ppg": ("Laser_620_pi", "ppg"),
    "laser_620_pi_aom": ("Laser_620_pi", "AOM_620_pi"),
}


# These are migration seeds, not another runtime source of settings. Values
# from setup_parameters.json take precedence on every subsequent activation.
SCHEMA = {
    "general": {
        "override_operation_powers": Setting(True, description=(
            "Use general A1/B2 powers for CRC, CSR, SSR, electron initialization and PLE refocus. "
            "Stored group values are retained. Repump and optical-pi powers are separate.")),
        "laser_power_A1": power(25), "laser_power_B2": power(25),
        "pause_after_power": ns(1000), "tt_trigger_length": ns(20),
    },
    "measurement": {
        "analyze_type": Setting("average", choices=("average", "standard", "consecutive")),
        "consecutive_valid_result_numbers": Setting([0], description="Valid result numbers for consecutive analysis, e.g. [0] or [0, 1]."),
        "average_results": Setting(False, description="Average the analyzed result channels together."),
        "save_smartly": Setting(False, description="Store only nonzero trace entries when efficient trace storage is disabled."),
        "no_trace": Setting(False, description="Omit raw traces when both efficient and nonzero-only trace storage are disabled."),
        "save_trace_efficient": Setting(True, description="Write raw traces to separate compressed files instead of keeping them in the live data table."),
    },
    "digital_delays": {
        "gate_trigger": ns(826, minimum=0, step=0),
        "memory_trigger": ns(826, minimum=0, step=0),
        "laser_620_det_marker": ns(348, minimum=0, step=0),
        "laser_620_marker": ns(250, minimum=0, step=0),
        "laser_520_aom": ns(335, minimum=0, step=0),
        "laser_520_laser": ns(335, minimum=0, step=0),
        "laser_450_laser": ns(680, minimum=0, step=0),
        "laser_620_pi_ppg": ns(570, minimum=0, step=0),
        "laser_620_pi_aom": ns(0, minimum=0, step=0),
    },
    "smiq": {
        "frequency_ghz": Setting(4.0, "GHz", 0.000001, 100),
        "power_dbm": Setting(-14.0, "dBm", -150, 30),
        "frequency_tolerance_hz": Setting(1.0, "Hz"),
        "power_tolerance_dbm": Setting(0.01, "dBm"),
    },
    "electron": {
        "IQ_freq": Setting(221_100_000, "Hz", 1, 500_000_000),
        "electron_rabi_period": ns(208, minimum=80, step=16),
        "electron_pi_duration": ns(104),
        "electron_pi_half_duration": ns(52),
        "electron_pi_opx_amp": Setting(100.0, "%", 0.000001, 100),
        "electron_pi_half_opx_amp": Setting(100.0, "%", 0.000001, 100),
        "electron_rabi_opx_amp": Setting(100.0, "%", 0.000001, 100),
    },
    "crc": {
        "laser_power_A1": power(25), "laser_power_B2": power(25),
        "repump_laser": Setting("Laser_520", choices=("Laser_520", "Laser_450"),
                                description="Laser used for CRC repumping below threshold_repump."),
        "laser_power_repump": power(100_000),
        "laser_power_repump_450": Setting(0.0, "nW", description="450 nm CRC repump power. Set the desired power before selecting Laser_450."),
        "probe_len": ns(200_000), "repump_len": ns(100_000),
        "threshold": Setting(7, "counts"), "threshold_repump": Setting(2, "counts"),
        "wait_before_repump": ns(200), "wait_after_repump": ns(200),
        "max_attempts": Setting(1000, "", 1),
        "SPCM_channel": Setting("SPCM1", choices=("SPCM1", "SPCM2")),
    },
    "csr": {
        "duration": ns(200_000), "laser_power_A1": power(25),
        "laser_power_B2": power(25),
        "csr_threshold": Setting(7, "counts", description="CSR postselection threshold used when Use CRC threshold is unchecked."),
        "use_crc_threshold": Setting(False, description="Use crc.threshold for CSR postselection; retain the independent CSR value."),
    },
    "ssr": {
        "threshold": Setting(1, "counts", description="Final SSR readout analysis threshold."),
        "init_threshold": Setting(1, "counts", description="Postselection threshold for the SSR check after electron initialization."),
        "state": Setting("e1", choices=("e1", "e2")),
        "duration": ns(400_000), "laser_power_A1": power(25), "laser_power_B2": power(25),
    },
    "electron_init": {
        "state": Setting("e1", choices=("e1", "e2")),
        "duration": ns(600_000), "laser_power_A1": power(25), "laser_power_B2": power(25),
    },
    "ple_refocus": {
        "do_ple_refocus_A1": Setting(True),
        "lock_laser_to_wavemeter": Setting(True),
        "ple_refocus_interval": Setting(120, "s"),
        "use_gui_powers": Setting(False), "do_green_repump": Setting(True),
        "laser_power_A1": power(25), "laser_power_B2": power(25),
        "laser_power_repump": power(10_000),
    },
    "confocal_refocus": {
        "do_confocal_refocus_red": Setting(False),
        "do_confocal_refocus_green": Setting(False),
        "confocal_refocus_interval": Setting(600, "s"),
    },
    "optical_pi_pulse": {
        # Retain the public helper's historical spelling and effective defaults.
        "couting_duration": ns(16, minimum=4),
        "laser_power": power(50),
        "pulse_duration": Setting(50, "ns", 20, description=(
            "Base duration of the continuous AOM gate, rounded down to the 4 ns clock. Also sets the minimum collection window.")),
        "pulse_shape_ppg": Setting("gaussian", choices=("gaussian", "square", "two_gaussians"),
            description="Short optical waveform generated by the PPG; shared by calibrations and measurements."),
        "pulse_width_ppg": Setting(1.0, "ns", .2, 100,
            description="PPG waveform width: Gaussian FWHM or square duration, on the PPG 0.2 ns sample grid."),
        "pulse_delay_ppg": Setting(0.0, "ns", 0, 100,
            description="PPG waveform delay within its waveform buffer; separate from OPX digital TTL delays."),
        "pulse_spacing_ppg": Setting(56.0, "ns", .2, 100,
            description="Start-to-start (peak-to-peak) separation of two equal-width Gaussians in one PPG waveform. Only used for two_gaussians."),
        "split_aom_gates": Setting(False, description="Open a separate AOM gate for each Gaussian in the optical calibration and self-HOM."),
        "aom_gate_1_delay_ns": Setting(-12, "ns", 16 - OPTICAL_REFERENCE_LEAD_NS, step=4,
            description="Start of the first AOM gate relative to the first Gaussian center. Negative values open earlier."),
        "aom_gate_1_duration_ns": ns(16, minimum=16),
        "aom_gate_2_delay_ns": Setting(-12, "ns", 16 - OPTICAL_REFERENCE_LEAD_NS, step=4,
            description="Start of the second AOM gate relative to the second Gaussian center. Negative values open earlier."),
        "aom_gate_2_duration_ns": ns(16, minimum=16),
        "pi_power_percent": Setting(100.0, "%", 50, 100, description=(
            "Fraction of the fitted sqrt-power half-period; applied before squaring to nW.")),
    },
}


def optical_aom_gates(optical, *, spacing_ns=None, continuous_spacing_ns=None, split=True):
    """Return (start, length) pairs in ns relative to the PPG before digital offsets."""
    spacing = optical.pulse_spacing_ppg if spacing_ns is None else spacing_ns
    if not split or optical.pulse_shape_ppg != 'two_gaussians' or not getattr(optical, 'split_aom_gates', False):
        extension = continuous_spacing_ns if continuous_spacing_ns is not None else spacing
        duration = 4 * int(optical.pulse_duration / 4)
        if optical.pulse_shape_ppg == 'two_gaussians':
            duration += 4 * math.ceil(extension / 4)
        return ((0, duration),)

    # The PPG waveform places its Gaussian center three sigma after its delay.
    center = optical.pulse_delay_ppg + 3 * optical.pulse_width_ppg / (2 * math.sqrt(2 * math.log(2)))
    first = 4 * math.floor((center + optical.aom_gate_1_delay_ns) / 4 + .5)
    second = 4 * math.floor((center + spacing + optical.aom_gate_2_delay_ns) / 4 + .5)
    first_duration = optical.aom_gate_1_duration_ns
    second_duration = optical.aom_gate_2_duration_ns
    if OPTICAL_REFERENCE_LEAD_NS + first < 16:
        raise ValueError('The first AOM gate must start at least 16 ns after the reference lead begins.')
    if second - (first + first_duration) < 16:
        raise ValueError('The split AOM gates need at least 16 ns of off time. Adjust their delays, lengths or PPG spacing.')
    return ((first, first_duration), (second, second_duration))


def validate(group, name, value):
    spec = SCHEMA[group][name]
    label = f"{group}.{name}"
    if spec.choices:
        if value not in spec.choices:
            raise ValueError(f"{label}: choose one of {spec.choices}")
    elif isinstance(spec.default, bool):
        if type(value) is not bool:
            raise ValueError(f"{label}: expected a boolean")
    elif isinstance(spec.default, list):
        if not isinstance(value, list) or any(type(item) is not int or item < 0 for item in value):
            raise ValueError(f"{label}: expected a list of nonnegative integers, e.g. [0, 1]")
        value = list(value)
    else:
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValueError(f"{label}: expected a finite number")
        if not spec.minimum <= value <= spec.maximum:
            raise ValueError(f"{label}: must be between {spec.minimum} and {spec.maximum} {spec.unit}")
        if isinstance(spec.default, int):
            if value != int(value):
                raise ValueError(f"{label}: expected an integer")
            value = int(value)
        if spec.step and value % spec.step:
            raise ValueError(f"{label}: must be a multiple of {spec.step} {spec.unit}")
        if group == 'optical_pi_pulse' and name in ('pulse_width_ppg', 'pulse_delay_ppg', 'pulse_spacing_ppg'):
            if not math.isclose(value/.2, round(value/.2), rel_tol=0, abs_tol=1e-8):
                raise ValueError(f'{label}: use the PPG 0.2 ns sample grid')
    return value


class ParameterValues(SimpleNamespace):
    def update(self, **overrides):
        """Allow scan keys/QUA values only as explicit call-local overrides."""
        for name, value in overrides.items():
            if name not in vars(self):
                raise KeyError(name)
            if value is not None:
                setattr(self, name, value)
        return self


class SetupSnapshot:
    """Detached snapshot; group access returns copies, never mutable live state."""
    def __init__(self, values):
        self._values = copy.deepcopy(values)

    def __getattr__(self, group):
        if group not in self._values:
            raise AttributeError(group)
        values = copy.deepcopy(self._values[group])
        if group == "csr" and values.get("use_crc_threshold", False):
            values["csr_threshold"] = self._values["crc"]["threshold"]
        general = self._values["general"]
        if group != "general" and general.get("override_operation_powers", True):
            for name in ("laser_power_A1", "laser_power_B2"):
                if name in values:
                    values[name] = general[name]
        return ParameterValues(**values)

    def to_dict(self):
        return copy.deepcopy(self._values)

    def save(self, path):
        atomic_json(path, {"version": 1, "parameters": self.to_dict()})


def atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=path.name + ".", suffix=".tmp", delete=False) as stream:
            temporary = stream.name
            json.dump(payload, stream, indent=2, ensure_ascii=False, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)


class SetupParameterStore:
    def __init__(self, path, initial_frequency_mhz=221.1):
        self.path = Path(path)
        self._lock = threading.RLock()
        self._values = {g: {k: copy.deepcopy(s.default) for k, s in fields.items()} for g, fields in SCHEMA.items()}
        self._values["electron"]["IQ_freq"] = validate("electron", "IQ_freq", round(initial_frequency_mhz * 1e6))
        if self.path.exists():
            with self.path.open(encoding="utf-8") as stream:
                document = json.load(stream)
            if document.get("version") != 1:
                raise ValueError(f"Unsupported setup parameter version in {self.path}")
            self._values = self._merged(document["parameters"])
            electron=document["parameters"].get("electron",{})
            migrated=False
            for name,divisor in (("electron_pi_duration",2),("electron_pi_half_duration",4)):
                if name not in electron:
                    period=self._values['electron']['electron_rabi_period']
                    self._values['electron'][name]=validate('electron',name,int(period/divisor/4)*4)
                    migrated=True
            for name in ('electron_pi_opx_amp','electron_pi_half_opx_amp'):
                if name not in electron:
                    self._values['electron'][name]=self._values['electron']['electron_rabi_opx_amp']
                    migrated=True
            if migrated:self.snapshot().save(self.path)
        else:
            self.snapshot().save(self.path)

    def _merged(self, changes):
        result = copy.deepcopy(self._values)
        for group, fields in changes.items():
            if group not in SCHEMA:
                raise ValueError(f"Unknown setup parameter group: {group}")
            for name, value in fields.items():
                if name not in SCHEMA[group]:
                    raise ValueError(f"Unknown setup parameter: {group}.{name}")
                result[group][name] = validate(group, name, value)
        optical = result['optical_pi_pulse']
        extent = optical['pulse_width_ppg']
        if optical['pulse_shape_ppg'] in ('gaussian', 'two_gaussians'):
            extent *= 6/(2*math.sqrt(2*math.log(2)))
        if optical['pulse_shape_ppg'] == 'two_gaussians':
            extent += optical['pulse_spacing_ppg']
        if optical['pulse_delay_ppg']+extent > 102.4:
            raise ValueError('PPG optical waveform plus its delay must fit in the 102.4 ns buffer')
        optical_aom_gates(SimpleNamespace(**optical))
        return result

    def snapshot(self):
        with self._lock:
            return SetupSnapshot(self._values)

    def update(self, changes):
        with self._lock:
            values = self._merged(changes)
            SetupSnapshot(values).save(self.path)
            self._values = values
            return self.snapshot()
