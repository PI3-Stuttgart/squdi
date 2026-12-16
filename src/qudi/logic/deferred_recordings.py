"""On-demand conversion of closed TimeTagger recordings; no hardware activation.

Completion sidecars are published only after writer stop and required count saves.
Locks are OS-held (released on process exit); persistent lock files are harmless.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import importlib.util
import json
import os
from pathlib import Path
import numpy as np


def recording_directory(root, kind):
    """Resolve the existing Qinu run directories for writers and readers."""
    return Path(root) / {
        "hom": "hom_raw", "pairs": "hom_pairs",
        "shot": "histogram_shots", "histogram": "histogram_acquisitions",
    }[kind]


def recording_metadata(path, *, archive=None):
    """Load embedded or sidecar metadata and identify legacy blocks by filename."""
    path = Path(path)
    if archive is not None:
        metadata = json.loads(str(archive["metadata_json"]))
    elif path.suffix == ".npz":
        with np.load(path, allow_pickle=False) as archive:
            metadata = json.loads(str(archive["metadata_json"]))
    else:
        metadata = json.loads(path.with_suffix(".json").read_text(encoding="utf-8"))
    metadata.setdefault("block_id", path.stem)
    return metadata


def gate_counts_path(raw, metadata):
    """Resolve the shared trace in a run or the legacy block-local counts."""
    raw = Path(raw)
    if "trace_reference" not in metadata:
        return raw.with_suffix(".counts.npy")
    root = raw.resolve().parent.parent
    counts = (root / metadata["trace_reference"]).resolve()
    if counts.parent != root / "traces" or counts.suffix != ".npy":
        raise ValueError(f"{raw.name}: invalid gate count trace reference")
    return counts


def load_gate_counts(raw, metadata):
    return np.load(gate_counts_path(raw, metadata), allow_pickle=False, mmap_mode="r")


def atomic_json(path, metadata):
    path=Path(path);temporary=path.with_name(path.name+'.tmp')
    def encode(value):
        if isinstance(value,np.ndarray):return value.tolist()
        if isinstance(value,np.generic):return value.item()
        if isinstance(value,Path):return str(value)
        raise TypeError(f'Cannot encode {type(value).__name__}')
    try:
        temporary.write_text(json.dumps(metadata,default=encode,indent=2),encoding='utf-8')
        os.replace(temporary,path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def conversion_lock(raw):
    """Nonblocking process lock; never steal an active conversion's lock."""
    lock=Path(raw).with_suffix('.conversion.lock')
    with lock.open('a+b') as stream:
        stream.seek(0,os.SEEK_END)
        if not stream.tell():stream.write(b'0');stream.flush()
        stream.seek(0);acquired=False
        try:
            if os.name=='nt':
                import msvcrt
                try:msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1);acquired=True
                except OSError:pass
            else:
                import fcntl
                try:fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB);acquired=True
                except BlockingIOError:pass
            yield acquired
        finally:
            if acquired:
                stream.seek(0)
                if os.name=='nt':msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
                else:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)


def _helper(name):
    # File loading also works in analysis-only environments without qudi/Qt.
    spec=importlib.util.spec_from_file_location('deferred_'+name,Path(__file__).with_name(name+'.py'))
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    return module


def _validate_archive(path,kind,expected_shots=None):
    with np.load(path,allow_pickle=False) as z:
        meta=json.loads(str(z['metadata_json']))
        wanted='self-hom-two-detector' if kind=='hom' else 'nuclearops-shot-histogram'
        if meta.get('format')!=wanted or meta.get('status')!='complete':
            raise ValueError(f'{path.name}: not a complete {wanted} archive')
        if expected_shots is not None and int(meta['shots'])!=int(expected_shots):
            raise ValueError(f'{path.name}: compact/raw shot counts disagree')
    return meta


