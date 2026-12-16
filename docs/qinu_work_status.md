# Qinu Work Status

Work on `qinu-nuclearops-cleanup`, based on `DEV-001/TransitionTracker`. The cleanup scope is `src/qudi/UserScripts/Qinu/` and the shared queue, storage, and analysis code these scripts use.

## Implemented

- `854a7012` migrated all 36 Qinu scripts to `prepare_measurement()`. The queue starts the worker and keeps the existing `run_fun` entry point available for other script folders. [Scheduler workflow](qinu_measurement_queue.md)
- `aadde85d` added a `MEASUREMENT_STORAGE` declaration to each Qinu script. The standard writer handles Raw-HOM and histogram capture with shared block metadata. Shot histograms can reference the regular trace file for gate counts. Existing readers support legacy run folders and file layouts. [Storage formats](qinu_special_recordings.md)

## Decisions and open checks

- The HDF5 redesign is deferred. Keep the existing results and trace formats while working on Qinu. Home-built copies of the lab environment still need validation on each target platform. [Local setup](qinu_local_development.md)
- Verify a live histogram acquisition and a Raw-HOM acquisition on the lab system before relying on the new recorder for production data. Check an existing reader against the new output, including attempt counts, per-gate counts where available, and aborted blocks. Self-HOM progress markers count attempts and carry no SSR or CSR counts.
- At the storage change, 18 targeted offline tests passed. The broader suite passed 83 of 84 tests. The missing `spin_photon_window_bars.pdf` reproduced on the preceding revision. Three other existing calibration-settings assertions concern the SSR threshold, a pulse-local power write, and a shared analysis setting.
- The cloud's Python 3.9 environment lacked `qutip` for Qt integration and cannot parse the current OPX utility's `match` statement. Live OPX or Time Tagger operation has not been validated in the cloud.
