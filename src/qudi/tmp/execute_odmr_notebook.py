import base64
import contextlib
import io
import os
import sys
from pathlib import Path
import nbformat
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
import IPython.display

root = Path.cwd()
path = root / (sys.argv[1] if len(sys.argv) > 1 else 'jupyternotebooks/SnV/pulsed_odmr_bessel_fit.ipynb')
nb = nbformat.read(path, as_version=4)
os.chdir(path.parent)
current = None
def display(obj):
    data = {'text/plain': repr(obj)}
    if hasattr(obj, '_repr_html_'):
        data['text/html'] = obj._repr_html_()
    current.outputs.append(nbformat.v4.new_output('display_data', data=data))
IPython.display.display = display
shown = set()
def show():
    for number in plt.get_fignums():
        figure = plt.figure(number)
        if number in shown:
            continue
        buf = io.BytesIO()
        figure.savefig(buf, format='png', dpi=140, bbox_inches='tight')
        current.outputs.append(nbformat.v4.new_output('display_data', data={
            'image/png': base64.b64encode(buf.getvalue()).decode('ascii')}))
        shown.add(number)
plt.show = show
scope = {}
count = 0
for cell in nb.cells:
    if cell.cell_type != 'code':
        continue
    current = cell
    count += 1
    cell.execution_count = count
    cell.outputs = []
    buffer = io.StringIO()
    with contextlib.redirect_stdout(buffer):
        exec(compile(cell.source, str(path), 'exec'), scope)
    if buffer.getvalue():
        cell.outputs.insert(0, nbformat.v4.new_output('stream', name='stdout', text=buffer.getvalue()))
        print(buffer.getvalue())
nbformat.validate(nb)
nbformat.write(nb, path)
print('All code cells executed; outputs saved.')