def convert_recording(raw,metadata=None,*,kind='hom',reader_factory=None,
                      exclude_ambiguous_references=False):
    """Convert one closed recording atomically, retaining raw data and sidecars.

    Returns existing/converted/busy/skipped. A failed conversion raises, with
    original data untouched. Never treats recording/interrupted data as complete.
    """
    raw=Path(raw);destination=raw.with_suffix('.npz')
    meta=(recording_metadata(raw)
          if metadata is None else dict(metadata))
    if meta.get('status')!='complete':return dict(raw=str(raw),status='skipped',reason=meta.get('status'))
    expected=meta.get('expected_shots')
    if destination.exists():
        _validate_archive(destination,kind,expected)
        return dict(raw=str(raw),file=str(destination),status='existing')
    with conversion_lock(raw) as acquired:
        if not acquired:return dict(raw=str(raw),status='busy',reason='Another process is converting this recording')
        if destination.exists():
            _validate_archive(destination,kind,expected)
            return dict(raw=str(raw),file=str(destination),status='existing')
        if not raw.exists():raise FileNotFoundError(raw)
        if kind=='hom':
            if expected is None:
                raise ValueError(f'{raw.name}: expected_shots missing; cannot safely infer counter completion')
            converter=_helper('self_hom_analysis').compact_recording
            output=converter(raw,meta,expected_shots=int(expected),reader_factory=reader_factory)
        elif kind=='shot':
            trace=load_gate_counts(raw,meta)
            converter=_helper('shot_histogram').compact_recording
            output=converter(raw,trace,meta,reader_factory=reader_factory,retain_raw=True,
                exclude_ambiguous_references=exclude_ambiguous_references)
        else:raise ValueError('kind must be hom or shot')
        _validate_archive(output,kind,expected)
        return dict(raw=str(raw),file=str(output),status='converted')


def prepare_recordings(data_dir,*,kind='hom',matched_only=False,interferometer_delay_ns=56.,
                       reference_tolerance_ns=.5,mode=None,spacing_ns=None,power_nw=None,
                       reader_factory=None,strict=True,exclude_ambiguous_references=False):
    """Freeze completed-file discovery, then convert missing blocks sequentially.

    Files published after discovery belong to the next analysis run. Existing NPZ
    archives remain supported without raw files. Errors/busy blocks are explicit.
    """
    directory = recording_directory(data_dir, kind)
    started=datetime.now(timezone.utc).isoformat()
    archives=sorted(directory.glob('*.npz'))
    sidecars=sorted(directory.glob('*.json'))
    def wanted(meta):
        if meta.get('status')!='complete':return False
        if kind!='hom':return True
        spacing=float(meta['pulse_spacing_ns'])
        if matched_only and abs(spacing-interferometer_delay_ns)>reference_tolerance_ns:return False
        if spacing_ns is not None and not np.isclose(spacing,float(spacing_ns)):return False
        if mode is not None and meta.get('acquisition_mode','signal')!=mode:return False
        power=meta.get('scan_rows',[{}])[0].get('Laser_620_pi_power')
        return power_nw is None or (power is not None and np.isclose(float(power),power_nw))
    # Read all completion states BEFORE doing potentially lengthy conversions.
    ready=[];rows=[];files=set()
    for sidecar in sidecars:
        try:
            meta=recording_metadata(sidecar)
            if wanted(meta):ready.append((sidecar.with_suffix('.ttbin'),meta))
        except Exception as error:rows.append(dict(raw=str(sidecar),status='failed',error=str(error)))
    for file in archives:
        try:
            meta=recording_metadata(file)
            if wanted(meta):
                _validate_archive(file,kind)
                files.add(file)
        except Exception as error:rows.append(dict(raw=str(file),status='failed',error=str(error)))
    for raw,meta in ready:
        try:
            result=convert_recording(raw,meta,kind=kind,reader_factory=reader_factory,
                exclude_ambiguous_references=exclude_ambiguous_references)
            rows.append(result)
            if 'file' in result:files.add(Path(result['file']))
        except ImportError as error:
            files.discard(raw.with_suffix('.npz'))
            rows.append(dict(raw=str(raw),status='failed',error=str(error)+
                '; conversion requires the TimeTagger Python package in this notebook environment'))
        except Exception as error:
            files.discard(raw.with_suffix('.npz'))
            rows.append(dict(raw=str(raw),status='failed',error=str(error)))
    failures=[r for r in rows if r['status']=='failed']
    if strict and failures:
        raise RuntimeError('Deferred conversion failed; raw files retained. '+
            ' | '.join(f"{Path(r['raw']).name}: {r['error']}" for r in failures))
    for file in sorted(files):
        if not any(r.get('file')==str(file) for r in rows):rows.append(dict(file=str(file),status='existing'))
    return dict(files=sorted(files),records=rows,snapshot_utc=started,
        converted=sum(r['status']=='converted' for r in rows),
        existing=sum(r['status']=='existing' for r in rows),
        busy=sum(r['status']=='busy' for r in rows),failed=len(failures))
