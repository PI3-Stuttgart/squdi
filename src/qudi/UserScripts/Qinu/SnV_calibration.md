# SnV transition tracking and calibration

Restart Qudi with `configs/QINU.cfg` after these changes. The transition tracker
has `electron_spin: 0.5`; its electron states are **e1** and **e2**. The older
spin-3/2 behavior remains available to other configurations. Internally, e1 and
e2 label the +1/2 and -1/2 basis states, respectively; this is the software basis
convention, not an experimentally established assignment of optical lines.

The NuclearOps queue window contains five permanent, tabbed docks. Drag a tab out
to float it as a separate window. Results stay visible after a run finishes.

The bottom progress bar counts down readouts remaining in the current acquisition
block and shows its percentage complete. It resets for each block, then displays
"Readouts complete; processing data" until NuclearOps publishes "New data arrived".
It uses the same filled-entry estimate as the terminal, independently of live
plot analysis. The `~` marker means progress is approximate: trailing zero-count
readouts can make the estimate lag until the counters confirm completion.
Refocus/sequence setup, stopping, and failure are shown separately; this is not
an elapsed-time countdown or progress through the whole calibration.

Queue calibration reports acceptance, waiting behind another measurement,
startup, or the actual validation/import error in the panel. A pending stop from
an already finished run is cleared before accepting new calibration work. If
the previous measurement is still stopping, wait for it to finish and retry.

1. **SnV ODMR refocus**: choose an OPX intermediate-frequency window, pulse
   duration and amplitude, then queue the calibration. The scan uses the existing
   CRC, electron initialization, SSR and CSR pulse helpers. A resolved
   Lorentzian peak or dip updates the tracked e1/e2
   intermediate frequency. The ODMR fit does not retune the SMIQ local oscillator.
2. **SnV Rabi calibration**: enter fixed amplitudes in percent and a duration
   start, end and step in ns. Pulse duration is the fast OPX sweep; amplitude and
   all other parameters are slow. The default is 20–2000 ns in 20 ns steps at
   20%, 40%, 60%, 80% and 100% amplitude. Durations must be multiples of 4 ns,
   at least 20 ns, with at least 12 time points and two positive amplitudes.
   The program converts amplitude percent to the OPX scale factor once.
3. Each time trace gets an independent sine/cosine fit. The lower plot shows the measured
   frequency versus amplitude and the existing `RabiParametersStatic` linear
   interpolation. Accepted results replace the measured calibration and archive
   its predecessor. Stop, incomplete scans, invalid points and rejected fits do
   not publish a new calibration. **Stop queue** also cancels pending queue work.

The default checkbox uses the latest tracked frequency when execution starts,
so queueing ODMR followed by Rabi uses the new ODMR result. Uncheck it to use an
explicit frequency. These are finite calibration runs; the windows persist,
but the measurements do not repeat forever.

Each panel has an **Enable PLE refocus for this calibration** checkbox, initially
set from the transition tracker. Its value is captured when you click **Queue
calibration** and overrides PLE refocus only for that run. Unchecking skips both
the initial PLE refocus and later periodic refocusing. The saved tracker default,
wavemeter-lock setting and confocal settings stay unchanged.

When checked, the calibration starts with a fresh A1 PLE refocus and repeats it
between measurement blocks at the tracker's interval (default 120 seconds).
The run's saved settings record the checkbox selection. Direct userscript runs
without this option use the tracker default. NuclearOps cleanup stops the laser
lock at the end.

## What the queue button runs

The button adds `SnV_ODMR_refocus.py` or `SnV_Rabi_calibration.py` to the normal
NuclearOps queue. Their `run_fun` calls `SnVCalibration.start_calibration` in
`logic/snv_calibration_nops.py`. NuclearOps performs PLE refocus when selected and
applies the laser-lock setting before acquisition. Its `sequence` method builds the QUA program
inside `qua.program()`. For every scan point it runs CRC, electron initialization,
an initial SSR, the MW pulse, final SSR, CSR and cooldown. The OPX repeats its
fast sweep in a QUA infinite loop while the host acquires a finite measurement
block. NuclearOps advances slow parameters and stops the program when done or
aborted. `hardware/OPX/program_container.py` submits it via `qm.execute`.

