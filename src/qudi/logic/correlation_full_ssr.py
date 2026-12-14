"""Binary SSR population inference, using calibration shots with matching cuts."""
import json
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.optimize import minimize


def load_calibration(data_dir, source_dir=None):
    path = Path(data_dir) / 'ssr_fidelity_calibration.json'
    record = json.loads(path.read_text(encoding='utf-8'))
    if record.get('status') != 'available' or not record.get('calibration'):
        raise ValueError('This run has no attached SSR calibration.')
    if record.get('matches_run_settings') is not True:
        raise ValueError('SSR calibration settings do not match this run: ' +
                         str(record.get('differences', [])) + str(record.get('parameter_overrides', [])))
    calibration = record['calibration']
    directory = Path(source_dir or calibration['source_run'])
    samples = {}
    if (directory / 'results.json').is_file():
        rows = json.loads((directory / 'results.json').read_text(encoding='utf-8'))['data']
        for row in rows:
            if not isinstance(row.get('trace'), str):
                continue
            raw = np.load(directory / row['trace'], allow_pickle=False)
            if raw.ndim != 1 or not raw.size or raw.size % 3:
                raise ValueError('Invalid three-memory calibration trace.')
            samples.setdefault((row['SSR_state'], row['init_state']), []).append(raw.reshape(-1, 3))
        samples = {key: np.concatenate(chunks) for key, chunks in samples.items()}
    return dict(record=record, calibration=calibration, samples=samples,
                record_file=str(path), source_dir=str(directory))


def selection(shots, settings):
    valid = np.ones(len(shots), dtype=bool)
    if settings.get('apply_init_cut', True):
        valid &= shots[:, 0] < settings['initial_max']
    if settings.get('apply_csr_cut', True):
        valid &= shots[:, 2] > settings['final_min']
    return valid


def assignment(calibration, settings):
    """Rows are reported e1/e2; columns are prepared e1/e2, per probe."""
    counts = np.zeros((2, 2, 2), dtype=np.int64)
    if calibration['samples']:
        for probe, state in enumerate(('e1', 'e2')):
            for prepared, initial in enumerate(('e1', 'e2')):
                x = calibration['samples'].get((state, initial), np.empty((0, 3)))
                x = x[selection(x, settings)]
                bright = x[:, 1] > settings['ssr_threshold']
                answers = np.where(bright, probe, 1-probe)
                counts[probe, :, prepared] = np.bincount(answers, minlength=2)
    else:
        c = calibration['calibration']
        cuts = c['selection']
        same = (np.floor(settings['ssr_threshold']) + 1 == c['decision_rule']['threshold'])
        for flag, value, threshold in [('apply_init_cut', 'initial_max', 'init_threshold'),
                                        ('apply_csr_cut', 'final_min', 'csr_threshold')]:
            same &= settings.get(flag, True) == cuts[flag]
            if cuts[flag]:
                same &= settings[value] == cuts[threshold]
        if not same:
            raise ValueError('Calibration shots are needed to change these cuts. Set CALIBRATION_SOURCE_DIR '
                             'to the original SSR calibration folder (containing results.json and traces).')
        counts = np.array([c['results'][s]['counts'] for s in ('e1', 'e2')])
    totals = counts.sum(axis=1)
    if (totals == 0).any():
        raise ValueError('No calibration shots remain for at least one prepared/probed state. Relax the cuts.')
    matrices = counts / totals[:, None, :]
    active = [('e1', 'e2').index(state) for state in settings.get('probe_states', ('e1', 'e2'))]
    operator = np.concatenate([np.kron(matrices[i], np.eye(2)) for i in active])
    if np.linalg.cond(operator) > 1e6:
        raise ValueError('Calibration cannot distinguish the two states with this SSR threshold.')
    return matrices, counts


