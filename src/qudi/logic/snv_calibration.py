"""Numerical fits for SnV OPX calibration; no GUI or hardware dependencies.

Amplitudes are OPX scale factors (1 == 100%). The tracker's historical
``omega`` column is cycles/us (MHz), not angular frequency in rad/us.
"""

from dataclasses import dataclass

import numpy as np
from scipy.optimize import curve_fit, minimize_scalar


def ensure_dummy_rabi_log(folder, name="snv_e1_e2"):
    """Create an explicitly named synthetic RP fixture, never measured data."""
    from pathlib import Path
    filename = name + "_dummy_rabi.dat"
    if Path(filename).name != filename or "/" in filename or "\\" in filename:
        raise ValueError("Calibration name must not contain a path.")
    path = Path(folder) / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as stream:
            stream.write("amp0\ttransition\tomega\tdate\n")
            for amplitude in np.linspace(0, 1, 11):
                stream.write(f"{amplitude:.1f}\t0\t{5*amplitude:.1f}\tSYNTHETIC_NOT_MEASURED\n")
    except FileExistsError:
        pass
    return path


@dataclass
class CalibrationFit:
    x: np.ndarray
    y: np.ndarray
    fit_x: np.ndarray
    fit_y: np.ndarray
    frequency: float
    error: float
    r_squared: float
    decay_per_sqrt_nw: float = 0.0
    decay_error_per_sqrt_nw: float = 0.0


def _xy(x, y, minimum=8):
    x, y = np.asarray(x, dtype=float), np.asarray(y, dtype=float)
    if x.ndim != 1 or x.shape != y.shape or x.size < minimum:
        raise ValueError(f"Need at least {minimum} paired data points.")
    if not np.isfinite(x).all() or not np.isfinite(y).all():
        raise ValueError("Calibration contains missing or nonfinite data.")
    order = np.argsort(x)
    x, y = x[order], y[order]
    if np.any(np.diff(x) <= 0) or np.ptp(y) <= 1e-12:
        raise ValueError("Need distinct x values and nonconstant observations.")
    return x, y


def fit_time_sine(duration_ns, signal, minimum_r_squared=0.7):
    """Fit a time trace; x/fit_x are microseconds, frequency/error are MHz."""
    x, y = _xy(np.asarray(duration_ns, dtype=float)/1000, signal, minimum=12)
    lower = 0.5 / np.ptp(x)
    upper = 0.45 / np.max(np.diff(x))
    if upper <= lower:
        raise ValueError("Time grid is too sparse to resolve an oscillation.")

    def linear_fit(k):
        design = np.column_stack((np.ones_like(x), np.cos(2*np.pi*k*x),
                                  np.sin(2*np.pi*k*x)))
        coeff = np.linalg.lstsq(design, y, rcond=None)[0]
        return np.sum((design @ coeff - y)**2), coeff

    grid = np.linspace(lower, upper, max(300, 12 * len(x)))
    scores = np.array([linear_fit(k)[0] for k in grid])
    index = int(np.argmin(scores))
    if index in (0, len(grid)-1):
        raise ValueError("Oscillation is unresolved or near the sampling limit.")
    result = minimize_scalar(lambda k: linear_fit(k)[0],
                             bounds=(grid[index-1], grid[index+1]), method="bounded")
    _, coeff = linear_fit(result.x)

    def model(a, offset, cosine, sine, k):
        return offset + cosine*np.cos(2*np.pi*k*a) + sine*np.sin(2*np.pi*k*a)

    parameters, covariance = curve_fit(
        model, x, y, p0=[*coeff, result.x],
        bounds=([-np.inf]*3 + [lower], [np.inf]*3 + [upper]), maxfev=20000)
    residual = np.sum((model(x, *parameters)-y)**2)
    r_squared = 1 - residual / np.sum((y-y.mean())**2)
    error = float(np.sqrt(max(0, covariance[3, 3])))
    if r_squared < minimum_r_squared or not np.isfinite(error):
        raise ValueError(f"Sine fit rejected: R²={r_squared:.3f}.")
    if parameters[3] - lower < 0.01*(upper-lower) or upper-parameters[3] < 0.01*(upper-lower):
        raise ValueError("Sine frequency is too close to a fit bound.")
    fit_x = np.linspace(x[0], x[-1], 500)
    return CalibrationFit(x, y, fit_x, model(fit_x, *parameters),
                          float(parameters[3]), error, float(r_squared))