The fixed SMIQ LO and power now come from the transition tracker's **OPX setup
parameters / SMIQ** tab (migration defaults: 4.0 GHz, -14 dBm).
`NuclearOPs.ensure_smiq_cw` applies the experiment's captured values and enables
CW output at startup. An explicit `smiq_freq` scan overrides this default.
The **SMIQ LO (MHz)** readout shows the last applied frequency; changing a GUI
default does not immediately command hardware. OPX IQ frequency is separate and
is updated by accepted ODMR fits. The microwave sideband is LO +/- IF according
to the configured IQ sideband.

## Meaning of the time-trace fit

For each fixed OPX amplitude `A`, fit
`P(t) = c + b cos(2π f_R(A) t + φ)`, with `t` in microseconds. Each fitted
frequency supplies one calibration point. The existing `RabiParametersStatic`
interpolates between those measured points; Ω(A) need not be proportional to A.
Choose the duration span and step to resolve several oscillations at all amplitudes.

Zero amplitude is excluded because it has no driven oscillation to fit. No
artificial zero-frequency point is added. Frequencies must increase with amplitude
so inverse interpolation remains unambiguous. Use the ODMR-refocused frequency
for resonant calibration; detuning changes the observed oscillation frequency.
The tracker's historical `omega` field is **f_R = Ω/(2π) in MHz**, with period in
microseconds; it is not angular frequency in rad/s. Fit summaries are keyed by
amplitude percent and contain `frequency_mhz`, `error_mhz` and `r_squared`.

## Files and access

The default log folder is `<qudi source>/log/transition_tracker_log`; it can be
overridden with the tracker's `log_folder` config option.

- `snv_e1_e2_dummy_rabi.dat`: explicitly synthetic, with `omega = 5*A` MHz.
  The **Preview synthetic calibration** button plots it without running hardware.
  It is never used as the measured calibration. Because runtime logs are ignored
  by Git, startup recreates this fixture if absent, without overwriting it.
- `13c5 e1_dummy_rabi.dat` and `13c5 e2_dummy_rabi.dat`: matching synthetic
  fixtures for the currently configured nucleus. They are exposed under keys
  ending in `_dummy`, independently of any measured nuclear calibration.
- `snv_e1_e2_rabi.dat`: created after an accepted measured Rabi calibration.
- `snv_odmr_frequency.dat`: history of accepted OPX frequencies in MHz.
- `rabi_parameters_archive/snv_e1_e2_rabi/`: previous measured calibrations.
- `snv_calibration_runs/odmr/` and `snv_calibration_runs/rabi/`: raw NuclearOps
  measurements, traces, settings and `calibration_fit.json` fit summaries.

```python
frequency_hz = round(queue.tt.snv_frequency_mhz * 1e6)
rp = queue.tt.rp("snv_e1_e2")
frequency_mhz = rp.omega(amplitude=[0.25, 0.5])
amplitude_scale = rp.amplitude(omega=[1.0])
pi_duration_ns = 1000 * rp.pi(amplitude=[0.5])
```

Lookup is limited to the calibrated range. Round any requested pulse duration to
the OPX clock grid before programming it. Qinu fixed-frequency Rabi, Ramsey and T1 scripts now use the tracker IQ frequency.
Explicit frequency scans and scan-specific amplitude/power values still override defaults.
The standalone scripts are `SnV_ODMR_refocus.py` and `SnV_Rabi_calibration.py`.
Their queue parameters mirror the dock controls (`amplitudes_percent`,
`durations_ns`, `frequency_mhz`, `sweeps`, `repetitions`, `init_state`; ODMR also
accepts `span_mhz`, `points`, `duration_ns`, `amplitude_percent`).

Nuclear transition labels become e.g. `13c5 e1` and `13c5 e2`. Existing spin-3/2
calibrations are not relabeled or reused as SnV measurements. Nuclear frequencies
display `nan` until an independently measured `snv_magnetic_field` (Cartesian
tesla) is configured. The optional calculation uses the existing effective-spin
Hamiltonian with two electron levels, not a full SnV orbital Hamiltonian. An OPX
intermediate frequency alone cannot determine the magnetic field.

Hardware-free verification:

```powershell
& 'C:/Users/yy3/anaconda3/envs/squdi/python.exe' -m unittest discover -s tests -p 'test_snv_calibration*.py'
```

