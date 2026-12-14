from pathlib import Path
p=Path('logic/snv_calibration.py')
s=p.read_text(encoding='utf-8');s+='''

def optical_power_axis(start_nw, stop_nw, intermediate_points=48, spacing="squared"):
    """Return endpoints plus intermediate power settings; squared is uniform sqrt(P)."""
    start, stop = float(start_nw), float(stop_nw)
    count = int(intermediate_points)
    if count != intermediate_points or not 10 <= count <= 4999:
        raise ValueError("Use 10 to 4999 intermediate points (12 to 5001 total).")
    if not np.isfinite([start, stop]).all() or start < 0 or stop <= start:
        raise ValueError("Power endpoints must be finite, nonnegative and increasing.")
    if spacing == "linear":
        return np.linspace(start, stop, count + 2)
    if spacing == "squared":
        return np.linspace(np.sqrt(start), np.sqrt(stop), count + 2)**2
    raise ValueError("Power spacing must be linear or squared.")


def optical_power_limits(calibration, channel="Laser_620_pi"):
    """Read the fitted reachable power range, in nW, as used by power_to_voltage."""
    if channel not in calibration.calibrated_channels:
        raise ValueError(f"No loaded power calibration for {channel}.")
    fit = calibration.aom_configs[channel]["fit_result"]
    low, high = calibration.analog_output.constraints.channel_limits[channel]
    values = np.asarray(calibration._evaluate_fit_result(fit, np.linspace(low, high, 200)), dtype=float)
    if not np.isfinite(values).all():
        raise ValueError("Power calibration contains nonfinite values.")
    lower, upper = max(0., float(values.min())*1e9), float(values.max())*1e9
    if upper <= lower:
        raise ValueError("Power calibration has no usable range.")
    return lower, upper


def fit_optical_power_sine(power_nw, average_counts, minimum_r_squared=0.7):
    """Fit offset + A*sin(2*pi*f*sqrt(P)+phase); x units are sqrt(nW)."""
    powers = np.asarray(power_nw, dtype=float)
    if not np.isfinite(powers).all() or (powers < 0).any():
        raise ValueError("Optical powers must be finite and nonnegative.")
    # Reuse the robust frequency initialization and quality checks; cancel its ns/us scaling.
    return fit_time_sine(1000*np.sqrt(powers), average_counts, minimum_r_squared)
''';p.write_text(s,encoding='utf-8')
p=Path('logic/snv_calibration_nops.py');s=p.read_text(encoding='utf-8')
s=s.replace('fit_odmr, rabi_calibration','fit_odmr, rabi_calibration, optical_power_axis, optical_power_limits, fit_optical_power_sine')
s=s.replace('("odmr", "rabi")','("odmr", "rabi", "optical_power")',1)
s=s.replace('        if self.kind == "rabi":\n            amplitudes', '''        if self.kind == "optical_power":
            self.configure_optical(options, params, sweeps, repetitions)
            return
        if self.kind == "rabi":
            amplitudes''',1)
s=s.replace('    @staticmethod\n    def _validate_axis', '''    def configure_optical(self, options, params, sweeps, repetitions):
        limits = optical_power_limits(self.queue.power_calibration_logic)
        if options.get("use_calibrated_limits", False):
            start, stop = limits
        else:
            start, stop = options.get("power_start_nw", 100), options.get("power_stop_nw", 25000)
        powers = optical_power_axis(start, stop, options.get("intermediate_points", 48),
                                    options.get("spacing", "squared"))
        tolerance = max(1e-6, limits[1]*1e-9)
        if powers.min() < limits[0]-tolerance or powers.max() > limits[1]+tolerance:
            raise ValueError(f"Power scan must stay inside the calibrated range {limits[0]:g} to {limits[1]:g} nW.")
        # Preserve optical_power_rabi.py's pulse shape/width/delay and three raw memories.
        params.update(pulse_shape_ppg=(["gaussian"], "slow"), pulse_width_ppg=([2], "slow"),
                      pulse_delay_ppg=([0], "slow"), Laser_620_pi_power=(powers, "slow"))
        self.parameters = params
        self.number_of_simultaneous_measurements = 1
        self.expected_rows = sweeps*len(powers)
        self.ret_mcas = self.optical_sequence
        self.save_trace_efficient = True
        self.ana_trace.analyze_sequence[1][2] = 0
        self.queue.gated_counter.readout_duration = 1e6
        self.queue.gated_counter.set_n_values(mcas=None, sm=1, n_values=3*repetitions)
        self.file_notes = json.dumps(dict(options, effective_power_nw=powers.tolist(),
            calibrated_limits_nw=limits, pulse_shape_ppg="gaussian", pulse_width_ppg=2,
            pulse_delay_ppg=0, counting_duration_ns=50), indent=2)

    def optical_sequence(self, owner, current_iterator_df, sequence_name=None):
        ou = self.queue.nuclear_ops_opx_utils
        mcas = pc.MultiChSeq(name=sequence_name or "Optical power Rabi", awg=self.queue.awg, ou=ou)
        row = current_iterator_df.iloc[0]
        with qua.program() as program:
            i = qua.declare(int)
            qua.assign(i, 5)
            ou.init_program()
            sna.setup_laser_powers(mcas)
            ou.set_laser_power("Laser_620_pi", float(row.Laser_620_pi_power))
            ou.pause(10_000)
            with qua.infinite_loop_(), qua.for_each_(ou.i_1, ou.get_fast_sweep_qua_array(0)):
                with qua.for_each_(ou.i_2, ou.get_fast_sweep_qua_array(1)):
                    with qua.if_(i >= 5):
                        sna.crc(mcas, set_laser_power=False)
                        qua.assign(i, 0)
                        ou.pause(200)
                    sna.electron_init(mcas, row.init_state, set_laser_power=False)
                    sna.ssr(mcas, state="e2" if row.init_state == "e1" else "e1", set_laser_power=False)
                    ou.pause(100)
                    sna.optical_pi_pulse(mcas, couting_duration=50, set_laser_power=False)
                    qua.assign(i, i+1)
                    qua.align()
                    sna.csr(mcas, set_laser_power=False)
        mcas.program = program
        return mcas

    @staticmethod
    def _validate_axis''',1)