def rabi_calibration(frame, observation="result_0"):
    """Fit duration sweeps independently at each fixed amplitude.

    Return normalized amplitudes, measured frequencies in MHz, and fits keyed
    by amplitude percent. No proportionality between amplitude and frequency
    is imposed. A monotonic response allows unambiguous inverse interpolation.
    """
    if not np.isfinite(frame[["MW_amp", "MW_pulse_len", observation]].to_numpy(dtype=float)).all():
        raise ValueError("Calibration contains missing or nonfinite data.")
    if (frame.MW_pulse_len <= 0).any():
        raise ValueError("Pulse durations must be positive ns values.")
    fits, amplitudes, frequencies = {}, [], []
    for amplitude, rows in frame.groupby("MW_amp", sort=True):
        if not 0 < amplitude <= 100:
            raise ValueError("Rabi amplitudes must be in (0, 100]%; zero has no oscillation to fit.")
        averaged = rows.groupby("MW_pulse_len")[observation].mean().sort_index()
        try:
            fit = fit_time_sine(averaged.index.to_numpy(), averaged.to_numpy())
        except ValueError as exc:
            raise ValueError(f"Rabi fit at {amplitude:g}% amplitude: {exc}") from exc
        fits[float(amplitude)] = fit
        amplitudes.append(amplitude/100)
        frequencies.append(fit.frequency)
    if len(fits) < 2:
        raise ValueError("Need time sweeps at at least two amplitudes for interpolation.")
    if np.any(np.diff(frequencies) <= 0):
        raise ValueError("Fitted frequencies must increase with amplitude for inverse interpolation.")
    return np.asarray(amplitudes), np.asarray(frequencies), fits


def fit_odmr(frequency_mhz, signal, minimum_r_squared=0.5):
    """Fit a single Lorentzian peak or dip; return its center in MHz."""
    x, y = _xy(frequency_mhz, signal)
    step, span = np.min(np.diff(x)), np.ptp(x)

    def model(f, offset, contrast, center, width):
        return offset + contrast / (1 + ((f-center)/width)**2)

    candidates = []
    for index in (np.argmax(y), np.argmin(y)):
        try:
            p, cov = curve_fit(model, x, y,
                p0=[np.median(y), y[index]-np.median(y), x[index], span/10],
                bounds=([-np.inf, -np.inf, x[0], step/2],
                        [np.inf, np.inf, x[-1], span/2]), maxfev=20000)
            candidates.append((np.sum((model(x, *p)-y)**2), p, cov))
        except (RuntimeError, ValueError):
            continue
    if not candidates:
        raise ValueError("ODMR fit did not converge.")
    residual, p, cov = min(candidates, key=lambda item: item[0])
    r_squared = 1 - residual/np.sum((y-y.mean())**2)
    error = float(np.sqrt(max(0, cov[2, 2])))
    if (r_squared < minimum_r_squared or not np.isfinite(error)
            or not x[0]+step < p[2] < x[-1]-step or error > p[3]
            or p[3] >= 0.49*span):
        raise ValueError(f"ODMR fit rejected: center/width unresolved or R²={r_squared:.3f}.")
    fit_x = np.linspace(x[0], x[-1], 500)
    return CalibrationFit(x, y, fit_x, model(fit_x, *p), float(p[2]), error, float(r_squared))


def summarize_optical_counts(trace,sequence):
    """Mean fluorescence per accepted shot, including zero-photon outcomes.

    Initialization and CSR are strict recorded count cuts. The fluorescence
    result threshold is deliberately not a selection on whether a trial exists.
    """
    if (len(sequence)!=3 or [step[0] for step in sequence]!=['init','result','init']
            or sequence[0][1]!='<' or sequence[2][1]!='>'
            or any(step[3]!=1 or step[5]!=1 for step in sequence)):
        raise ValueError('Optical calibration requires init-check, fluorescence, CSR single-count gates')
    counts=np.asarray(trace)
    if counts.ndim!=1 or not counts.size or counts.size%3:
        raise ValueError('Incomplete three-count optical calibration trace')
    counts=counts.reshape(-1,3)
    accepted=(counts[:,0]<sequence[0][2])&(counts[:,2]>sequence[2][2])
    photons=counts[accepted,1];events=int(len(photons))
    return dict(events=events,average_counts=float(photons.mean()) if events else float('nan'),
        result_0=float(np.mean(photons>0)) if events else float('nan'))


