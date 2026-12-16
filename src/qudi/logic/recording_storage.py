"""Storage policy and file lifecycle for Qinu acquisitions."""

from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import Optional, Tuple
from uuid import uuid4

import numpy as np

from qudi.logic.deferred_recordings import atomic_json, recording_directory
from qudi.logic.transition_tracker_settings import SetupSnapshot


@dataclass(frozen=True)
class MeasurementStorage:
    """Run-specific overrides. None inherits the existing Qudi settings."""

    trace: Optional[str] = None
    histogram: Optional[str] = None
    raw_timetags: Optional[bool] = None
    histogram_labels: Tuple[str, ...] = ()

    def apply(self, measurement):
        if self.trace is not None:
            snapshot = measurement.setup_parameters.to_dict()
            modes = {
                "external": (True, False, False),
                "embedded": (False, False, False),
                "sparse": (False, True, False),
                "omit": (False, False, True),
                "summary": (True, False, True),
            }
            efficient, sparse, omit = modes[self.trace]
            snapshot["measurement"].update(
                save_trace_efficient=efficient, save_smartly=sparse, no_trace=omit
            )
            measurement._setup_parameters = SetupSnapshot(snapshot)
            measurement.omit_progress_trace = self.trace == "summary"
        if self.histogram is not None:
            measurement.use_hist, measurement.histogram_per_acquisition = {
                "off": (False, False),
                "run": (True, False),
                "acquisition": (True, True),
            }[self.histogram]
            measurement.histogram_filename_labels = self.histogram_labels
        if self.raw_timetags is not None:
            measurement.save_hist_timetags = self.raw_timetags


def new_recording(root, kind, metadata, detectors, reference, begin, end):
    """Describe the block without creating any files."""
    path = recording_directory(root, kind) / (uuid4().hex + ".ttbin")
    channels = {
        "detectors": list(map(int, detectors)),
        "reference": int(reference),
        "gate_start": int(begin),
        "gate_stop": int(end),
    }
    return path, dict(metadata, recording_version=1, block_id=path.stem,
                      channel_roles=channels, time_unit="ps", status="recording",
                      conversion_status="pending")


def start_timetags(session, token, path, metadata):
    """Publish an in-progress sidecar before starting the raw stream."""
    path.parent.mkdir(parents=True, exist_ok=True)
    atomic_json(path.with_suffix(".json"), metadata)
    roles = metadata["channel_roles"]
    session("tags_start", token, filename=str(path), channels=[
        *roles["detectors"], roles["reference"], roles["gate_start"], roles["gate_stop"]
    ])


def finish_recording(path, metadata, complete, expected_shots, *, counts=None,
                     write_sidecar=True):
    """Publish completion only after a closed stream and any gate counts exist."""
    if counts is not None:
        target = path.with_suffix(".counts.npy")
        temporary = target.with_suffix(".npy.tmp")
        try:
            with temporary.open("wb") as stream:
                np.save(stream, counts, allow_pickle=False)
            temporary.replace(target)
        finally:
            temporary.unlink(missing_ok=True)
    metadata.update(status="complete" if complete else "interrupted",
                    conversion_status="pending" if complete else "not_eligible")
    if expected_shots is not None:
        metadata["expected_shots"] = expected_shots
    if write_sidecar:
        atomic_json(path.with_suffix(".json"), metadata)


def start_hom_recording(owner, metadata, detectors, reference, begin, end, *, raw, pairs):
    """Start the requested HOM outputs under one block ID."""
    if not raw and pairs is None:
        raise ValueError("Enable SAVE_ONLINE_PAIRS or SAVE_RAW_CLICKS")
    path, metadata = new_recording(owner.save_dir, "hom", metadata,
                                   detectors, reference, begin, end)
    owner._hom_raw_active = owner._hom_pairs_active = False
    owner._hom_pair_file = recording_directory(owner.save_dir, "pairs") / (path.stem + ".npz")
    metadata.update(save_online_pairs=pairs is not None, save_raw_clicks=raw)
    session = owner._histogram_logic.histogram_session
    token = owner._histogram_owner_token
    try:
        if pairs is not None:
            session("pairs_start", token, options=dict(
                pairs, detector_channels=detectors, reference_channel=reference,
                begin_channel=begin, end_channel=end
            ))
            owner._hom_pairs_active = True
        if raw:
            start_timetags(session, token, path, metadata)
            owner._hom_raw_active = True
    except Exception:
        if owner._hom_pairs_active:
            session("pairs_stop", token)
            owner._hom_pairs_active = False
        raise
    return path, metadata, monotonic()


def finish_hom_recording(owner, recording, complete, *, skip_stream_errors, error_limit):
    if recording is None:
        return
    path, metadata, started = recording
    session = owner._histogram_logic.histogram_session
    token = owner._histogram_owner_token
    engine = None
    try:
        if getattr(owner, "_hom_pairs_active", False):
            engine = session("pairs_stop", token)
            owner._hom_pairs_active = False
    finally:
        if getattr(owner, "_hom_raw_active", False):
            session("tags_stop", token)
            owner._hom_raw_active = False
    metadata["duration_s"] = monotonic() - started
    expected = int(np.asarray(owner.ana_trace.trace).size) if complete else None
    finish_recording(path, metadata, complete, expected,
                     write_sidecar=metadata.get("save_raw_clicks", True))
    if engine is None:
        return
    pair_meta = engine.finish(owner._hom_pair_file, metadata, complete)
    atomic_json(owner._hom_pair_file.with_suffix(".json"), pair_meta)
    if not complete:
        return
    if pair_meta["status"] == "complete":
        owner._hom_invalid_streak = 0
        return
    owner._hom_invalid_streak = getattr(owner, "_hom_invalid_streak", 0) + 1
    message = f"Online HOM block excluded ({owner._hom_pair_file.name}): {pair_meta.get('error')}"
    recoverable = bool(engine.error and engine.error.startswith("TimeTagger error/overflow/missed events"))
    if skip_stream_errors and recoverable and owner._hom_invalid_streak < error_limit:
        owner.queue.log.warning(message + "; starting next block with fresh attempt assignment")
        return
    raise RuntimeError(message)


def histogram_acquisition_path(owner, block_id):
    labels = []
    for key in getattr(owner, "histogram_filename_labels", ()):
        value, = owner.current_iterator_df[key].unique()
        if key == "sweeps":
            labels.append(f"sweep_{int(value):03d}")
        elif key == "init_state":
            labels.append(f"init_{value}")
        else:
            raise ValueError(f"Unknown histogram filename label {key!r}")
    return recording_directory(owner.save_dir, "histogram") / "_".join([*labels, block_id])
