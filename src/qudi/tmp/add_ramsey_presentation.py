import os
import io
import base64
from pathlib import Path
import nbformat
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

p = Path('jupyternotebooks/SnV/ramsey_frequency_sweep_analysis.ipynb').resolve()
n = nbformat.read(p, as_version=4)
intro = '''## PowerPoint-ready Ramsey matrix

Edit `DELAY_RANGE_US` and `MW_RANGE_MHZ` in the last cell, then rerun that cell.
Use `None` for the full measured range. Frequency is **LO + IQ** in MHz.
The ranges crop the displayed axes; they do not refilter or fit the data.
The shared color scale stays fixed when cropping so different views remain comparable.
PNG (white background, 300 dpi) and editable vector SVG are saved in `OUTPUT_DIR`.
Set `TITLE = ""` for a plot without a title, or change `FIGSIZE` for your slide layout.
'''
source = r'''# Edit these ranges and rerun this cell; None shows the full measured range.
DELAY_RANGE_US = (0.0, 4.0)
MW_RANGE_MHZ = None  # Example: (4310.0, 4313.5)
TITLE = "Ramsey interference"
FIGSIZE = (12.8, 7.2)  # 16:9 slide-friendly canvas
EXPORT_NAME = "ramsey_matrix_powerpoint"

from matplotlib.ticker import MaxNLocator, ScalarFormatter, PercentFormatter

delay_edges = edges(mean_map.columns.to_numpy(dtype=float))
mw_edges = edges(mean_map.index.to_numpy(dtype=float))

def presentation_limits(requested, bin_edges, name):
    if requested is None:
        return float(bin_edges[0]), float(bin_edges[-1])
    values = np.asarray(requested, dtype=float)
    if values.shape != (2,) or not np.isfinite(values).all() or values[0] >= values[1]:
        raise ValueError(f"{name}: use None or a finite (minimum, maximum) pair")
    low, high = max(values[0], bin_edges[0]), min(values[1], bin_edges[-1])
    if low >= high:
        raise ValueError(f"{name} does not overlap the measured range")
    return low, high

x_limits = presentation_limits(DELAY_RANGE_US, delay_edges, "DELAY_RANGE_US")
y_limits = presentation_limits(MW_RANGE_MHZ, mw_edges, "MW_RANGE_MHZ")

with plt.rc_context({
    "font.family": "sans-serif", "font.sans-serif": ["Segoe UI", "DejaVu Sans"],
    "font.size": 16, "axes.labelsize": 19, "axes.titlesize": 25,
    "text.color": "#172B42", "axes.labelcolor": "#172B42",
    "xtick.color": "#40536B", "ytick.color": "#40536B",
    "axes.edgecolor": "#C8D2DF", "axes.linewidth": 0.8,
    "axes.spines.top": False, "axes.spines.right": False,
    "figure.facecolor": "white", "axes.facecolor": "#EEF2F6",
    "svg.fonttype": "none",
}):
    presentation_fig, presentation_ax = plt.subplots(figsize=FIGSIZE)
    presentation_fig.subplots_adjust(left=0.13, right=0.86, bottom=0.16, top=0.87)
    presentation_mesh = presentation_ax.pcolormesh(
        delay_edges, mw_edges, np.ma.masked_invalid(mean_map.to_numpy()),
        cmap=cmap, norm=color_norm, shading="flat", edgecolors="none", antialiased=False)
    presentation_ax.set(xlim=x_limits, ylim=y_limits,
                        xlabel=r"Ramsey delay $\tau$ ($\mu$s)",
                        ylabel="Microwave frequency (MHz)")
    presentation_ax.set_title(TITLE, loc="left", fontweight="semibold", pad=24)
    presentation_ax.xaxis.labelpad = 14
    presentation_ax.yaxis.labelpad = 18
    presentation_ax.xaxis.set_major_locator(MaxNLocator(6))
    presentation_ax.yaxis.set_major_locator(MaxNLocator(6))
    presentation_ax.yaxis.set_major_formatter(ScalarFormatter(useOffset=False))
    presentation_ax.ticklabel_format(axis="y", style="plain", useOffset=False)
    presentation_ax.tick_params(length=0, pad=10)
    presentation_ax.grid(False)
    colorbar_ax = presentation_fig.add_axes([0.89, 0.16, 0.018, 0.71])
    presentation_colorbar = presentation_fig.colorbar(
        presentation_mesh, cax=colorbar_ax, format=PercentFormatter(1))
    presentation_colorbar.set_label("Readout probability", labelpad=16, fontsize=17)
    presentation_colorbar.outline.set_visible(False)
    presentation_colorbar.ax.tick_params(length=0, pad=8, labelsize=14)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for extension in ("png", "svg"):
        presentation_fig.savefig(OUTPUT_DIR / f"{EXPORT_NAME}.{extension}",
                                 dpi=300, facecolor="white")
    plt.show()
'''
n.cells.extend([nbformat.v4.new_markdown_cell(intro), nbformat.v4.new_code_cell(source)])
os.chdir(p.parent)
ns = {}
plt.show = lambda: None
for i in (1, 3, 5):
    exec(n.cells[i].source, ns)
exec(source, ns)
# Check range handling, including invalid and nonoverlapping requests.
fn = ns['presentation_limits']
assert fn((1, 2), ns['delay_edges'], 'delay') == (1, 2)
for invalid in ((2, 1), (10, 11), (float('nan'), 2)):
    try:
        fn(invalid, ns['delay_edges'], 'delay')
    except ValueError:
        pass
    else:
        raise AssertionError(f'Invalid range accepted: {invalid}')
buf = io.BytesIO()
ns['presentation_fig'].savefig(buf, format='png', dpi=130, facecolor='white')
n.cells[-1].outputs = [nbformat.v4.new_output('display_data', data={
    'image/png': base64.b64encode(buf.getvalue()).decode(),
    'text/plain': '<Figure: presentation Ramsey matrix>'})]
nbformat.validate(n)
nbformat.write(n, p)
print('Saved notebook and presentation exports; range checks passed.')