def count_events(cache, windows, settings):
    counts = np.zeros((2, 2, 2), dtype=np.int64)  # probe, reported spin, photon bin
    rows = []
    if set(windows) != {'early', 'late'}:
        raise ValueError('Provide early and late collection windows.')
    edges = np.array([windows[s] for s in ('early', 'late')], dtype=float)*1000
    if (not np.isfinite(edges).all() or (edges[:, 0] >= edges[:, 1]).any()
            or edges[0, 1] > edges[1, 0]):
        raise ValueError('Use finite, ordered, non-overlapping collection windows.')
    for entry in cache['entries']:
        if edges.min() < entry['range_ps'][0] or edges.max() > entry['range_ps'][1]:
            raise ValueError('Collection window leaves the cached range.')
        x, indices, delays = entry['shot_counts'], entry['shot_index'], entry['delay_ps']
        valid = selection(x, settings)
        probe = ('e1', 'e2').index(entry['state'])
        bright = x[:, 1] > settings['ssr_threshold']
        answer = np.where(bright, probe, 1-probe)
        photon = [np.bincount(indices[(delays >= round(a)) & (delays < round(b))], minlength=len(x))
                  for a, b in edges]
        if settings['exactly_one']:
            masks = [(photon[0] == 1) & (photon[1] == 0), (photon[1] == 1) & (photon[0] == 0)]
        else:
            hit = [p > settings['photon_threshold'] for p in photon]
            masks = [hit[0] & ~hit[1], hit[1] & ~hit[0]]
        for spin in range(2):
            for time in range(2):
                counts[probe, spin, time] += np.count_nonzero(valid & (answer == spin) & masks[time])
        herald = valid & (masks[0] | masks[1])
        rows.append(dict(file=entry['file'], sweep=entry['sweep'], SSR_state=entry['state'],
                         recorded_attempts=int(entry.get('recorded_shots', len(x))),
                         window_photons=int((photon[0][valid]+photon[1][valid]).sum()),
                         charge_valid_shots=int(valid.sum()), photon_heralded_shots=int(herald.sum()),
                         bright_ssr_shots=int((herald & bright).sum()),
                         dark_ssr_shots=int((herald & ~bright).sum()),
                         zero_ssr_shots=int((herald & (x[:, 1] == 0)).sum())))
    return counts, pd.DataFrame(rows)


def fit_population(counts, matrices):
    """Joint multinomial MLE: observed[probe] = M[probe] @ true_population."""
    total = counts.sum()
    if not total:
        raise ValueError('No photon-heralded events remain.')
    def objective(p):
        predicted = np.maximum(matrices @ p.reshape(2, 2), 1e-14)
        return -float(np.sum(counts * np.log(predicted)) / total)
    fitted = minimize(objective, np.full(4, .25), method='SLSQP',
                      bounds=[(0, 1)]*4, constraints=[dict(type='eq', fun=lambda p: p.sum()-1)],
                      options=dict(ftol=1e-11, maxiter=200))
    if not fitted.success:
        raise ValueError('SSR population fit failed: ' + fitted.message)
    return fitted.x.reshape(2, 2)


