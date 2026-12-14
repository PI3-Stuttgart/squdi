"""Readout progress towards the next NuclearOps data update."""
from PySide2 import QtCore, QtWidgets


class AcquisitionProgressBar(QtWidgets.QProgressBar):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setMinimumWidth(400)
        self.setRange(0, 1000)
        self.setValue(0)
        self.setFormat("Next data update: idle")
        self.setToolTip(
            "Progress within the current acquisition block, not the whole experiment. "
            "Uses the same filled-entry estimate as the terminal; trailing zero-count "
            "readouts can make it lag. Completion is confirmed by the counters.")
        self._phase = "idle"

    @QtCore.Slot(object)
    def update_progress(self, payload):
        phase = payload["phase"]
        if self._phase == "failed" and phase == "stopped":
            return
        self._phase = phase
        self.setRange(0, 1000)
        if phase == "acquiring":
            completed = max(0, int(payload.get("completed", 0)))
            total = max(0, int(payload.get("total", 0)))
            completed = min(completed, total)
            self.setValue(round(1000 * completed / total) if total else 0)
            prefix = "~" if payload.get("estimated") else ""
            self.setFormat(f"Next data: %p% | {prefix}{total-completed:,} / {total:,} readouts remaining")
        elif phase == "processing":
            self.setValue(1000)
            self.setFormat("Readouts complete; processing data...")
        elif phase == 'stopping_acquisition':
            self.setValue(1000)
            self.setFormat('Readouts complete; stopping pulse sequence...')
        elif phase == "data_arrived":
            self.setValue(1000)
            self.setFormat("New data arrived")
        elif phase == "preparing":
            self.setValue(0)
            self.setFormat("Preparing next data block (refocus / sequence setup)")
        elif phase == "failed":
            self.setFormat("Failed: " + str(payload.get("message", "measurement error")))
        elif phase == "paused":
            self.setValue(0)
            self.setFormat(str(payload.get("message", "Scheduled pause")))
        elif phase == "stopping":
            self.setFormat("Stopping measurement...")
        elif phase == "stopped":
            self.setFormat("Stopped before the next data update")


class CalibrationRunProgressWidget(QtWidgets.QWidget):
    """Overall calibration percentage and ETA, independent of the block progress bar."""
    def __init__(self, queue, parent=None):
        super().__init__(parent)
        import time
        self._clock = time.monotonic
        self._payload = None
        self._fraction = 0.
        self._active = False
        self._received = self._clock()
        layout = QtWidgets.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.bar = QtWidgets.QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setValue(0)
        self.bar.setFormat("Calibration: idle")
        self.bar.setToolTip("Overall acquisition progress across all power settings and sweeps. In-block progress is approximate.")
        self.timing = QtWidgets.QLabel("Duration estimate available after the first acquisition or from a previous completed calibration.")
        self.timing.setWordWrap(True)
        self.timing.setVisible(False)
        layout.addWidget(self.bar)
        layout.addWidget(self.timing)
        self.timer = QtCore.QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.render)
        self._queue = queue
        signal = getattr(queue, "acquisition_progress", None)
        if signal is not None:
            signal.connect(self.update_block, QtCore.Qt.QueuedConnection)

    def update_run(self, payload):
        self.timing.setVisible(True)
        self._payload = dict(payload)
        self._fraction = 0.
        self._received = self._clock()
        self._active = payload['phase'] not in ('complete', 'failed', 'stopped')
        if self._active:
            self.timer.start()
        else:
            self.timer.stop()
        self.render()

    @QtCore.Slot(object)
    def update_block(self, payload):
        if not self._active or self._payload is None:
            return
        if self._payload['phase'] in ('paused', 'fitting'):
            return
        if payload.get('phase') == 'acquiring':
            self._payload['phase'] = 'acquiring'
            total = payload.get('total', 0)
            self._fraction = min(1., max(0., payload.get('completed', 0)/total)) if total else 0.
            self.render()
        elif payload.get('phase') == 'processing':
            self._payload['phase'] = 'processing'
            self._fraction = 1.
            self.render()

    @staticmethod
    def duration(seconds):
        seconds = max(0, int(round(seconds)))
        hours, remainder = divmod(seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        return f"{hours} h {minutes:02d} min" if hours else f"{minutes} min {seconds:02d} s"

    def render(self):
        if self._payload is None:
            return
        p = self._payload
        phase = p['phase']
        done, total = p['completed'], max(1, p['total'])
        fraction = 0. if phase in ('complete', 'failed', 'stopped', 'fitting') else self._fraction
        amount = min(total, done+fraction*p.get('block_rows', 1))
        self.bar.setValue(round(1000*amount/total))
        suffix = {'preparing':'preparing/refocusing', 'paused':'paused', 'fitting':'fitting and saving',
                  'complete':'complete', 'failed':'failed', 'stopped':'stopped'}.get(phase, 'acquiring')
        self.bar.setFormat(f"Calibration: {100*amount/total:.1f}% | {done:,}/{total:,} completed points | {suffix}")
        ticking = self._active and phase != 'paused'
        delta = max(0., self._clock()-self._received) if ticking else 0.
        elapsed = p['elapsed_seconds']+delta
        remaining = p.get('remaining_seconds')
        if phase == 'complete':
            self.timing.setText(f"Completed in {self.duration(elapsed)}.")
        elif phase in ('failed', 'stopped'):
            self.timing.setText(f"Elapsed: {self.duration(elapsed)}. Calibration {phase}.")
        elif phase == 'fitting':
            self.timing.setText(f"Elapsed: {self.duration(elapsed)} | Acquisition finished; fitting and saving results.")
        elif remaining is None:
            self.timing.setText(f"Elapsed: {self.duration(elapsed)} | Estimating duration after the first acquisition...")
        else:
            remaining = max(0., remaining-delta)
            eta = self.duration(remaining) if remaining else 'updating estimate...'
            self.timing.setText(f"Elapsed: {self.duration(elapsed)} | Remaining: ~{eta} | "
                                f"Estimated total: ~{self.duration(elapsed+remaining)} (based on {p['estimate_source']}).")

    def disconnect_queue(self):
        self.timer.stop()
        signal = getattr(self._queue, 'acquisition_progress', None)
        if signal is not None:
            try:
                signal.disconnect(self.update_block)
            except (RuntimeError, TypeError):
                pass
