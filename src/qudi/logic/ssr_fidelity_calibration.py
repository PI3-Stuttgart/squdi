"""SSR assignment statistics and portable run provenance; no GUI/hardware dependencies."""
import copy
import json
import os
from pathlib import Path
import numpy as np

LATEST_FILE = 'snv_ssr_fidelity_calibration.json'

def effective_settings(snapshot):
    # Access through snapshot groups so general-power and CSR-threshold links are resolved.
    groups = ('ssr', 'electron_init', 'csr', 'crc')
    return {group: {key: value for key,value in vars(getattr(snapshot,group)).items()
                    if key != 'state'} for group in groups}

def summarize_ssr(samples, snapshot, apply_init_cut=False, apply_csr_cut=False):
    """samples[(probe,prepared)] -> N x 3: init check, SSR, final CSR."""
    result = {}
    for probe in ('e1','e2'):
        counts=np.zeros((2,2),dtype=int); raw=[]; selected=[]; histograms={}
        for col,prepared in enumerate(('e1','e2')):
            x=np.asarray(samples.get((probe,prepared),np.empty((0,3))))
            if x.ndim!=2 or x.shape[1]!=3 or not np.isfinite(x).all() or (x<0).any() or not (x==np.floor(x)).all():
                raise ValueError('Expected three nonnegative integer photon counts per trial')
            valid=np.ones(len(x),dtype=bool)
            if apply_init_cut:valid &= x[:,0]<snapshot.ssr.init_threshold
            if apply_csr_cut:valid &= x[:,2]>snapshot.csr.csr_threshold
            photons=x[valid,1].astype(int)
            bright=photons>=snapshot.ssr.threshold
            answers=np.where(bright,probe,'e2' if probe=='e1' else 'e1')
            counts[:,col]=[(answers==s).sum() for s in ('e1','e2')]
            raw.append(len(x));selected.append(len(photons))
            histograms[prepared]=np.bincount(photons).tolist() if len(photons) else []
        if not all(selected):
            result[probe]=dict(complete=False,raw_trials=raw,selected_trials=selected)
            continue
        matrix=counts/np.asarray(selected)
        fidelities=np.diag(matrix)
        errors=np.sqrt(fidelities*(1-fidelities)/np.asarray(selected))
        result[probe]=dict(complete=True,matrix=matrix.tolist(),counts=counts.tolist(),
            row_labels=['answer e1','answer e2'],column_labels=['prepared e1','prepared e2'],
            e1_fidelity=float(fidelities[0]),e2_fidelity=float(fidelities[1]),
            e1_standard_error=float(errors[0]),e2_standard_error=float(errors[1]),
            balanced_fidelity=float(np.mean(fidelities)),balanced_standard_error=float(np.sqrt(np.sum(errors**2))/2),
            raw_trials=raw,selected_trials=selected,acceptance_per_input=(np.asarray(selected)/raw).tolist(),
            balanced_acceptance=float(np.mean(np.asarray(selected)/raw)),assignment_success_selected=1.,
            histograms=histograms)
    return result

def load_latest(log_folder):
    path=Path(log_folder)/LATEST_FILE
    if not path.exists():return None
    record=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(record,dict) or record.get('schema_version')!=1 or set(record.get('results',{}))!={'e1','e2'} or 'effective_settings' not in record:
        raise ValueError('Unsupported/incomplete SSR calibration record')
    settings=record['effective_settings']
    if not isinstance(settings,dict) or not {'ssr','electron_init','csr','crc'}.issubset(settings):
        raise ValueError('Missing effective SSR calibration settings')
    if not {'duration','threshold','init_threshold','laser_power_A1','laser_power_B2'}.issubset(settings['ssr']):
        raise ValueError('Incomplete effective SSR settings')
    for result in record['results'].values():
        m=np.asarray(result.get('matrix'),dtype=float)
        if not result.get('complete') or m.shape!=(2,2) or not np.isfinite(m).all() or (m<0).any() or not np.allclose(m.sum(axis=0),1):
            raise ValueError('Invalid SSR assignment matrix')
    return record