def summarize(counts, matrices, calibration_counts, bootstrap=200):
    corrected = fit_population(counts, matrices)
    total = int(counts.sum())
    raw = counts.sum(axis=0) / total
    rng = np.random.default_rng(1842)
    draws = []
    for _ in range(bootstrap):
        boot_counts = np.array([rng.multinomial(int(c.sum()), c.ravel()/c.sum()).reshape(2, 2)
                               if c.sum() else c for c in counts])
        boot_m = np.empty_like(matrices)
        for probe in range(2):
            for prepared in range(2):
                n = int(calibration_counts[probe, :, prepared].sum())
                first = rng.binomial(n, matrices[probe, 0, prepared])/n
                boot_m[probe, :, prepared] = [first, 1-first]
        draws.append(fit_population(boot_counts, boot_m).ravel())
    draws = np.array(draws)
    se = draws.std(axis=0, ddof=1).reshape(2, 2)
    raw_fz = float(raw[0, 1]+raw[1, 0])
    fz = float(corrected[0, 1]+corrected[1, 0])
    fz_draws = draws[:, 1]+draws[:, 2]
    raw_se = np.sqrt(raw_fz*(1-raw_fz)/total)
    per_probe = [fit_population(c[None], m[None]).tolist() if c.sum() else None
                 for c, m in zip(counts, matrices)]
    probe_fz = [float(p[0][1]+p[1][0]) if p is not None else None for p in per_probe]
    table = pd.DataFrame([dict(spin=s, photon_window=t, observed_probability=raw[i, j],
                         corrected_probability=corrected[i, j], corrected_probability_se=se[i, j])
                         for i, s in enumerate(('e1', 'e2')) for j, t in enumerate(('early', 'late'))])
    return dict(table=table, counts=counts, matrices=matrices, calibration_counts=calibration_counts,
                raw=raw, corrected=corrected, corrected_se=se, raw_fz=raw_fz, raw_fz_se=float(raw_se),
                corrected_fz=fz, corrected_fz_se=float(fz_draws.std(ddof=1)),
                corrected_fz_interval=np.quantile(fz_draws, [.025, .975]).tolist(),
                covariance=np.cov(draws.T), per_probe_corrected=per_probe,
                per_probe_corrected_fz=probe_fz, total=total,
                definition='F_Z = P(e1,late) + P(e2,early); not full Bell-state fidelity',
                model='Joint multinomial MLE; one common spin-photon population across SSR probe runs',
                uncertainty='Parametric bootstrap of photon-heralded counts and calibration assignment counts')


def plot(stats, acquisitions, duration_s, ax):
    ax.clear()
    from matplotlib.ticker import PercentFormatter
    x = np.arange(4)
    # Same early-major ordering as the heralded analysis: e1/e, e2/e, e1/l, e2/l.
    raw = stats['raw'].T.ravel()
    corrected = stats['corrected'].T.ravel()
    errors = stats['corrected_se'].T.ravel()
    raw_se = np.sqrt(raw*(1-raw)/stats['total'])
    ideal = np.array([0, 50, 50, 0])
    ax.bar(x, corrected*100, .72, color='#4477AA', yerr=errors*100,
           capsize=4, label='SSR-corrected', zorder=3)
    ax.bar(x, raw*100, .72, color='lightgray', edgecolor='gray', alpha=.45,
           yerr=raw_se*100, capsize=3, label='Uncorrected', zorder=4)
    ax.bar(x, ideal, .82, fill=False, edgecolor='0.2', linestyle='--',
           linewidth=1.5, label='Ideal (0, 50, 50, 0%)', zorder=5)
    for i, (value, error) in enumerate(zip(corrected*100, errors*100)):
        ax.annotate(f'{value:.1f} +/- {error:.1f}%',
                    (i, max(value+error, raw[i]*100+raw_se[i]*100, ideal[i])),
                    xytext=(0, 6), textcoords='offset points', ha='center', fontsize=10)
    ax.set_xticks(x, [r'$|\mathrm{e},1\rangle$', r'$|\mathrm{e},2\rangle$',
                      r'$|\mathrm{l},1\rangle$', r'$|\mathrm{l},2\rangle$'], fontsize=18)
    ax.set_ylabel('Joint probability (total = 100%)')
    ax.set_xlabel('e: early, l: late; 1: e1, 2: e2')
    ax.set_ylim(0, max(50, float(np.max((corrected+errors)*100)),
                          float(np.max((raw+raw_se)*100)))+25)
    ax.yaxis.set_major_formatter(PercentFormatter(xmax=100))
    ax.legend(loc='upper center', ncol=3, frameon=False, fontsize=8)
    ax.grid(axis='y', alpha=.2)
    ax.set_axisbelow(True)
    ax.spines[['top', 'right']].set_visible(False)
    rate = f"{stats['total']/duration_s:.3f} Hz" if duration_s > 0 else 'rate unavailable'
    ax.set_title(f"Spin-photon correlations | {stats['total']:,} events | {rate}\n"
                 f"F_Z SSR-corrected = {stats['corrected_fz']:.2%} +/- {stats['corrected_fz_se']:.2%}; "
                 f"uncorrected = {stats['raw_fz']:.2%} +/- {stats['raw_fz_se']:.2%}",
                 fontsize=10, pad=14)
    if 'per_probe_corrected_fz' in stats:
        checks = ', '.join(f"probe {state}: {value:.2%}" if value is not None else f"probe {state}: unavailable"
                           for state, value in zip(('e1', 'e2'), stats['per_probe_corrected_fz']))
        ax.set_title(ax.get_title() + '\nSeparate corrected F_Z checks - ' + checks, fontsize=10, pad=14)
    if 'acquisition_rates' in stats:
        metrics = stats['acquisition_rates']
        text = (f"Attempts: {metrics['attempts_khz']:.3f} kHz | "
                f"Photons/shot: {metrics['photons_per_shot_percent']:.3f}% "
                '(init/CSR accepted; before SSR)')
        ax.set_title(text + '\n' + ax.get_title(), fontsize=9, pad=14)
    description = []
    for k, state in enumerate(('e1', 'e2')):
        m = stats['matrices'][k]
        description.append(f"probe {state}: F(e1)={m[0,0]:.1%}, F(e2)={m[1,1]:.1%}")
    ax.text(.5, -.30, '; '.join(description) + '\n'
            f"Bright={acquisitions.bright_ssr_shots.sum()}, dark={acquisitions.dark_ssr_shots.sum()} "
            '(both retained). Error bars: 1σ, including calibration.\n'
            'Assumes common population across probe runs and transferable calibration; not Bell fidelity.',
            transform=ax.transAxes, ha='center', va='top', fontsize=8)
    ax.figure.subplots_adjust(bottom=.37, top=.80)