These tests cover fitting, interpolation/archive behavior, two-level labels,
tracker activation, scan grouping, offscreen plots and QUA program construction.
Actual OPX execution and the current optical readout settings need validation
on the instrument.

## Editing setup parameters

Open the transition tracker and its **OPX setup parameters** dock (also available
under **View**). The tabs cover GENERAL, MEASUREMENT, OPX DELAYS, SMIQ,
ELECTRON, CRC, CSR, SSR, ELECTRON INIT, PLE REFOCUS, CONFOCAL REFOCUS and
OPTICAL PI PULSE. Units are shown beside each field.
**Apply and save** validates and writes all edited fields together; **Discard
edits** restores the saved values. Calibration updates refresh untouched fields
without discarding pending edits.

Settings are stored as UTF-8 JSON at `<log_folder>/setup_parameters.json`.
On the first activation, migration seeds preserve the previous snippet defaults,
including 208 ns at 100% gate amplitude and the fixed SMIQ settings. An existing
ODMR history initializes the IQ frequency. Once created, the JSON is authoritative
and survives restarts. Invalid files produce an error rather than silently
reverting to defaults. The schema/default seeds live in
`logic/transition_tracker_settings.py`; snippets contain pulse operations only.

Every Qinu `run_fun` captures the tracker settings before `settings()` builds scan
parameters. The helpers, PLE refocus and SMIQ setup use that same snapshot for the
whole run. The run's `setup_parameters.json` records its defaults; the saved scan
data/script record explicit overrides. An edit takes effect in the next queued
experiment, not halfway through the current experiment.

**MEASUREMENT** controls the shared NuclearOps analysis and trace-saving options.
Defaults are `analyze_type="average"`, `consecutive_valid_result_numbers=[0]`,
`average_results=False`, `save_smartly=False`, `no_trace=False` and
`save_trace_efficient=True`. Enter consecutive result numbers as a list such as
`[0, 1]`. The existing saving priority is unchanged: efficient storage takes
precedence over nonzero-only storage, which takes precedence over `no_trace`.
To omit traces, disable both storage options and enable **Do not save raw traces**.

**PLE REFOCUS** also contains the enable flag, wavemeter-lock flag and interval
(defaults: enabled, locked, 120 s). **CONFOCAL REFOCUS** contains the red/green
enable flags (both off by default) and interval (600 s).

**OPX DELAYS** contains these independently editable digital-input delays:

| OPX element | Digital input | Default (ns) |
| --- | --- | ---: |
| Gate_Trigger | trigger | 826 |
| Memory_Trigger | trigger | 826 |
| Laser_620_det | marker | 348 |
| Laser_620 | marker | 250 |
| Laser_520 | AOM | 335 |
| Laser_520 | Laser | 335 |
| Laser_450 | Laser | 680 |
| Laser_620_pi | ppg | 570 |

These are physical nanoseconds, not QUA clock cycles. NuclearOps applies all eight
to the quantum machine before launching each normal or debug measurement thread.
Resetting script settings and starting a run both apply the measurement/refocus
defaults from the captured snapshot. Qinu scripts and the queued ODMR/Rabi
calibrations no longer set their own copies. Older settings files acquire these
defaults while retaining their existing powers, frequencies and other settings.

Accepted ODMR fits update `electron.IQ_freq`. Accepted Rabi fits also set
`electron.electron_rabi_period` using the measured interpolation at
`electron.electron_rabi_opx_amp`, when that amplitude is covered by the fit.
The period is rounded to 16 ns so pi and pi/2 pulses are on the 4 ns OPX clock;
periods below 80 ns are rejected because pi/2 would be shorter than 20 ns.
The measured curve is then inverted at `1000 / rounded_period_ns` MHz to find
the matching OPX amplitude, which is rounded to the nearest whole percent.
Both period and amplitude are saved together. This uses the measured nonlinear
calibration rather than assuming frequency scales linearly with amplitude.
Whole-percent rounding can leave a small residual rotation error.
The unrounded measured curve remains available in `RabiParametersStatic`.
After manually changing gate amplitude, click **Apply and save**, then
**Calibrate Rabi period and power**. The status shows both adjusted values.
There is no extrapolation or synthetic fallback: if the selected amplitude,
target frequency or rounded amplitude is outside the measured range, both
gate settings are retained. A newly accepted curve is still saved, with a log
message explaining why the gate settings could not be updated.