def save_latest(log_folder, record):
    path=Path(log_folder)/LATEST_FILE
    temporary=path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(record,indent=2,allow_nan=False),encoding='utf-8')
    os.replace(temporary,path)

def run_record(calibration,snapshot,parameters=None,analysis_sequence=None):
    """Copy the start-of-run calibration; report setting differences and known scan overrides."""
    current=effective_settings(snapshot)
    if calibration is None:
        return dict(schema_version=1,status='unavailable',calibration=None,matches_tracker_settings=None,
                    matches_run_settings=None,run_effective_settings=current)
    differences=[]
    saved=calibration['effective_settings']
    for group,values in current.items():
        for key,value in values.items():
            calibrated=saved.get(group,{}).get(key)
            if value!=calibrated:
                differences.append(dict(setting=f'{group}.{key}',calibrated=calibrated,run=value))
    overrides=[]
    # Scripts can explicitly override the tracker using these common scan axes.
    aliases={'ssr_duration_ns':('ssr','duration'),'first_ssr_duration_ns':('ssr','duration'),
        'SSR_readout_time':('ssr','duration'),'ssr_readout_time':('ssr','duration'),
        'init_check_duration_ns':('ssr','duration'),
        'ssr_power_nw':('ssr',None),'laser_power_A1':('ssr','laser_power_A1'),
        'laser_power_B2':('ssr','laser_power_B2')}
    for name,axis in (parameters or {}).items():
        if name not in aliases:continue
        group,key=aliases[name]
        values=list(axis)
        probe_states=list((parameters or {}).get('SSR_state',[snapshot.ssr.state]))
        targets=([saved[group][key]] if key else
                 [saved[group]['laser_power_A1' if state=='e1' else 'laser_power_B2']
                  for state in probe_states if state in ('e1','e2')])
        if not targets:targets=[saved[group]['laser_power_A1'],saved[group]['laser_power_B2']]
        if any(any(float(v)!=float(target) for target in targets) for v in values):
            overrides.append(dict(parameter=name,run_values=values,calibrated_values=targets))
    rule_match=None;selection_match=None
    if analysis_sequence:
        results=[step for step in analysis_sequence if len(step)>=3 and step[0]=='result']
        threshold=calibration['decision_rule']['threshold'] if 'decision_rule' in calibration else saved['ssr']['threshold']
        if len(results)==1:
            step=results[0]
            rule_match=bool((step[1]=='>=' and float(step[2])==threshold) or
                            (step[1]=='>' and float(step[2])==threshold-1))
        if len(analysis_sequence)==3 and len(results)==1:
            # Only the familiar three-memory init/result/CSR protocol is directly comparable.
            first,last=analysis_sequence[0],analysis_sequence[2]
            selection=calibration.get('selection',{})
            if first[0]=='init' and last[0]=='init':
                selection_match=bool(selection.get('apply_init_cut') and selection.get('apply_csr_cut')
                    and first[1]=='<' and float(first[2])==saved['ssr']['init_threshold']
                    and last[1]=='>' and float(last[2])==saved['csr']['csr_threshold'])
    settings_match=not differences and not overrides
    applicability=('settings_mismatch' if not settings_match else
                   'settings_and_analysis_match' if rule_match is True and selection_match is True else
                   'settings_match_analysis_requires_review')
    return dict(schema_version=1,status='available',calibration=copy.deepcopy(calibration),
        matches_tracker_settings=not differences,matches_run_settings=settings_match,analysis_rule_matches_calibration=rule_match,
        selection_matches_calibration=selection_match,applicability_status=applicability,
        differences=differences,parameter_overrides=overrides,run_effective_settings=current,
        run_analysis_sequence=analysis_sequence,
        comparison_scope='Effective tracker settings and known sweep overrides only. Script-local pulse arguments, '
            'selection equivalence, magnetic field, resonance drift and sequence history require independent verification. '
            'This record does not automatically correct results.',
        calibration_selection=calibration.get('selection'))