def save(result, destination, figure, windows, calibration, duration_s):
    destination.mkdir(parents=True, exist_ok=True)
    stats = result['statistics']
    stats['table'].to_csv(destination/'window_state_probabilities.csv', index=False)
    result['acquisitions'].to_csv(destination/'window_acquisitions.csv', index=False)
    np.savez_compressed(destination/'window_state_statistics.npz',
                        **{k: v for k, v in stats.items() if isinstance(v, np.ndarray)})
    np.savez_compressed(destination/'histogram.npz', **result['histogram'])
    metadata = {k: v for k, v in stats.items() if not isinstance(v, (np.ndarray, pd.DataFrame))}
    metadata.update(analysis_mode='full_ssr', collection_windows_ns=windows,
                    count_settings=result['count_settings'], calibration_record=calibration['record'],
                    calibration_source_dir=calibration['source_dir'], acquisition_time_s=duration_s,
                    threshold_bounds=result.get('threshold_bounds'),
                    detection_window_bounds_ns=result.get('window_bounds_ns'))
    if 'optimization' in result:
        proposal = result['optimization']
        report = {key: value for key, value in proposal.items() if key != 'trials'}
        report['objective_definition'] = 'Observed binary SSR count-based F_Z; not calibration-corrected F_Z'
        report['applied_to_saved_selection'] = bool(proposal['success'] and
            all(tuple(windows[name]) == tuple(proposal['windows'][name]) for name in windows) and
            all(result['count_settings'].get(key) == value for key, value in proposal['settings'].items()))
        (destination/'optimization_report.json').write_text(json.dumps(report, indent=2), encoding='utf-8')
        pd.DataFrame(proposal['trials']).to_csv(destination/'optimization_candidates.csv', index=False)
    (destination/'window_selection.json').write_text(json.dumps(metadata, indent=2), encoding='utf-8')
    for stem, fig in [('collection_windows_zoomed', figure), ('spin_photon_window_bars', result['bar_figure'])]:
        for extension in ('png', 'pdf'):
            fig.savefig(destination/f'{stem}.{extension}', dpi=220, bbox_inches='tight')
    return destination