def summarize_optical_histogram(archive,sequence,window_ns):
    """Histogram-window fluorescence with the same strict init/CSR shot cuts."""
    from pathlib import Path
    import importlib.util
    start,stop=map(float,window_ns)
    if not np.isfinite([start,stop]).all() or not 0<=start<stop:
        raise ValueError('Histogram window must have 0 <= start < stop, in ns after trigger')
    # Also validates the expected three-gate sequence, without using its photon cut.
    summarize_optical_counts(np.zeros(3),sequence)
    spec=importlib.util.spec_from_file_location('optical_histogram_io',Path(__file__).with_name('shot_histogram.py'))
    helper=importlib.util.module_from_spec(spec);spec.loader.exec_module(helper)
    data=helper.load_shot_events(archive,{0:('<',sequence[0][2]),2:('>',sequence[2][2])})
    delays=data['delay_ps'];inside=(delays>=round(start*1000))&(delays<round(stop*1000))
    photons=int(inside.sum());events=int(data['accepted_mask'].sum())
    bright=int(np.unique(data['shot_index'][inside]).size)
    return dict(events=events,average_counts=photons/events if events else float('nan'),
        result_0=bright/events if events else float('nan'),photons=photons,
        histogram_window_ns=[start,stop],detector_channel=data['metadata']['detector_channel'])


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
    """Fit offset + exp(-g*(sqrt(P)-x_min))*[C*cos(2*pi*f*x)+S*sin(2*pi*f*x)].

    x and fit_x are sqrt(nW); both frequency and decay are per sqrt(nW).
    The fitted phase is free. The pi setting is defined by HALF THE PERIOD,
    not by the first maximum of the damped/phase-shifted curve.
    """
    powers = np.asarray(power_nw, dtype=float)
    if not np.isfinite(powers).all() or (powers < 0).any():
        raise ValueError("Optical powers must be finite and nonnegative.")
    x, y = _xy(np.sqrt(powers), average_counts, minimum=12)
    span = np.ptp(x)
    t = (x-x[0])/span
    lower, upper = .5, .45/np.max(np.diff(t))
    if upper <= lower:
        raise ValueError("Power grid is too sparse to resolve an oscillation.")

    def linear(k, decay):
        env = np.exp(-decay*t)
        design = np.column_stack((np.ones_like(t), env*np.cos(2*np.pi*k*t), env*np.sin(2*np.pi*k*t)))
        coeff = np.linalg.lstsq(design, y, rcond=None)[0]
        return np.sum((design@coeff-y)**2), coeff

    grid = np.linspace(lower, upper, max(300,12*len(x)))
    seeds = []
    for decay in (0., 1., 3., 8.):
        scores = np.array([linear(k,decay)[0] for k in grid])
        for index in np.argsort(scores)[:2]:
            seeds.append((grid[index],decay,linear(grid[index],decay)[1]))

    def model(t, offset, cosine, sine, k, decay):
        return offset+np.exp(-decay*t)*(cosine*np.cos(2*np.pi*k*t)+sine*np.sin(2*np.pi*k*t))

    candidates = []
    for k,decay,coeff in seeds:
        try:
            p,cov = curve_fit(model,t,y,p0=[*coeff,k,max(decay,1e-6)],
                bounds=([-np.inf]*3+[lower,0.],[np.inf]*3+[upper,50.]),maxfev=30000)
            candidates.append((np.sum((model(t,*p)-y)**2),p,cov))
        except (RuntimeError,ValueError):
            continue
    if not candidates:
        raise ValueError("Decaying optical sine fit did not converge.")
    residual,p,cov = min(candidates,key=lambda c:c[0])
    r_squared = 1-residual/np.sum((y-y.mean())**2)
    error = float(np.sqrt(max(0,cov[3,3]))/span)
    if r_squared < minimum_r_squared or not np.isfinite(error):
        raise ValueError(f"Decaying sine fit rejected: R²={r_squared:.3f}.")
    if min(p[3]-lower,upper-p[3]) < .01*(upper-lower) or p[4]>49.5:
        raise ValueError("Optical oscillation or decay is unresolved at a fit bound.")
    fit_x = np.linspace(x[0],x[-1],500)
    return CalibrationFit(x,y,fit_x,model((fit_x-x[0])/span,*p),float(p[3]/span),error,float(r_squared),
                          float(p[4]/span),float(np.sqrt(max(0,cov[4,4]))/span))


