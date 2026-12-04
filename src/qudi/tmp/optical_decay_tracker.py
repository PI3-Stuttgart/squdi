from pathlib import Path
p=Path('logic/snv_calibration.py');s=p.read_text(encoding='utf-8')
s=s.replace('    r_squared: float\n','''    r_squared: float
    decay_per_sqrt_nw: float = 0.0
    decay_error_per_sqrt_nw: float = 0.0
''',1)
a=s.index('def fit_optical_power_sine(')
s=s[:a]+'''def fit_optical_power_sine(power_nw, average_counts, minimum_r_squared=0.7):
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
''';p.write_text(s,encoding='utf-8')
p=Path('logic/transition_tracker_settings.py');s=p.read_text(encoding='utf-8').replace('        "laser_power": power(50), "pulse_duration": ns(50, step=0),','''        "laser_power": power(50), "pulse_duration": ns(50, step=0),
        "pi_power_percent": Setting(100.0, "%", 50, 100, description=(
            "Fraction of the fitted sqrt-power half-period; applied before squaring to nW.")),''');p.write_text(s,encoding='utf-8')
p=Path('logic/transition_tracker.py');s=p.read_text(encoding='utf-8');s=s.replace('import warnings\n','import warnings\nimport json\n',1)
s+='''

    def save_optical_rabi_calibration(self, fit, calibrated_limits_nw, **metadata):
        """Persist an accepted optical fit, then update the saved pi laser power."""
        from qudi.logic.snv_calibration import optical_pi_power
        percent = self.setup_parameters.optical_pi_pulse.pi_power_percent
        power = optical_pi_power(fit.frequency, percent)
        lower = max(float(calibrated_limits_nw[0]), float(fit.x.min())**2)
        upper = min(float(calibrated_limits_nw[1]), float(fit.x.max())**2)
        if not np.isfinite([lower,upper]).all() or not lower <= power <= upper:
            raise ValueError("Scaled optical pi power is outside the measured/calibrated range; tracker unchanged.")
        payload = dict(metadata, frequency_per_sqrt_nw=fit.frequency,
            error_per_sqrt_nw=fit.error, decay_per_sqrt_nw=fit.decay_per_sqrt_nw,
            r_squared=fit.r_squared, calibrated_limits_nw=list(map(float,calibrated_limits_nw)),
            measured_power_range_nw=[float(fit.x.min())**2,float(fit.x.max())**2],
            date=datetime.datetime.now().isoformat())
        path = os.path.join(self.log_folder,"snv_optical_power_rabi.json")
        temporary = path+".tmp"
        with open(temporary,"w",encoding="utf-8") as stream:
            json.dump(payload,stream,indent=2)
        os.replace(temporary,path)
        self.update_setup_parameters({"optical_pi_pulse":{"laser_power":power}})
        return power

    def apply_optical_pi_power(self):
        """Reapply the last accepted fit using the saved sqrt-power percentage."""
        from qudi.logic.snv_calibration import optical_pi_power
        path = os.path.join(self.log_folder,"snv_optical_power_rabi.json")
        if not os.path.exists(path):
            raise ValueError("No measured optical Rabi calibration is available.")
        with open(path,encoding="utf-8") as stream:
            fit = json.load(stream)
        power = optical_pi_power(fit["frequency_per_sqrt_nw"],
                                 self.setup_parameters.optical_pi_pulse.pi_power_percent)
        lower = max(fit["calibrated_limits_nw"][0],fit["measured_power_range_nw"][0])
        upper = min(fit["calibrated_limits_nw"][1],fit["measured_power_range_nw"][1])
        if not lower <= power <= upper:
            raise ValueError("Scaled optical pi power is outside the measured/calibrated range; tracker unchanged.")
        self.update_setup_parameters({"optical_pi_pulse":{"laser_power":power}})
        return power
''';p.write_text(s,encoding='utf-8')
