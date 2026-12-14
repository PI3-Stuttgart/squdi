# ADwin fiber-stretcher and Fabry-Perot resource allocation

The shared ADwin must treat these resources as statically reserved for the
two scanners. Runtime checks alone cannot prevent a race between two
independent PCs, so the other PC must also respect this allocation.

## PC prerequisite

The vendor-supplied Python wrapper from `C:\ADwin\Developer\Python` must be
installed in the Qudi environment. This workstation uses ADwin wrapper 0.17.2
and logical device number 1, matching the existing Qudi ADwin modules.

## Scanner allocations

| Resource | Allocation | Purpose |
|---|---:|---|
| Process | 7 (`fiber_stretcher_scan.TB7`) | DAC ramp, ADC acquisition, and PID |
| DAC | Configurable, default 7 | Fiber-stretcher drive, configured hard limit 0-5 V |
| ADC | Configurable, default 5 | Interferometer photodiode voltage |
| `PAR` | 40-57 | Command/status, channels, signature/heartbeat, phase lock, and APD counter status |
| `FPAR` | 40-59 | Scan/PID/filter settings, DAC limits, fitted fringe period, edge margin, dither, and desired slope |
| `DATA` | 40-45 | Ramp, detector scans, controls, fitted phase model, and live status |

| Resource | Allocation | Purpose |
|---|---:|---|
| Process | 11 (`fiber_aom_event.TBA`) | Rising-edge EVENT IN and fast DIO7 blanking |
| Process | 12 (`fiber_aom_timer.TBB`) | 100 us low-priority timer for longer intervals and manual DIO7 control |
| `PAR` | 34 | Manual DIO7 command |
| `PAR` | 35-36 | EVENT IN and timer process signatures |
| `PAR` | 37-39 | AOM state, accepted trigger count, and last DIO7 command |
| `PAR` | 58-59 | AOM blanking active and discard-next detector interval, shared with slot 7 |
| `PAR` | 80 | EVENT IN armed |
| `FPAR` | 36-38 | Trigger delay, AOM off-time, and elapsed state-machine time |
| Physical I/O | EVENT IN, DIO7 | Rising-edge trigger and active-high AOM enable |

| Resource | Allocation | Purpose |
|---|---:|---|
| Process | 8 (`fabry_perot_scan.TB8`) | Cavity-piezo ramp, selectable ADC/APD acquisition, and PID |
| DAC | Configurable, default 8 | Cavity-piezo drive, configured hard limit 0-10 V |
| ADC | Configurable, default 7 | Cavity-transmission photodiode voltage |
| `PAR` | 60-76 | Command/status, channels, peak polarity, and independent detector/APD status |
| `FPAR` | 39, 60-80 | Scan values, peak PID/dither data, three-point samples, and DAC limits |
| `DATA` | 60-64 | Ramp, PD/APD scans, controls, and APD live status |

## Existing allocations found in Qudi

The repository contains process files or process references for slots 1, 2, 3,
4, 5, 6, 8, 9, and 10 (`TB0`). Slots 11 and 12 had no local process artifacts
or configuration references and are reserved for the fiber AOM handler. Slot 7 was unused. The only pre-existing slot-8
artifact is `magnet_control.TB8`; active Qudi magnet code instead explicitly
loads `magnet_control.TB2`, and no source or configuration references the TB8
artifact. Slot 8 is therefore assigned to the Fabry-Perot scanner, while the old
file is left untouched on disk.

Existing shared parameters found in the ADwin-related source are:

- `PAR_1`-`PAR_8`, `PAR_10`, `PAR_20`-`PAR_24`, and `PAR_30`-`PAR_33`
- `FPAR_7`-`FPAR_17`, `FPAR_21`-`FPAR_23`, `FPAR_30`, and `FPAR_32`
- `DATA_1`-`DATA_5`