def optical_pi_power(frequency_per_sqrt_nw, percent):
    """Scale the sqrt-power half-period BEFORE converting to nW."""
    frequency,percent = float(frequency_per_sqrt_nw),float(percent)
    if not np.isfinite(frequency) or frequency<=0:
        raise ValueError("Optical Rabi frequency must be positive and finite.")
    if not np.isfinite(percent) or not 50<=percent<=100:
        raise ValueError("Optical pi-pulse percentage must be between 50 and 100.")
    return (percent/100/(2*frequency))**2


class CalibrationRunProgress:
    """Whole-scan timing from completed acquisition blocks (clock is monotonic)."""
    def __init__(self, total_rows, repetitions, previous_seconds_per_trial=None, clock=None):
        import time
        self.clock = clock or time.monotonic
        self.total = max(1, int(total_rows))
        self.repetitions = max(1, int(repetitions))
        self.previous = previous_seconds_per_trial
        self.started = self.clock()
        self.completed = 0
        self.phase = "preparing"
        self.pause_started = None
        self.pause_seconds = 0.

    def update(self, phase, block_rows=1):
        now = self.clock()
        if self.pause_started is not None and phase != "paused":
            self.pause_seconds += now-self.pause_started
            self.pause_started = None
        if phase == "paused" and self.pause_started is None:
            self.pause_started = now
        if phase == "data_arrived":
            self.completed = min(self.total,self.completed+int(block_rows))
        if self.phase == "failed" and phase == "stopped":
            return self.snapshot()
        self.phase = phase
        return self.snapshot()

    def snapshot(self):
        now = self.clock()
        elapsed = max(0.,now-self.started-self.pause_seconds-
                      (now-self.pause_started if self.pause_started is not None else 0.))
        if self.completed:
            per_row = elapsed/self.completed
            source = "this run"
        elif self.previous is not None:
            per_row = self.previous*self.repetitions
            source = "previous run"
        else:
            per_row,source = None,"waiting for first acquisition"
        remaining = None if per_row is None else max(0.,per_row*(self.total-self.completed))
        return dict(phase=self.phase, completed=self.completed,total=self.total,elapsed_seconds=elapsed,
                    remaining_seconds=remaining, estimate_source=source)


def mw_gate_duration_ns(rabi_period_ns, gate):
    """Physical played duration, including the historical OPX floor-to-4-ns conversion."""
    period=float(rabi_period_ns)
    if gate not in ('pi','pi/2') or not np.isfinite(period) or period<80:
        raise ValueError('Gate must be pi or pi/2 and full Rabi period at least 80 ns.')
    return int(period/(2 if gate=='pi' else 4)/4)*4


def mw_gate_periods(manual_periods, automatic=False, estimated_period_ns=None):
    if automatic:
        if estimated_period_ns is None or not np.isfinite(estimated_period_ns):
            raise ValueError('A finite estimated Rabi period is required for automatic centering.')
        center=int(round(float(estimated_period_ns)/16)*16)
        periods=center+16*np.arange(-3,4)
    else:
        periods=np.asarray(manual_periods,dtype=float)
    if (periods.ndim!=1 or len(periods)<3 or len(periods)>501 or not np.isfinite(periods).all()
            or np.any(periods<80) or np.any(periods%4) or np.any(np.diff(periods)<16)):
        raise ValueError('Choose 3 to 501 rising periods >=80 ns, on a 4 ns grid and at least 16 ns apart. '
                         'For an automatic scan the entire -3 to +3 range must be valid.')
    return periods.astype(int)


