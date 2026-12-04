import sys,unittest,io
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0,'tests')
import test_spin_photon_timing as t
original_loader=t.load_functions
original_read=Path.read_text
def earlier_read(path,*args,**kwargs):
    text=original_read(path,*args,**kwargs)
    if path==t.SCRIPT:
        text=text.replace('min(ou.setup_parameters.electron.electron_pi_half_duration, ou.setup_parameters.electron.electron_pi_duration) <= 16','ou.setup_parameters.electron.electron_rabi_period / 4 <= 16')
        text=text.replace('"pi/2", align_elements=False','"pi/2", electron_rabi_period=384, align_elements=False')
    return text
def earlier_loader():
    with patch.object(Path,'read_text',earlier_read):return original_loader()
t.load_functions=earlier_loader
stream=io.StringIO()
r=unittest.TextTestRunner(stream=stream).run(unittest.defaultTestLoader.loadTestsFromModule(t))
print('Earlier spin-photon timing version: failures',len(r.failures),'errors',len(r.errors))
print('All failures concern Hist_Trigger:',bool(r.failures) and all('Hist_Trigger' in msg for _,msg in r.failures))