The attached informal allocation note did not include `FPAR_32` or `DATA_5`.
The scanner and AOM allocations above avoid the other PC's supplied register
map and the uses found in the repository. All scalar indices are at most 80.
The fiber process owns `DATA_40`-`DATA_45`;
`DATA_42[1..8]` stores scan timing, the PID step limit, integration time,
and the fitted offset, amplitude, and target-phase quadratures used by the
universal phase detector. `DATA_42[9]` carries the derivative-only filter cutoff.
`DATA_43[5..8]` reports PID update count, step-limit hits, rail-limit hits, and
the applied derivative cutoff. These fields use the existing slot-7 DATA bank.
`DATA_42[10..11]` sets the differential balance and minimum combined count rate.
`DATA_43[9..13]` reports CNT1/CNT3 rates, raw/filtered normalized difference,
and whether the sample is valid. `DATA_45` stores the differential scan.

The interferometer's `differential` channel uses CNT1 and CNT3, latched together
on the ADwin. The feedback signal is `(N1 - g*N3)/(N1 + g*N3)`, with `g` set by
`differential_balance` in the config. Below `differential_min_rate` combined
counts/s, the PID holds its output and freezes its controller update. The
cavity and interferometer must use the same `counter_enable_mask`, since it
controls the entire counter bank. The supplied mask enables CNT1 and CNT3.
The cavity uses the matching, separate
`DATA_62[1..8]` control block.

The AOM processes only drive DIO7 and leave shared DIO directions unchanged.
Set DIO0-7 as outputs in the shared installation before enabling them.
EVENT IN is a controller-global event source. Reserve it for the AOM while
these processes are enabled.

The GUI displays nanoseconds, while the configuration and FPAR timings are
in seconds. The default rising edge uses the immediate trigger path and a
nominal 1,000 ns low pulse. Short waits up to 10 us use the T11 CPU timer in
10 ns increments with a 100 ns minimum. Physical edges include software
and I/O overhead. Intervals above 10 us use the 100 us background timer,
which adds polling latency. A short pulse leaves the PID detector interval
in use. For longer blanking, slot 7 holds its PID state and drops the first
detector interval after DIO7 returns high.

## PID allocation and behavior

| Parameter | Purpose |
|---|---|
| `FPAR_40` | Current/last DAC output voltage |
| `FPAR_42` | Latest photodiode input voltage |
| `FPAR_44` | Proportional gain |
| `FPAR_45` | Integral gain |
| `FPAR_46` | Derivative gain |
| `FPAR_47` | Photodiode-voltage setpoint |
| `FPAR_48` | PID update rate, 1-10000 Hz |
| `FPAR_49` | Current PID error |
| `FPAR_50` | Photodiode low-pass filter cutoff in Hz |
| `FPAR_51` | Filtered photodiode voltage used by the PID |
| `FPAR_52` | Automatic-relock voltage ramp rate in V/s |
| `FPAR_53` | Minimum ramp travel before accepting a new crossing |
| `FPAR_54` | Configured minimum DAC voltage |
| `FPAR_55` | Configured maximum DAC voltage |
| `FPAR_56` | Fitted fringe period in volts |
| `FPAR_57` | Configurable voltage-edge margin |
| `FPAR_58` | Dither amplitude for derivative locking near extrema |
| `FPAR_59` | Desired fitted fringe slope for derivative locking |

The Fabry-Perot common fields use the same layout offset by 20 and extend the
bank for peak locking. `FPAR_73` is the local peak-search half-width,
`FPAR_76` is the selected/current peak-center voltage,
`FPAR_77` the dither amplitude, `FPAR_78` the measured curvature, and
`FPAR_79`, `FPAR_80`, and `FPAR_39` the `V-A`, center, and `V+A` detector samples. `PAR_71`
sets detector polarity. Cavity `PAR_72` selects PD/APD, `PAR_73` selects the
counter, `PAR_74` stores its enable mask, and `PAR_75` reports counter status;
`DATA_63` contains live APD values and `DATA_64` contains the APD scan trace.
Its program signature is 805407; the fiber-stretcher
signature is 705415.

