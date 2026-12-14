"""Offscreen histogram trigger routing; no TimeTagger connection is opened."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ.setdefault('QT_QPA_FONTDIR', 'C:/Windows/Fonts')
os.environ['PATH'] = str(Path(sys.executable).parent / 'Scripts') + os.pathsep + os.environ.get('PATH', '')
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))

from PySide2 import QtWidgets
import yaml
from qudi.gui.timetagger.timetagger import TTGui, TTWindow
from qudi.logic.timetagger_logic import TimeTaggerLogic


class HistogramTriggerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])

    def make_logic(self, hist=None):
        logic = TimeTaggerLogic(name='hist_test', config={}, qudi_main_weakref=lambda: None)
        logic._constraints = {'hist': hist or {
            'channels': [1, 2, 3], 'trigger_channel': 5,
            'trigger_channels': {'TT_gate_trigger': 5, 'TT_attodry_trigger': 6}}}
        logic._timetagger = SimpleNamespace(histogram=Mock(side_effect=lambda **kw: Mock()))
        logic._hist_poll_timer = Mock()
        logic.hist = None
        logic.hist_toggled = False
        logic.metadata = {'hist': None}
        return logic

    def test_switch_routes_channel_and_stops_old_histogram(self):
        logic = self.make_logic()
        logic.configure_hist({'hist': (50, 10, 3, True)})
        first = logic.hist
        logic._timetagger.histogram.assert_called_with(
            channel=3, trigger_channel=5, bin_width=50, number_of_bins=200000)
        logic.configure_hist({'hist': (50, 10, 3, True), 'hist_trigger': 'TT_attodry_trigger'})
        first.stop.assert_called_once()
        logic._timetagger.histogram.assert_called_with(
            channel=3, trigger_channel=6, bin_width=50, number_of_bins=200000)
        self.assertEqual(logic.metadata['hist']['Trigger Name'], 'TT_attodry_trigger')
        self.assertEqual(logic.metadata['hist']['Trigger Channel'], 6)
        second = logic.hist
        logic.configure_hist({'hist': (50, 10, 3, False), 'hist_trigger': 'TT_attodry_trigger'})
        second.stop.assert_called_once()
        self.assertFalse(logic.hist_toggled)
        self.assertIsNone(logic.hist)
        self.assertEqual(logic._timetagger.histogram.call_count, 2)

    def test_legacy_config_and_invalid_selection(self):
        logic = self.make_logic({'channels': [1], 'trigger_channel': 8})
        self.assertEqual(logic.histogram_triggers, {'Default': 8})
        logic.configure_hist({'hist': (100, 1, 1, True)})
        self.assertEqual(logic.metadata['hist']['Trigger Channel'], 8)
        with self.assertRaises(ValueError):
            logic.configure_hist({'hist': (100, 1, 1, True), 'hist_trigger': 'unknown'})
        self.assertEqual(logic._timetagger.histogram.call_count, 1)

    def test_named_config_without_legacy_default(self):
        logic = self.make_logic({'trigger_channels': {'New': -6}})
        self.assertEqual(logic.default_histogram_trigger, 'New')
        logic.configure_hist({'hist': (100, 1, 1, True)})
        self.assertEqual(logic.metadata['hist']['Trigger Channel'], -6)

    def test_invalid_trigger_configs(self):
        for triggers in ({}, [5, 6], {'Bad': 0}, {'Bad': True}, {'Bad': '6'}, {'': 6}):
            with self.subTest(triggers=triggers), self.assertRaises(ValueError):
                self.make_logic({'trigger_channels': triggers}).histogram_triggers

    def test_real_ui_selection_restore_and_emitted_request(self):
        window = TTWindow()
        self.addCleanup(window.close)
        logic = self.make_logic()
        owner = SimpleNamespace(_mw=window, _timetaggerlogic=logic,
                                _hist_trigger='TT_attodry_trigger',
                                sigToggleHist=Mock(), curves={'hist': Mock()})
        TTGui._populate_histogram_triggers(owner)
        self.assertEqual(window.histTriggerComboBox.count(), 2)
        self.assertEqual(window.histTriggerComboBox.currentData(), 'TT_attodry_trigger')
        window.histChannelComboBox.addItem('3')
        window.histBinWidthDoubleSpinBox.setValue(50)
        window.histRecordLengthDoubleSpinBox.setValue(10)
        window.toggleHistPushButton.setChecked(True)
        TTGui.update_hist(owner)
        request = owner.sigToggleHist.emit.call_args.args[0]
        self.assertEqual(request['hist_trigger'], 'TT_attodry_trigger')
        logic.configure_hist(request)
        self.assertEqual(logic.hist_trigger_channel, 6)
        owner._hist_trigger = 'removed-trigger'
        TTGui._populate_histogram_triggers(owner)
        self.assertEqual(window.histTriggerComboBox.currentData(), 'TT_gate_trigger')

    def test_qinu_config_declares_both_inputs(self):
        config = yaml.safe_load((ROOT / 'configs/qinu.cfg').read_text(encoding='utf-8'))
        options = config['hardware']['tagger']['options']
        self.assertEqual(options['hist']['trigger_channels'],
                         {'TT_gate_trigger': 5, 'TT_attodry_trigger': 8})
        self.assertEqual(options['hist']['trigger_channel'], 5)
        self.assertEqual(options['channels_params'][6]['delay'], 0)


if __name__ == '__main__':
    unittest.main()