s=s.replace('            columns = ["MW_amp", "MW_pulse_len", "MW_f", "result_0"]','            columns = (["Laser_620_pi_power", "average_counts", "events"] if self.kind == "optical_power"\n                       else ["MW_amp", "MW_pulse_len", "MW_f", "result_0"])')
s=s.replace('            if len(frame) != self.expected_rows or not np.isfinite(frame.result_0).all():','            observation = "average_counts" if self.kind == "optical_power" else "result_0"\n            if len(frame) != self.expected_rows or not np.isfinite(frame[observation]).all():')
s=s.replace('            if self.kind == "odmr":\n                averaged', '''            if self.kind == "optical_power":
                # Average counts are conditional on the preparation/CSR checks.
                # Weight sweep averages by the actual accepted number of trials.
                grouped = frame.assign(total=frame.average_counts*frame.events).groupby("Laser_620_pi_power")
                averaged = grouped.total.sum()/grouped.events.sum()
                fit = fit_optical_power_sine(averaged.index.to_numpy(), averaged.to_numpy())
                if abort.is_set():
                    self.emit(status="Stopped; fit not published")
                    return
                self.emit(status=f"Optical sine fit saved; R²={fit.r_squared:.3f}", fits={"Optical power": fit})
                summary = dict(frequency_per_sqrt_nw=fit.frequency, error_per_sqrt_nw=fit.error,
                               r_squared=fit.r_squared, sqrt_power=fit.x.tolist(),
                               average_counts=fit.y.tolist(), fit_sqrt_power=fit.fit_x.tolist(),
                               fit_counts=fit.fit_y.tolist())
            elif self.kind == "odmr":
                averaged''',1)
p.write_text(s,encoding='utf-8')
Path('UserScripts/Qinu/SnV_optical_power_Rabi_calibration.py').write_text('''"""Queue-owned optical power Rabi sweep; controls supplied by its calibration tab."""
from qudi.logic.snv_calibration_nops import SnVCalibration
nuclear = SnVCalibration("optical_power", __file__)

def run_fun(abort, **kwargs):
    queue = kwargs.pop("queue")
    nuclear.start_calibration(abort, queue, **kwargs)
''',encoding='utf-8')
p=Path('logic/queue/queue_logic.py');s=p.read_text(encoding='utf-8');s=s.replace('"rabi": "SnV_Rabi_calibration"}', '"rabi": "SnV_Rabi_calibration", "optical_power": "SnV_optical_power_Rabi_calibration"}')
s=s.replace('"SnV_Rabi_calibration": "rabi"}', '"SnV_Rabi_calibration": "rabi", "SnV_optical_power_Rabi_calibration": "optical_power"}')
p.write_text(s,encoding='utf-8')
p=Path('gui/queue/Queue.py');s=p.read_text(encoding='utf-8');s=s.replace('from qudi.gui.queue.snv_calibration import SnVCalibrationDock','from qudi.gui.queue.snv_calibration import SnVCalibrationDock, OpticalPowerCalibrationDock')
s=s.replace('            self._mw.tabifyDockWidget(*self._snv_docks)','''            optical = OpticalPowerCalibrationDock(self._queue_logic, self._mw)
            self._mw.addDockWidget(QtCore.Qt.RightDockWidgetArea, optical)
            self._snv_docks.append(optical)
            for dock in self._snv_docks[1:]:
                self._mw.tabifyDockWidget(self._snv_docks[0], dock)''')
p.write_text(s,encoding='utf-8')