`PAR_49` enables automatic relocking and `PAR_50` reports its current ramp
direction. ADwin state 3 means PID active, state 4 means legacy crossing relock, state 5
means relock failure, and state 7 is a smooth transfer to an equivalent phase point.

The PID calculation, ADC read, and DAC update execute inside process 7 for the
fiber stretcher and process 8 for the Fabry-Perot cavity. Qudi only changes
settings and polls display values, so PC timing is not part of either feedback
loop. Disabling the cavity lock holds its current center voltage. Deactivating
either Qudi hardware module commands 0 V before stopping only its own process.

The configured default PID update rate is 20 Hz and the default display/input
filter cutoff is 2 Hz. The cutoff must be at least 0.1 Hz and no greater than
half the update rate. Raw scan samples remain unfiltered. The fiber level lock
uses its filtered value for feedback; the cavity peak lock uses the settled
three-point samples for its slope and filters the center sample for display.

A completed full-fringe scan is fitted to a sinusoid. The GUI phase convention
is 0 degrees at maximum transmission, 90 degrees on the falling mid-fringe,
180 degrees at minimum, and 270 degrees on the rising mid-fringe. It selects
the equivalent requested phase nearest the green cursor but inside the chosen
edge margin. Direct phase locking uses the normalized detector level where
the fringe slope is at least half the quadrature slope. Near extrema it
uses the local two-point dither error. Both feedback paths run on the ADwin.

The direct-phase fit starts from the live-tuned quadrature gains
`P = 0.050`, `I = 0.115`, and `D = 0.16160282` at a 0.40615 V fringe period.
It scales all three gains by the fitted period divided by 0.40615 V. The
error and derivative filter cutoffs start at 0.70 Hz and 0.30 Hz respectively,
each capped at one quarter of the PID update rate. Dithered phase fits use
the GUI bandwidth, loop gain, and dither size controls.

### Observed APD lock settings (2026-12-08)

The direct-phase APD lock ran with P = 0.02731545, I = 0.17303261, and
D = 0.19522881. The update rate was 20 Hz, the error filter was 0.40 Hz,
the derivative filter was 0.30 Hz, and the maximum correction was
0.011 V/update. The fitted period was 0.4107 V (R² = 0.992), the detector
reference was 773,879 counts/s, and the reported optimizer score was
0.06058. The optimizer used 5% variation, 30 s evaluation, 10 s settling,
and up to five rounds. Treat this as a reference for the next comparison.

### Relock behavior and future improvement

When the controlled voltage enters the configured edge margin, process 7 ramps
at the configured relock rate by exactly one fitted fringe period toward an
equivalent phase point, resets the integrator, and resumes the same lock model.
There is no rail-to-rail voltage step. ADwin state 7 and the Qudi
`relocking` state report this transfer, while `PAR_52` counts completed
transfers.

Future improvement: choose the equivalent fringe nearest the midpoint of the
allowed DAC range, within the edge margins, and ramp there by a whole number of
fitted fringe periods. The observed GUI settings of 0.350 V/s relock ramp and
5.00 V minimum travel are recorded for reference. Minimum travel applies to
the fallback crossing search; it does not choose the phase-transfer destination.

The GUI's cursor-setpoint button uses the photodiode sample from the completed
scan point nearest the voltage cursor. It does not substitute the current live
ADC value.

## Fabry-Perot maximum-transmission lock

The Fabry-Perot GUI cursor selects a particular resonance from a completed
scan. It selects the nearest local peak, records that peak's piezo voltage and
transmission, and estimates its FWHM. From the measured linewidth it fills
conservative starting values `P = 0.01*FWHM^2`, `I = 10*P`, `D = 0`, and a
dither amplitude of approximately `0.1*FWHM` at 20 Hz with a 2 Hz input filter.
If a reliable linewidth cannot be found, the selected voltage is still used but
the existing manual gains are retained. Enabling the lock first slews smoothly
from the scan endpoint to the selected voltage using the configured capture
ramp, then starts a small three-point dither entirely inside process 8.