In **GENERAL**, **Use general A1/B2 powers for all groups** is enabled by
default, including when loading an older settings file. It resolves CRC, CSR,
SSR, electron-initialization and PLE-refocus A1/B2 powers to the general values.
The individual values remain stored and are greyed out in the editor while the
override is checked. Unchecking restores those values; repump and optical-pi
powers are always separate. PLE's explicit `use_gui_powers` option still uses
the external power-control setpoints when enabled.

Qinu scripts (including the queued ODMR/Rabi calibrations) now call
`sna.setup_laser_powers(mcas)` once after `ou.init_program()` and **before** the
QUA repetition loops. This sets A1, B2 and CRC repump power, then applies the
configured settling pause once. Optical scripts set their separate optical-pi
power at startup too. Explicit laser-power scans use slow blocks, so each new
power is set when its corresponding QUA program starts.

CRC, CSR, SSR, electron initialization and optical-pi helpers default to
`set_laser_power=False`: they emit the pulses without reapplying powers or
adding power-setting pauses. Unchecking the tracker override does not itself
insert per-pulse power changes. A script needing a different operation power
must explicitly set it or pass `set_laser_power=True` to that helper. Explicit
call-local powers/scan values still override tracker defaults. For example:

```python
with qua.program() as program:
    ou.init_program()
    sna.setup_laser_powers(mcas)
    with qua.infinite_loop_():
        sna.crc(mcas)             # no power setting
        sna.electron_init(mcas)   # no power setting
        sna.ssr(mcas)             # no power setting
        sna.csr(mcas)             # no power setting
```

In the tracker's **SSR** tab, **Init SSR threshold** controls initialization
postselection and **SSR threshold** controls final spin readout. Both default
to 1 count. In **CSR**, **CSR threshold** defaults to 7 counts. Check **Use CRC
threshold** to use the CRC threshold instead; unchecking restores the stored
independent CSR value. Click **Apply and save** for the next experiment.

Qinu scripts and queued SnV calibrations read these thresholds from
`nuclear.setup_parameters.ssr.init_threshold`, `.ssr.threshold`, and
`.csr.csr_threshold` when constructing their analysis sequence. The CSR value
automatically resolves the CRC link in the experiment's snapshot. Existing
comparison operators, photon-detection thresholds and exclusion zones are
preserved. The shared defaults replace the previously different per-script
spin/CSR thresholds, so select the desired values before the next run.

In **CRC**, select **CRC repump laser** (`Laser_520` or `Laser_450`). The
**520 nm repump power** and **450 nm repump power** are independent, in nW.
Existing settings keep 520 nm selected. The new 450 nm power starts at 0 nW;
enter the desired calibrated power before selecting 450 nm, then apply/save.
Both choices use the existing CRC repump duration, threshold and waits.
Qinu's startup helper sets the 450 nm power once when selected; CRC then
pulses that laser without repeating power writes. PLE's green repump remains
separate. Running experiments retain their captured settings.
The optical helper previously ignored its dataclass's 30 ns counting default;
migration preserves the effective 16 ns call default and its 50 ns pulse request
(the existing OPX conversion truncates that pulse to 48 ns).

New scripts should call `nuclear.capture_setup_parameters()` after assigning the
queue and before building settings, then use e.g.
`nuclear.setup_parameters.electron.IQ_freq` in scan definitions. Within a sequence,
use `mcas.ou.setup_parameters.crc.probe_len`. Local helper arguments still accept
scan keys/QUA expressions and do not mutate the stored settings.


## Optical power Rabi calibration

The third NuclearOps queue tab scans `Laser_620_pi` power with the same sequence
as `optical_power_rabi.py`: CRC every five trials, electron initialization,
opposite-state initialization check, the tracker-configured optical waveform,
50 ns post-pulse counting, then CSR. Choose initialization e1/e2, power endpoints
in nW, and the number of intermediate power settings (48 gives 50 total points).
Repetitions per point controls the number of separately initialized trials.

The waveform is played with one independent 16 ns PPG trigger. The AOM gate
uses the tracker duration, extended by the spacing (rounded up to 4 ns) for
two Gaussians, matching the two-pulse histogram measurement. The effective
AOM and PPG trigger durations are saved with the calibration.