def _summarize_mw_gate_contrast(frame, axis):
    """Event-weighted paired-preparation contrasts, with descriptive propagated SE."""
    import pandas as pd
    curves={}
    for gate in ('pi/2','pi'):
        group=frame.loc[frame.gate.eq(gate)].copy()
        valid=np.isfinite(group.result_0)&group.result_0.between(0,1)&np.isfinite(group.events)&group.events.gt(0)
        group=group.loc[valid]
        if group.duplicated(['sweeps',axis,'init_state']).any():
            raise ValueError('Duplicate gate/preparation/period acquisitions.')
        if group.empty:
            curves[gate]=pd.DataFrame();continue
        paired=group.pivot(index=['sweeps',axis],columns='init_state',values='result_0')
        if not {'e1','e2'}.issubset(paired):
            curves[gate]=pd.DataFrame();continue
        paired=paired.dropna(subset=['e1','e2'])
        group=group.loc[pd.MultiIndex.from_frame(group[['sweeps',axis]]).isin(paired.index)]
        output=[]
        for period,g in group.groupby(axis):
            means=[];errors=[];counts=[]
            for state in ('e1','e2'):
                a=g.loc[g.init_state.eq(state)]
                n=float(a.events.sum());mean=float(np.sum(a.result_0*a.events)/n)
                sem=float(a.result_0.std(ddof=1)/np.sqrt(len(a))) if len(a)>1 else 0.
                means.append(mean);counts.append(int(n))
                errors.append(max(np.sqrt(mean*(1-mean)/n),sem))
            duration=(mw_gate_duration_ns(period,gate) if axis=='Rabi_period' else int(g.pulse_duration_ns.iloc[0]))
            if axis!='Rabi_period' and g.pulse_duration_ns.nunique()!=1:
                raise ValueError('Fine calibration must hold the gate duration fixed.')
            output.append(dict(**{axis:int(period) if axis=='Rabi_period' else float(period)},duration_ns=duration,
                result_e1=means[0],result_e2=means[1],difference=abs(means[0]-means[1]),
                difference_se=float(np.hypot(*errors)),e1_events=counts[0],e2_events=counts[1],
                paired_sweeps=int(g.sweeps.nunique())))
        curves[gate]=pd.DataFrame(output).sort_values(axis) if output else pd.DataFrame()
    return curves


def select_mw_gate_timings(curves):
    selected={}
    for gate in ('pi/2','pi'):
        g=curves.get(gate)
        if g is None or len(g)<3 or not np.isfinite(g[['difference','difference_se']].to_numpy()).all():
            raise ValueError('Need at least three complete paired periods for both pi and pi/2 gates.')
        g=g.sort_values('Rabi_period').reset_index(drop=True)
        if np.ptp(g.difference.to_numpy())<1e-12:
            raise ValueError(f'{gate} contrast is constant; no timing optimum is resolved.')
        index=int(g.difference.idxmin() if gate=='pi/2' else g.difference.idxmax())
        row=g.iloc[index]
        selected[gate]=dict(rabi_period_ns=int(row.Rabi_period),duration_ns=int(row.duration_ns),
            difference=float(row.difference),difference_se=float(row.difference_se),
            result_e1=float(row.result_e1),result_e2=float(row.result_e2),
            criterion='minimum preparation difference' if gate=='pi/2' else 'maximum preparation difference',
            boundary=bool(index in (0,len(g)-1)))
    return selected


def summarize_mw_gate_timings(frame):
    return _summarize_mw_gate_contrast(frame,'Rabi_period')


def fine_mw_amplitude_axis(center_percent, points=21, relative_span=.1):
    """Relative +/-10% by default, capped at 100%, always including the baseline."""
    center=float(center_percent);n=int(points)
    if not np.isfinite(center) or not 0<center<=100:raise ValueError('Baseline amplitude must be in (0,100]%.')
    if n!=points or not 5<=n<=101 or n%2!=1:raise ValueError('Fine amplitude points must be odd, from 5 to 101.')
    if not np.isfinite(relative_span) or not 0<relative_span<1:raise ValueError('Relative amplitude span must lie in (0,1).')
    low=center*(1-relative_span);high=min(100.,center*(1+relative_span))
    if np.isclose(high,center,rtol=0,atol=1e-12):return np.linspace(low,center,n)
    half=n//2
    return np.r_[np.linspace(low,center,half+1),np.linspace(center,high,half+1)[1:]]


def summarize_mw_gate_amplitudes(frame):
    return _summarize_mw_gate_contrast(frame,'MW_amp')


def select_mw_gate_amplitudes(curves):
    selected={}
    for gate in ('pi/2','pi'):
        g=curves.get(gate)
        if g is None or len(g)<3 or not np.isfinite(g[['difference','difference_se']].to_numpy()).all():
            raise ValueError('Both gates need complete fine-amplitude contrast curves.')
        g=g.sort_values('MW_amp').reset_index(drop=True)
        if g.duration_ns.nunique()!=1:raise ValueError('Fine scan changed the fixed gate duration.')
        if np.ptp(g.difference.to_numpy())<1e-12:raise ValueError(f'{gate} contrast is constant; amplitude optimum unresolved.')
        index=int(g.difference.idxmin() if gate=='pi/2' else g.difference.idxmax());row=g.iloc[index]
        selected[gate]=dict(amplitude_percent=float(row.MW_amp),duration_ns=int(row.duration_ns),
            difference=float(row.difference),difference_se=float(row.difference_se),
            result_e1=float(row.result_e1),result_e2=float(row.result_e2),
            boundary=bool(index in (0,len(g)-1)))
    return selected