For each PID update, the ADwin measures transmission at `V-A`, `V`, and `V+A`.
The normalized slope error is proportional to `(T_plus - T_minus)/(2*A)`, and
the curvature is proportional to `T_plus + T_minus - 2*T_center`. The PID drives
the slope to zero; negative polarity-corrected curvature identifies a maximum.
The default `pid_peak_polarity: 1` assumes larger ADC voltage means greater
transmission. Set it to `-1` for an inverting photodiode amplifier. The dither
amplitude, gains, update rate, and capture slew rate remain configurable.
The local acquisition half-width is limited to 40% of the distance to the
nearest detected neighboring peak, preventing the search from selecting a
stronger adjacent resonance.

Before enabling the dither PID, process 8 ramps to the edge of a local window
around the cursor-selected voltage, sweeps it at 0.05 V/s, and records the
largest transmission. It then returns smoothly to that measured maximum,
settles for 0.2 s, and starts the three-point lock. This compensates the common
shift between a moving piezo scan and the subsequently held piezo voltage.

Both scanner GUIs display scan rate in V/s and accept 0.001-2.000 V/s. During a
scan, processes 7 and 8 run a 10 kHz internal voltage ramp and record a sample
whenever they reach the next requested scan point. Changing resolution therefore
changes sampling density, not the requested piezo slew rate. Before recording,
the output approaches the first point with a smooth 2 V/s ramp so a deliberately
slow scan does not appear frozen while returning from the previous endpoint.
Both scanner logic instances default to one completed sweep; the existing
repeat-count control can still request additional sweeps explicitly.

The scan-start acknowledgement and completed-short-scan handling are implemented
in the shared Python hardware class, so they apply equally to the fiber stretcher
and Fabry-Perot cavity. Peak acquisition, three-point dither, and maximum-transmission locking remain
Fabry-Perot-only. The fiber stretcher uses its separate sinusoidal phase fit,
level/derivative model selection, and fitted-period phase-transfer state machine.

At scan start, each ADwin process saves the voltage selected by the green target
line. After acquiring the final point it slews back to that saved voltage at
2 V/s before reporting the scan complete. While either PID is capturing or
locked, the GUI subdues the stored scan trace and target line and overlays a
labeled orange marker at the live DAC output voltage.

## Shared-device safety rules

- Never call `boot_adwin()` from either scanner module.
- Fabry-Perot activation uses strict verification and refuses to replace an
  already-running process in slot 8.
- Do not inspect or block on slot 9 at activation. The operator is responsible
  for ensuring that `control_analog_out.TB9` does not write the configured DAC.
- Each module stops or clears only the process slot that it owns.
- Qudi atomically claims counter inputs when they are selected for live
  counting, and ADC inputs when a lock starts. The differential channel claims
  both CNT1 and CNT3. The cavity can use its photodiode with this channel selected.
- The other PC must not use slots 7 or 8, the configured DAC/ADC channels, or
  either reserved parameter/DATA bank. The operator is responsible for channel
  allocation.
- `fiber_stretcher_scan.bas` is compiled offline for ADwin Gold II / T11 as
  `fiber_stretcher_scan.TB7`. Compilation does not contact the controller.
- Fabry-Perot loading, starting, stopping, and clearing are restricted to slot
  8; fiber-stretcher operations remain restricted to slot 7.
- Actual ADwin load/start communication failures for the module's own reserved
  process slot still abort activation.

For this workstation, `verify_process_slot_status: false` skips only the
unreliable `Process_Status(7)` calls. Slot 7 is exclusively reserved for the
fiber stretcher. Loading or starting failures still abort activation, and Qudi
verifies the exact slot-7 image using program signature 705415 plus a changing
heartbeat. No slot-9 status or DAC-ownership check is performed.

The repository's current `qinu.cfg` still starts `AO_Adwin` through `AO_gui` and
the process-setpoint combiner. `AO_Adwin` loads `control_analog_out.TB9`, whose
current source controls both DAC 7 and DAC 8. The scanner modules deliberately do not enforce ownership of those channels;
the operator must configure slot 9 so it does not write the DAC assigned to an
active scanner.