Enable **Use histogram-window counts** to bypass the optical gated-count timing.
Enter start/stop delays in ns **after the histogram trigger**, or drag the green
region in the live histogram tab, before queueing. The selected window is frozen
for that queued run. It must fit inside the configured TimeTagger histogram span.
The detector is the one selected in the TimeTagger histogram settings.

In this mode each power point gets a separate histogram and shot-linked raw
recording. The small block is converted when acquired so the live power curve
and fit can use its window counts. Initialization/CSR cuts still use the original
per-shot counts; zero-photon accepted shots remain in the denominator. Raw and
compact files are retained, with the window and detector recorded in the fit.
The live histogram shows all trials; the power-curve signal is postselected.
The ordinary gated-counter mode remains available when the checkbox is off.

Linear spacing samples power uniformly. Squared spacing samples sqrt(power)
uniformly while preserving the entered power endpoints. The calibration-limits
checkbox takes the minimum/maximum reachable powers from the loaded
`Laser_620_pi` AOM fit; limits are resolved again when the queued run starts.
Manual endpoints must also remain in that calibrated range. PLE refocus is
selected independently for this run, like the existing microwave calibration tabs.

The lower graph displays average optical counts per accepted preparation/CSR
trial against sqrt(power/nW). Sweep averages are weighted by accepted events.
After a complete scan, an exponentially decaying sine with offset and free phase is fitted in sqrt(power);
the graph reports R-squared. The fit is saved as `calibration_fit.json` alongside
the standard run data under `snv_calibration_runs/optical_power`. Incomplete,
constant or unresolved traces are reported as failed fits. A successful fit automatically overwrites the tracker optical-pi laser power using
`P_nW = [(percentage/100) / (2*f)]^2`, where f is the fitted frequency per
sqrt(nW). This is half the fitted period scaled on the sqrt-power axis before
squaring; it is not the first maximum of the damped curve. The physical pulse
duration is unchanged. The saved fit is `snv_optical_power_rabi.json` in the
tracker log folder. Targets outside the measured/calibrated range are rejected.

The tracker's Optical Pi Pulse tab contains a persistent 50--100% field (default
100%). Apply and save that percentage before running the calibration. After a
run, the existing laser-power field updates automatically. To use another
percentage with the last saved fit, Apply and save, then click **Use fitted
optical pi power**. At 80%, the nW power is 64% of the full-pi power.

Restart/reactivate the queue GUI to load the new tab. This GUI is exposed for
the SnV electron-spin-1/2 configuration.


## Overall calibration progress and duration

Each calibration tab displays the percentage across all settings and sweeps,
completed point count, elapsed active time, estimated remaining time, and total
estimated duration. Partial progress inside an acquisition is approximate; full
points are counted only after NuclearOps publishes their data. The existing
queue status-bar indicator still describes the current acquisition block.

A completed calibration saves `calibration_timing.json` under its
`snv_calibration_runs/<kind>` folder. The next run can use this duration,
scaled by total points and repetitions, as its initial estimate. After the first
block completes, the estimate uses this run's observed elapsed time per point,
including sequence setup and refocus overhead. Scheduled pauses are excluded.
The estimate updates at acquisition boundaries and counts down between them;
variable refocus/CRC time can change it. Without previous timing, an estimate
appears after the first completed block. Stopped/failed scans do not replace the
historical completed-run duration.

When **Use power-calibration minimum and maximum** is checked, the generated
first (minimum-power) point is omitted from acquisition and fitting. For example,
48 intermediate settings generate 50 points and acquire 49. Manual endpoint
scans retain all points. Overall progress uses the reduced acquired-point count.


## SSR readout fidelity tab

This queue tab calibrates **both probe transitions and both prepared inputs**
(four combinations) without power/duration sweeps. It reads SSR, initialization,
CRC and CSR parameters from a captured tracker snapshot. Both initialization and
result SSR pulses use the saved SSR duration; the initialization check probes the
opposite prepared state. The wait between check and result SSR is 300 ns. Each
stage explicitly sets its resolved group powers, respecting the general-power
and CSR-threshold links. The raw memories are init check, result SSR, final CSR.

