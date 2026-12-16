# Qinu Measurement Queue

## Running a measurement

In the Qudi Queue GUI, select the `src/qudi/UserScripts/Qinu/` folder, add the desired script, and start the queue. With the queue running, its timer picks up the next job when the current measurement and its worker have finished. All Qinu measurement scripts use the preparation hook, including jobs added from SnV calibration tabs.

## How the queue starts a script

1. The scheduler takes the next job and refreshes the script or its OPX pulse helpers as needed.
2. The scheduler calls `prepare_measurement(queue=..., **options)`. The hook configures the module's `nuclear` object and leaves worker startup to the scheduler. For example, Rabi captures the current setup parameters, configures the gated counter, and sets the scan and sequence builder. SnV calibration scripts forward the GUI options to `SnVCalibration.configure()`.
3. If no stop is pending, the scheduler starts `nuclear.run(abort)` with the queue's stop event. The existing NuclearOps worker handles acquisition, analysis, and saving.

Qinu keeps the existing scan definitions, QUA sequences, and storage formats. Preparation can still configure instruments. For example, `ODMR_SnV_SMIQ.py` enables the SMIQ continuous-wave output before acquisition. The scheduler still supports `run_fun(abort, queue=..., **options)` for legacy scripts in other folders.

## Stopping and checking locally

**Stop** sets the scheduler's abort event and clears waiting jobs on the next timer tick. A stop detected during preparation prevents the worker from starting. The scheduler keeps a running job active until its worker exits, including any fitting or saving after acquisition reports idle. It then removes the job from the queue and records it in the history once. Deactivating the scheduler clears its queue and records any active job while the worker exits cooperatively.

Run the scheduler regression tests from the repository root with `python -m unittest discover -s src/qudi/tests -p test_qinu_queue_dispatch.py`. These tests use substitutes for lab hardware. Validate acquisition on the OPX separately.

See [Qinu special recordings](qinu_special_recordings.md) for the Self-HOM, Time Tagger, and histogram outputs.
