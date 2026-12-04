from pathlib import Path
p=Path('gui/queue/snv_calibration.py');s=p.read_text(encoding='utf-8')
s=s.replace('from PySide2 import QtCore, QtWidgets','from PySide2 import QtCore, QtWidgets\nfrom qudi.gui.queue.acquisition_progress import CalibrationRunProgressWidget',1)
s=s.replace('        layout.addWidget(self.status)\n        self.plot =', '        layout.addWidget(self.status)\n        self.run_progress = CalibrationRunProgressWidget(queue, body)\n        layout.addWidget(self.run_progress)\n        self.plot =')
s=s.replace('        self.status.setText(payload.get("status", ""))\n        self.status.setStyleSheet("")','''        if "status" in payload:
            self.status.setText(payload["status"])
            self.status.setStyleSheet("")
        if "progress" in payload:
            self.run_progress.update_run(payload["progress"])''')
p.write_text(s,encoding='utf-8')
p=Path('gui/queue/Queue.py');s=p.read_text(encoding='utf-8').replace('        for dock in getattr(self, "_snv_docks", []):\n            try:', '        for dock in getattr(self, "_snv_docks", []):\n            dock.run_progress.disconnect_queue()\n            try:',1);p.write_text(s,encoding='utf-8')
p=Path('logic/snv_calibration_nops.py');s=p.read_text(encoding='utf-8').replace('    def emit(self, **payload):\n        self.queue', '''    def emit(self, **payload):
        if "progress" in payload:
            payload["progress"]["block_rows"] = getattr(self, "number_of_simultaneous_measurements", 1)
        self.queue''',1);p.write_text(s,encoding='utf-8')