Choose sweeps, repetitions, PLE refocus and optional initialization/CSR cuts.
The final rule is **SSR count >= ssr.threshold: answer the probed state**;
otherwise answer the opposite state. Cuts are init < ssr.init_threshold and
CSR > the effective csr.csr_threshold. Neither result brightness is discarded.
The table displays correct-assignment probability for each prepared input,
equal-weight balanced fidelity with binomial standard error, and acceptance
relative to raw trials. The matrix columns are prepared e1/e2 and rows are
reported e1/e2; each column sums to one. Histograms include zero-count SSR shots.
Preparation is assumed perfect, so these are operational assignment fidelities.

Only complete, successful acquisitions with both preparations on both transitions
publish a new calibration. The full result and settings are saved with the
calibration run as `ssr_fidelity_result.json` (also `calibration_fit.json`), and
as `snv_ssr_fidelity_calibration.json` in the tracker log folder. Failed/stopped
runs retain the previous latest calibration. The tab can display the last saved
result after reopening and indicates whether current effective tracker settings
match it. Progress/ETA works as for the other calibration tabs.

Every subsequent NuclearOps run freezes the latest calibration at startup and
writes **`ssr_fidelity_calibration.json`** alongside its data. It contains both
matrices, fidelities, counts, timestamp, source run, selected cuts, decision rule,
calibration settings and current run settings. If none exists or it is unreadable,
that status is recorded explicitly. Running experiments keep their original copy.

`matches_tracker_settings` compares resolved powers, durations and thresholds
(including preparation/CRC/CSR context). `parameter_overrides` records differences
from common SSR power/duration sweep axes; `matches_run_settings` includes those
checks. `analysis_rule_matches_calibration`, `selection_matches_calibration` and
`applicability_status` separately flag the familiar three-memory analysis. For
example, a strict `> 1` run threshold is not the calibration's `>= 1` rule.
Unrecognized analysis protocols are marked as requiring review, not assumed
compatible. Matching metadata does not verify arbitrary script-local pulse
arguments, magnetic-field settings, optical drift or sequence history. No automatic
correction is applied to the experiment results.


## Independent microwave pi/2 and pi gate timings

The **MW pi/2 and pi timing calibration** queue tab always acquires both gates,
each from e1 and e2 preparations, at one chosen MW amplitude. It uses the
`MW_pulse_calibration.py` preparation, initialization check, pulse and SSR/CSR
sequence. SSR state and rotation axis can be chosen. PLE refocus, sweeps and
repetitions are local to the queued calibration.

Enter full Rabi periods manually, or check the automatic range. At run start,
the requested MW amplitude is interpolated through the measured tracker Rabi
curve (no amplitude/frequency proportionality is assumed). The estimate is
rounded to the nearest 16 ns full period, and seven periods at -48, -32, -16,
0, +16, +32, +48 ns are acquired. If there is no measured curve, the saved
tracker period is permitted only at its matching saved amplitude. Otherwise
use a manual period list or measure a Rabi amplitude calibration first.
Manual periods must be at least 80 ns, on a 4 ns grid and at least 16 ns apart.
Both prepared inputs are acquired together at each period to reduce drift bias.

The two plots display abs(event-weighted result_0 from init e1 minus that from
init e2), with descriptive standard errors. The selected pi/2 setting minimizes
that contrast; the pi setting maximizes it. Selection uses the measured setting
itself, **not the next overshoot point**. Boundary optima are flagged. This is
population-based calibration, not a complete gate-fidelity estimate; use a local
range around the expected Rabi period because absolute contrast also has maxima
at other complete rotations.

The period parameter is converted to the physical played pulse duration on the
OPX 4 ns grid: floor(period/4/4)*4 for a pi/2 scan, and floor(period/2/4)*4 for a
pi scan. For example a 436 ns period plays 108 ns (pi/2) or 216 ns (pi), rather
than 109 or 218 ns. The preview, selected-result table and saved metadata all
report these **actual** timings. No waveform or pulse-count overhead is included
in the microwave gate duration itself.

On successful completion of both gates, the tracker atomically saves:
- `electron_pi_half_duration` (ns, 4 ns grid)
- `electron_pi_duration` (ns, 4 ns grid)
- `electron_rabi_opx_amp` (the shared measured MW amplitude)

These editable fields are in the tracker's ELECTRON tab. Normal `electron_gate`
calls and DD sequences now use the independent saved durations; they need not
have a 2:1 ratio. The spin-photon script's previous hard-coded pi/2 period was
removed, and the T1 script uses the saved pi duration too. Explicit `duration_ns`
helper overrides remain supported. An explicit `electron_rabi_period` is retained
for legacy calibration sweeps only; it derives/quantizes that scan's duration.
Existing settings files without the new fields are migrated once from their
previous period, preserving the previous physical timings.

