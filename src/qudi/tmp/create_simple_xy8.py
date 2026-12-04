from pathlib import Path
import ast

source = Path('UserScripts/Qinu/Hahn_echo_SnV_new.py').read_text(encoding='utf-8')
old = '                        sna.electron_gate(mcas, "pi", axis="y", align_elements=False)'
new = '''                        # XY8: X Y X Y Y X Y X, with 2*tau between pi pulses.
                        for pulse_index, axis in enumerate(("x", "y", "x", "y", "y", "x", "y", "x")):
                            if pulse_index > 0:
                                ou.pause("tau", align_before=False, elements="MW")
                                ou.pause("tau", align_before=False, elements="MW")
                            sna.electron_gate(mcas, "pi", axis=axis, align_elements=False)'''
assert source.count(old) == 1
source = source.replace(old, new).replace('#### Hahn echo ###', '#### XY8 ###')
source = source.replace(
    'tau_array = np.unique(np.rint(np.logspace(2, 6, num=15)).astype(int))',
    'tau_array = np.unique(4 * np.rint(np.logspace(2, 6, num=15) / 4).astype(int))')
header = '''"""Single XY8 block, following Hahn_echo_SnV_new.py.

Sweep the end gap tau in ns. Seven interior gaps are 2*tau, so total
free-evolution time is 16*tau, excluding the microwave pulse durations.
Preparation, readout, analysis, and acquisition follow the Hahn echo script.
"""

'''
path = Path('UserScripts/Qinu/XY8_SnV_simple.py')
assert not path.exists(), 'New file already exists'
path.write_text(header + source, encoding='utf-8')
ast.parse(path.read_text(encoding='utf-8'))
print('Created', path)
