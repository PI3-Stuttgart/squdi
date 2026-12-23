# Qinu Work Status

Work on `qinu-nuclearops-cleanup`, based on `DEV-001/TransitionTracker`. The cleanup scope is `src/qudi/UserScripts/Qinu/` and the shared queue, storage, and analysis code these scripts use.

## Implemented

- `854a7012` migrated all 36 Qinu scripts to `prepare_measurement()`. The queue starts the worker and keeps the existing `run_fun` entry point available for other script folders. [Scheduler workflow](qinu_measurement_queue.md)
- `aadde85d` added a `MEASUREMENT_STORAGE` declaration to each Qinu script. The standard writer handles Raw-HOM and histogram capture with shared block metadata. Shot histograms can reference the regular trace file for gate counts. Existing readers support legacy run folders and file layouts. [Storage formats](qinu_special_recordings.md)
- `97ee82fb` moved the stop event into the scheduler, removed the blocking queue loop, and made job finalization idempotent. After merging the storage policy, the scheduler checks for Stop after applying that policy and before launching the worker. [Scheduler workflow](qinu_measurement_queue.md)
- The scheduler waits for the previous worker after reactivation and removes the same pending job from the table and the execution queue. NuclearOps checks for Stop during worker startup and reports early initialization failures. [Scheduler workflow](qinu_measurement_queue.md)

## Decisions and open checks

- The HDF5 redesign is deferred. Keep the existing results and trace formats while working on Qinu. Home-built copies of the lab environment still need validation on each target platform. [Local setup](qinu_local_development.md)
- Verify a live histogram acquisition and a Raw-HOM acquisition on the lab system before relying on the new recorder for production data. Check an existing reader against the new output, including attempt counts, per-gate counts where available, and aborted blocks. Self-HOM progress markers count attempts and carry no SSR or CSR counts.
- At the storage change, 18 targeted offline tests passed. The broader suite passed 83 of 84 tests. The missing `spin_photon_window_bars.pdf` reproduced on the preceding revision. Three other existing calibration-settings assertions concern the SSR threshold, a pulse-local power write, and a shared analysis setting.
- After merging the scheduler and storage changes, 25 targeted offline tests passed, including every Qinu script's dispatch hook and Stop during storage policy application. The local runtime lacked SciPy, Matplotlib, and PySide2 for the remaining HOM, notebook, and Qt integration checks.
- The cloud's Python 3.9 environment lacked `qutip` for Qt integration and cannot parse the current OPX utility's `match` statement. Live OPX or Time Tagger operation has not been validated in the cloud.
- Offline regressions cover Stop during OPX and counter setup, reactivation while a worker is alive or loading a follow-up, concurrent queue updates and removal, and worker initialization errors. The scheduler suite passed 27 tests in the x86 Conda environment, including two headless Qt signal tests. The native Conda environment passed 11 recording tests. Full Qt lifecycle, OPX interruption, and Time Tagger cleanup still need lab validation.