The older broad Rabi period/amplitude calibration remains a coarse calibration:
applying it seeds both gate-duration fields from its rounded period. Run the new
gate-timing tab afterward for independent optimization. Changing MW amplitude
later requires appropriate timing calibration at that amplitude.

Full results are saved with the run as `mw_gate_timings.json` and
`calibration_fit.json`, and the latest result as `snv_mw_gate_timings.json` in the
tracker log folder. Interrupted/incomplete scans do not replace gate durations.
Future runs capture the selected gate durations in `setup_parameters.json`.

After the independent gate calibration, the legacy coarse-period field is set
to four times the chosen actual pi/2 duration solely as an auto-scan seed at the
new saved amplitude. Gate generation still uses each independent duration. This
prevents the old amplitude's coarse period being reused if there is no measured
amplitude/Rabi curve. If such a curve exists, automatic centering uses that curve.


## Fine MW-amplitude stage with fixed durations

The gate-timing tab now offers **Automatically queue fine amplitude stage after
timing calibration** (enabled by default in the GUI). After a successful duration
scan has saved both gate timings, the next calibration is queued with those
exact durations and baseline amplitudes. The same sweep count, repetitions, SSR
projection, axis, frequency and PLE choice are used. If intervening queued work
changes either gate setting before the fine stage starts, it refuses the stale
request rather than silently refining another timing. The queue remains serial;
previously queued jobs may run between the stages. The **Queue fine amplitude
stage only** button repeats this stage using the current saved tracker gates.

The fine stage sweeps each gate's MW amplitude independently over a relative
+/-10% range while keeping its duration fixed. For example 80% becomes 72--88%;
94% becomes 84.6--100% because output amplitude is capped at 100%. The baseline
point is always included. The number of points is editable (odd, 5--101; default
21). When capped, points on either side of the baseline need not have the same
spacing. At a 100% baseline the scan is one-sided, 90--100%, without duplicate
settings.

Both preparation states are measured at each setting. The pi/2 choice is the
measured minimum preparation contrast; pi is the maximum, without overshoot.
The plots switch to MW amplitude on the x-axis and report the best amplitudes
with the fixed physical ns durations. Boundary optima are flagged. Progress and
ETA describe each stage separately.

On completion, the tracker saves `electron_pi_opx_amp` and
`electron_pi_half_opx_amp`, alongside the unchanged independent durations. These
editable percentage fields appear in ELECTRON. Normal `sna.electron_gate` calls
use the pi duration/amplitude pair or the pi/2 duration/amplitude pair. An explicit
`electron_rabi_opx_amp` call argument still overrides the per-gate amplitude for
intentional scan scripts. T1's default pi pulse uses the pi-specific amplitude too.
The older common `electron_rabi_opx_amp` is now a coarse/calibration amplitude;
manually changing it alone does not replace the two independently saved gate
amplitudes. A new coarse timing or broad Rabi calibration resets both gate
amplitudes to its shared amplitude, then fine calibration can optimize them again.

Old settings files initialize both new amplitude fields from the previously saved
common amplitude. Existing gate amplitudes are therefore preserved until the
first fine calibration or a manual change. All four gate parameters are captured
in each subsequent run's `setup_parameters.json`.

Fine scan files include `mw_gate_amplitudes.json`, `calibration_fit.json`, and
`fine_amplitude_acquisitions.csv` (with actual MW amplitudes and fixed durations).
The latest accepted result is also saved as `snv_mw_gate_amplitudes.json` in the
tracker log folder. Incomplete/aborted fine scans retain the last gate settings;
if stage 1 succeeded, those stage-1 settings remain usable.


### Compact calibration layout

The MW gate tab keeps amplitude, acquisition size, automatic-period selection,
fine-stage selection and PLE refocus in the main view. The manual period list
appears only when automatic selection is unchecked. **More settings** expands
SSR projection, rotation axis, fine-point count and the fine-only queue button.
The pi/2 and pi graphs occupy separate inner tabs, with both results always shown
in the compact table. Detailed timing grids and definitions are available as
tooltips. Elapsed/remaining time appears when the calibration starts.
