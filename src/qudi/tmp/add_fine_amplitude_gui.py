from pathlib import Path
p=Path('gui/queue/snv_calibration.py');s=p.read_text(encoding='utf-8');a=s.index('class MWGateTimingCalibrationDock');head=s[:a];block=s[a:]
block=block.replace("        self.periods.textEdited.connect(self.refresh_preview)\n", """        self.periods.textEdited.connect(self.refresh_preview)
        self.fine_after=QtWidgets.QCheckBox('Automatically queue fine amplitude stage after timing calibration')
        self.fine_after.setChecked(True);form.addRow(self.fine_after)
        self.fine_points=QtWidgets.QSpinBox();self.fine_points.setRange(5,101);self.fine_points.setSingleStep(2);self.fine_points.setValue(21)
        form.addRow('Fine amplitude points (odd)',self.fine_points)
        self.fine_preview=QtWidgets.QLabel();self.fine_preview.setWordWrap(True);form.addRow(self.fine_preview)
""",1)
block=block.replace("        buttons.addWidget(self.start);buttons.addWidget(stop);layout.addLayout(buttons)", """        self.fine_start=QtWidgets.QPushButton('Queue fine amplitude stage only')
        self.fine_start.clicked.connect(self.enqueue_fine)
        buttons.addWidget(self.start);buttons.addWidget(self.fine_start);buttons.addWidget(stop);layout.addLayout(buttons)""",1)
block=block.replace("        self.refresh_preview()\n\n    def scan_periods", "        self.refresh_preview()\n        self.refresh_fine_preview()\n\n    def scan_periods",1)
block=block.replace("    @QtCore.Slot()\n    def enqueue(self):", """    def refresh_fine_preview(self):
        from qudi.logic.snv_calibration import fine_mw_amplitude_axis
        e=self.queue.tt.setup_parameters.electron
        parts=[]
        for name,amp,duration in [('pi/2',e.electron_pi_half_opx_amp,e.electron_pi_half_duration),
                                  ('pi',e.electron_pi_opx_amp,e.electron_pi_duration)]:
            grid=fine_mw_amplitude_axis(amp,self.fine_points.value())
            parts.append(f'{name}: fixed {duration} ns, {grid[0]:g}-{grid[-1]:g}% MW')
        self.fine_preview.setText('Fine-only uses saved tracker gates: '+' | '.join(parts)+
            '. Automatic fine stage uses the newly calibrated timings. Relative +/-10%; capped at 100%. Progress is per stage.')

    @QtCore.Slot()
    def enqueue_fine(self):
        try:
            self.refresh_fine_preview()
            options={key:self.controls[key].value() for key in ('sweeps','repetitions')}
            options.update(fine_points=self.fine_points.value(),ssr_state=self.ssr_state.currentText(),
                           axis=self.axis.currentText(),do_ple_refocus_A1=self.ple_refocus.isChecked())
            status=self.queue.add_snv_calibration('mw_gate_amplitude',options)
            self.status.setText(status if isinstance(status,str) else 'Queued fine amplitude calibration')
        except Exception as exc:self.status.setText(f'Could not queue fine calibration: {exc}')

    @QtCore.Slot()
    def enqueue(self):""",1)
block=block.replace("            options.update(use_tracker_period=self.auto_period.isChecked(),", """            from qudi.logic.snv_calibration import fine_mw_amplitude_axis
            fine_mw_amplitude_axis(self.controls['amplitude_percent'].value(),self.fine_points.value())
            options.update(fine_after_timing=self.fine_after.isChecked(),fine_points=self.fine_points.value(),
                use_tracker_period=self.auto_period.isChecked(),""",1)
block=block.replace("        if payload.get('kind')!='mw_gate':return", "        if payload.get('kind') not in ('mw_gate','mw_gate_amplitude'):return\n        fine=payload.get('kind')=='mw_gate_amplitude'",1)
block=block.replace("        if 'gate_curves' not in payload:return", """        curves_key='gate_amplitude_curves' if fine else 'gate_curves'
        selection_key='gate_amplitude_selected' if fine else 'gate_selected'
        if curves_key not in payload:return
        self.results.setHorizontalHeaderLabels(['Gate','Best MW amplitude (%)' if fine else 'Best Rabi period (ns)',
                                                'Actual gate time (ns)','|e1 - e2|','Standard error'])""",1)
block=block.replace("            g=payload['gate_curves'].get(gate)", "            plot.setLabel('bottom','MW amplitude' if fine else 'Full Rabi period',units='%' if fine else 'ns')\n            g=payload[curves_key].get(gate)",1)
block=block.replace("            x=g.Rabi_period.to_numpy(dtype=float);y=g.difference.to_numpy(dtype=float)", "            x=g['MW_amp' if fine else 'Rabi_period'].to_numpy(dtype=float);y=g.difference.to_numpy(dtype=float)",1)
block=block.replace("            selected=payload.get('gate_selected',{}).get(gate)", "            selected=payload.get(selection_key,{}).get(gate)",1)
block=block.replace("            best=selected['rabi_period_ns'];duration=selected['duration_ns']", "            best=selected['amplitude_percent' if fine else 'rabi_period_ns'];duration=selected['duration_ns']\n            unit='%' if fine else 'ns period'",1)
block=block.replace("name=f'Best: {best} ns period; actual {duration} ns gate'", "name=f'Best: {best:g} {unit}; actual {duration} ns gate'",1)
block=block.replace("[gate,str(best),str(duration)","[gate,f'{best:g}',str(duration)",1)
block=block.replace("                self.results.setItem(row,col,QtWidgets.QTableWidgetItem(value))", "                self.results.setItem(row,col,QtWidgets.QTableWidgetItem(value))\n        if fine and payload.get(selection_key):self.refresh_fine_preview()",1)
p.write_text(head+block,encoding='utf-8')
p=Path('tests/test_snv_calibration_integration.py');s=p.read_text(encoding='utf-8').replace('"electron_pi_duration":160,"electron_pi_half_duration":80}', '"electron_pi_duration":160,"electron_pi_half_duration":80,"electron_pi_opx_amp":60,"electron_pi_half_opx_amp":60}',1);p.write_text(s,encoding='utf-8')
