from pathlib import Path
p=Path('logic/snv_calibration.py');s=p.read_text(encoding='utf-8');s+='''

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
''';p.write_text(s,encoding='utf-8')
p=Path('logic/snv_calibration_nops.py');s=p.read_text(encoding='utf-8');s=s.replace('fit_optical_power_sine\n','fit_optical_power_sine, CalibrationRunProgress\n',1)
s=s.replace('        self.kind, self.script_path = kind, script_path','        self.kind, self.script_path = kind, script_path\n        self._run_progress = None',1)
s=s.replace('    def start_calibration(self, abort, queue, **options):','''    def report_data_progress(self, phase, **values):
        super().report_data_progress(phase, **values)
        if self._run_progress is not None:
            self.emit(progress=self._run_progress.update(phase, self.number_of_simultaneous_measurements))

    def _begin_run_progress(self):
        if not hasattr(self, "expected_rows"):
            return
        self._timing_path = os.path.join(self.queue.tt.log_folder,"snv_calibration_runs",self.kind,"calibration_timing.json")
        previous = None
        try:
            with open(self._timing_path,encoding="utf-8") as stream:
                previous = float(json.load(stream)["seconds_per_trial"])
            if not np.isfinite(previous) or previous<=0:
                previous = None
        except (OSError,ValueError,KeyError,TypeError):
            pass
        self._run_progress = CalibrationRunProgress(self.expected_rows,self._progress_repetitions,previous)

    def _save_run_timing(self):
        if self._run_progress is None:
            return
        snapshot = self._run_progress.snapshot()
        elapsed = snapshot["elapsed_seconds"]
        # Only successful complete scans replace the historical duration estimate.
        payload = dict(seconds_per_trial=elapsed/(self.expected_rows*self._progress_repetitions),
                       total_seconds=elapsed,total_rows=self.expected_rows,repetitions=self._progress_repetitions)
        try:
            os.makedirs(os.path.dirname(self._timing_path),exist_ok=True)
            with open(self._timing_path+".tmp","w",encoding="utf-8") as stream:
                json.dump(payload,stream,indent=2)
            os.replace(self._timing_path+".tmp",self._timing_path)
        except OSError:
            self.queue.log.warning("Could not save calibration duration estimate",exc_info=True)

    def start_calibration(self, abort, queue, **options):''',1)
s=s.replace('        repetitions = int(options.get("repetitions", 200))','        repetitions = int(options.get("repetitions", 200))\n        self._progress_repetitions = repetitions\n        self._run_progress = None',1)
s=s.replace('    def run_measurement(self, abort, **kwargs):\n        self.emit(status="Acquiring", clear=True)','''    def run_measurement(self, abort, **kwargs):
        self._begin_run_progress()
        self.emit(status="Acquiring", clear=True,
                  **({"progress": self._run_progress.snapshot()} if self._run_progress else {}))''',1)
s=s.replace('            self.state = "run"\n            frame = self.data.df','''            self.state = "run"
            if self._run_progress is not None:
                self.emit(progress=self._run_progress.update("fitting",0))
            frame = self.data.df''',1)
s=s.replace('                json.dump(summary, stream, indent=2)\n        except Exception as exc:', '''                json.dump(summary, stream, indent=2)
            self._save_run_timing()
            if self._run_progress is not None:
                self._run_progress.completed = self.expected_rows
                self.emit(progress=self._run_progress.update("complete",0))
        except Exception as exc:''',1)
# Mocked superclass runs in old tests may not configure repetitions/history.
s=s.replace('        if not hasattr(self, "expected_rows"):\n            return','        if not hasattr(self, "expected_rows") or not hasattr(self, "_progress_repetitions"):\n            return',1)
# Aborted mocked acquisitions should explicitly close their progress too.
s=s.replace('                self.emit(status="Stopped; calibration unchanged")\n                return\n            self.state', '''                if self._run_progress is not None:
                    self.emit(progress=self._run_progress.update("stopped",0))
                self.emit(status="Stopped; calibration unchanged")
                return
            self.state''',1)
p.write_text(s,encoding='utf-8')
