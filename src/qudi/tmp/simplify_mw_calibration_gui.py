from pathlib import Path
p=Path('gui/queue/snv_calibration.py');s=p.read_text(encoding='utf-8');a=s.index('        body=QtWidgets.QWidget(self);layout=QtWidgets.QVBoxLayout(body)',s.index('class MWGateTimingCalibrationDock'));b=s.index('        queue.snv_calibration_updated.connect(self.update_result',a)
new='''        body=QtWidgets.QWidget(self);layout=QtWidgets.QVBoxLayout(body)
        layout.setContentsMargins(10,8,10,8);layout.setSpacing(7)
        note=QtWidgets.QLabel('1. Gate durations   →   2. Fine amplitudes   →   Save to tracker')
        note.setWordWrap(True)
        note.setToolTip('Both pi/2 and pi are measured from e1/e2 preparations. Pi/2 minimizes the preparation difference; pi maximizes it.')
        layout.addWidget(note)
        form=QtWidgets.QFormLayout();form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
        layout.addLayout(form);self.controls={}
        for key,value,low,high,decimals in [
            ('amplitude_percent',queue.tt.setup_parameters.electron.electron_rabi_opx_amp,.01,100,2),
            ('sweeps',5,1,10000,0),('repetitions',1000,1,100000,0)]:
            w=QtWidgets.QDoubleSpinBox();w.setDecimals(decimals);w.setRange(low,high);w.setValue(value)
            self.controls[key]=w
        form.addRow('MW amplitude (%)',self.controls['amplitude_percent'])
        repeats=QtWidgets.QWidget();repeats_layout=QtWidgets.QHBoxLayout(repeats);repeats_layout.setContentsMargins(0,0,0,0)
        repeats_layout.addWidget(self.controls['sweeps']);repeats_layout.addWidget(QtWidgets.QLabel('sweeps ×'))
        repeats_layout.addWidget(self.controls['repetitions']);repeats_layout.addWidget(QtWidgets.QLabel('trials / point'))
        self.controls['repetitions'].setToolTip('Trials per prepared state, per scan setting and per sweep.')
        form.addRow('Acquisition',repeats)
        self.auto_period=QtWidgets.QCheckBox('Use tracker period ±3 steps')
        self.auto_period.setToolTip('Estimate the full Rabi period at this MW amplitude; scan seven periods at 16 ns spacing.')
        self.auto_period.setChecked(True);form.addRow(self.auto_period)
        self.periods=QtWidgets.QLineEdit('368, 384, 400, 416, 432, 448, 464')
        self.periods.setToolTip('Full Rabi periods in ns; at least three increasing values, >=80 ns and >=16 ns apart.')
        self.manual_label=QtWidgets.QLabel('Periods (ns)');form.addRow(self.manual_label,self.periods)
        self.preview=QtWidgets.QLabel();self.preview.setWordWrap(True);form.addRow(self.preview)
        choices=QtWidgets.QWidget();choice_layout=QtWidgets.QHBoxLayout(choices);choice_layout.setContentsMargins(0,0,0,0)
        self.fine_after=QtWidgets.QCheckBox('Refine amplitudes afterward');self.fine_after.setChecked(True)
        self.fine_after.setToolTip('Queue the ±10% amplitude stage after both gate durations are saved.')
        self.ple_refocus=QtWidgets.QCheckBox('PLE refocus')
        self.ple_refocus.setChecked(queue.tt.setup_parameters.ple_refocus.do_ple_refocus_A1)
        choice_layout.addWidget(self.fine_after);choice_layout.addWidget(self.ple_refocus);form.addRow(choices)
        self.advanced_toggle=QtWidgets.QToolButton();self.advanced_toggle.setText('More settings')
        self.advanced_toggle.setCheckable(True);self.advanced_toggle.setArrowType(QtCore.Qt.RightArrow)
        self.advanced_toggle.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        layout.addWidget(self.advanced_toggle)
        self.advanced=QtWidgets.QWidget();advanced_form=QtWidgets.QFormLayout(self.advanced)
        advanced_form.setContentsMargins(8,0,0,0);layout.addWidget(self.advanced)
        self.ssr_state=QtWidgets.QComboBox();self.ssr_state.addItems(['e1','e2']);advanced_form.addRow('SSR probe',self.ssr_state)
        self.axis=QtWidgets.QComboBox();self.axis.addItems(['x','y','-x','-y']);advanced_form.addRow('MW axis',self.axis)
        self.fine_points=QtWidgets.QSpinBox();self.fine_points.setRange(5,101);self.fine_points.setSingleStep(2);self.fine_points.setValue(21)
        advanced_form.addRow('Fine amplitude points',self.fine_points)
        self.fine_preview=QtWidgets.QLabel();self.fine_preview.setWordWrap(True);advanced_form.addRow(self.fine_preview)
        self.fine_start=QtWidgets.QPushButton('Queue fine stage only');self.fine_start.clicked.connect(self.enqueue_fine)
        advanced_form.addRow(self.fine_start)
        self.advanced.setVisible(False)
        self.advanced_toggle.toggled.connect(self.toggle_advanced)
        self.auto_period.toggled.connect(self.refresh_preview)
        self.controls['amplitude_percent'].valueChanged.connect(self.refresh_preview)
        self.periods.textEdited.connect(self.refresh_preview)
        self.fine_points.valueChanged.connect(lambda value:self.refresh_fine_preview())
        buttons=QtWidgets.QHBoxLayout()
        self.start=QtWidgets.QPushButton('Queue calibration');stop=QtWidgets.QPushButton('Stop queue')
        self.start.clicked.connect(self.enqueue);stop.clicked.connect(queue.set_stop_request)
        buttons.addWidget(self.start,1);buttons.addWidget(stop);layout.addLayout(buttons)
        self.status=QtWidgets.QLabel('Ready');self.status.setWordWrap(True);layout.addWidget(self.status)
        self.run_progress=CalibrationRunProgressWidget(queue,body);layout.addWidget(self.run_progress)
        self.results=QtWidgets.QTableWidget(2,5)
        self.results.setHorizontalHeaderLabels(['Gate','Period (ns)','Gate time (ns)','Difference ± SE','SE'])
        self.results.setColumnHidden(4,True)
        self.results.verticalHeader().hide();self.results.setEditTriggers(QtWidgets.QAbstractItemView.NoEditTriggers)
        self.results.horizontalHeader().setSectionResizeMode(QtWidgets.QHeaderView.Stretch)
        self.results.setMaximumHeight(95);layout.addWidget(self.results)
        self.plot_tabs=QtWidgets.QTabWidget();layout.addWidget(self.plot_tabs,1);self.plots={}
        for gate in ('pi/2','pi'):
            plot=pg.PlotWidget();plot.addLegend();plot.setMinimumHeight(240)
            plot.setLabel('bottom','Full Rabi period',units='ns')
            plot.setLabel('left','Preparation difference')
            plot.setTitle('Minimum for pi/2' if gate=='pi/2' else 'Maximum for pi')
            self.plot_tabs.addTab(plot,'π/2' if gate=='pi/2' else 'π');self.plots[gate]=plot
        self.results.setToolTip('Difference = abs(result_0 from init e1 - result_0 from init e2). '
            'SE is descriptive statistical error, not gate-fidelity uncertainty. Gate times are actual 4 ns-grid durations.')
        scroll=QtWidgets.QScrollArea();scroll.setWidgetResizable(True);scroll.setWidget(body);self.setWidget(scroll)
'''
s=s[:a]+new+s[b:]
s=s.replace('    def scan_periods(self):\n', '''    def toggle_advanced(self, checked):
        self.advanced.setVisible(checked)
        self.advanced_toggle.setArrowType(QtCore.Qt.DownArrow if checked else QtCore.Qt.RightArrow)

    def scan_periods(self):
''',1)
s=s.replace('        self.periods.setEnabled(not self.auto_period.isChecked())\n', '        self.periods.setVisible(not self.auto_period.isChecked())\n        self.manual_label.setVisible(not self.auto_period.isChecked())\n',1)
a=s.index("            self.preview.setText('Periods: ",s.index('class MWGateTimingCalibrationDock'));b=s.index("            self.preview.setStyleSheet('')",a)
s=s[:a]+'''            self.preview.setText(f'{len(periods)} periods: {periods[0]}–{periods[-1]} ns')
            self.preview.setToolTip('Periods: '+', '.join(map(str,periods))+' ns\\nActual pi/2: '
                +', '.join(str(mw_gate_duration_ns(p,'pi/2')) for p in periods)+' ns\\nActual pi: '
                +', '.join(str(mw_gate_duration_ns(p,'pi')) for p in periods)+' ns')
'''+s[b:]
a=s.index("        self.fine_preview.setText(f'Automatic stage after timing:");b=s.index('\n\n    @QtCore.Slot()',a)
s=s[:a]+'''        self.fine_preview.setText(f'After timing: {planned[0]:g}–{planned[-1]:g}% MW.\\nSaved gates: '+' | '.join(parts))
        self.fine_preview.setToolTip('Relative ±10%; capped at 100%. Automatic refinement holds the newly selected durations fixed. '
            'Fine-only uses the saved tracker gates. Progress estimates are per stage.')'''+s[b:]
s=s.replace("['Gate','Best MW amplitude (%)' if fine else 'Best Rabi period (ns)',\n                                                'Actual gate time (ns)','|e1 - e2|','Standard error']", "['Gate','MW amplitude (%)' if fine else 'Period (ns)',\n                                                'Gate time (ns)','Difference ± SE','SE']",1)
s=s.replace("symbolSize=6,name='Paired contrast'", "symbolSize=6,name='Measured'",1)
s=s.replace("name=f'Best: {best:g} {unit}; actual {duration} ns gate'", "name=f'Best: {best:g} {unit}'",1)
s=s.replace("f\"{selected['difference']:.5f}\",f\"{selected['difference_se']:.5f}\"", "f\"{selected['difference']:.4f} ± {selected['difference_se']:.4f}\",f\"{selected['difference_se']:.5f}\"",1)
p.write_text(s,encoding='utf-8')
