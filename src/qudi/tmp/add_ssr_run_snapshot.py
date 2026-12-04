from pathlib import Path
p=Path('logic/NuclearOPs.py');s=p.read_text(encoding='utf-8');s=s.replace('        self._setup_parameters = self.queue.transition_tracker.setup_parameters\n        return self._setup_parameters','''        self._setup_parameters = self.queue.transition_tracker.setup_parameters
        self.capture_ssr_fidelity_calibration()
        return self._setup_parameters''',1)
pos=s.index('    def apply_measurement_settings(')
s=s[:pos]+'''    def capture_ssr_fidelity_calibration(self):
        """Freeze the latest available SSR calibration with this run's settings snapshot."""
        from qudi.logic.ssr_fidelity_calibration import load_latest
        folder=getattr(self.queue.transition_tracker,'log_folder',None)
        self._ssr_calibration_at_start=None
        self._ssr_calibration_load_error=None
        if folder is not None:
            try:
                self._ssr_calibration_at_start=load_latest(folder)
            except (OSError,ValueError,KeyError,TypeError) as exc:
                self._ssr_calibration_load_error=str(exc)

    def save_ssr_fidelity_calibration(self):
        from qudi.logic.ssr_fidelity_calibration import run_record
        if not hasattr(self,'_ssr_calibration_at_start'):
            self.capture_ssr_fidelity_calibration()
            captured_at='first save (script did not capture settings at startup)'
        else:
            captured_at='setup snapshot capture'
        sequence=getattr(self.ana_trace,'analyze_sequence',None)
        record=run_record(self._ssr_calibration_at_start,self.setup_parameters,
                          self.parameters,sequence)
        record['captured_at']=captured_at
        if self._ssr_calibration_load_error:
            record.update(status='invalid_or_unreadable',load_error=self._ssr_calibration_load_error)
        path=os.path.join(self.save_dir,'ssr_fidelity_calibration.json')
        def encode(value):
            if isinstance(value,np.ndarray):return value.tolist()
            if isinstance(value,np.generic):return value.item()
            return str(value)
        with open(path+'.tmp','w',encoding='utf-8') as stream:
            json.dump(record,stream,indent=2,default=encode,allow_nan=False)
        os.replace(path+'.tmp',path)

'''+s[pos:]
s=s.replace('            self.setup_parameters.save(os.path.join(self.save_dir, "setup_parameters.json"))','''            self.setup_parameters.save(os.path.join(self.save_dir, "setup_parameters.json"))
            self.save_ssr_fidelity_calibration()''',1)
p.write_text(s,encoding='utf-8')
p=Path('gui/queue/Queue.py');s=p.read_text(encoding='utf-8').replace('SnVCalibrationDock, OpticalPowerCalibrationDock','SnVCalibrationDock, OpticalPowerCalibrationDock, SSRFidelityCalibrationDock',1)
s=s.replace('            self._snv_docks.append(optical)\n','''            self._snv_docks.append(optical)
            ssr=SSRFidelityCalibrationDock(self._queue_logic,self._mw)
            self._mw.addDockWidget(QtCore.Qt.RightDockWidgetArea,ssr)
            self._snv_docks.append(ssr)
''',1);p.write_text(s,encoding='utf-8')
