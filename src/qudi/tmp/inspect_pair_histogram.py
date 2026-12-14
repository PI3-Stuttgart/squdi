from pathlib import Path
import numpy as np,json
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks
p=Path('F:/Data/NuclearOps/Qinu/optical_two_pulse_histogram/20261125-h10m06s24_optical_two_pulse_histogram')
with np.load(p/'histogram.npz',allow_pickle=False) as h:
 print('keys',h.files);t=h['time_s']*1e9;y=h['counts'];print('bins',len(t),'range',t[[0,-1]],'step',np.median(np.diff(t)),'sum',y.sum());print('meta',str(h['metadata_json'])[:1400])
 sm=gaussian_filter1d(y.astype(float),1);peaks,prop=find_peaks(sm,prominence=max(2,sm.max()*.01),distance=20);order=np.argsort(prop['prominences'])[::-1][:8];print('peaks',[(float(t[peaks[i]]),float(sm[peaks[i]])) for i in order])
x=json.loads((p/'setup_parameters.json').read_text())['parameters'];print(x['optical_pi_pulse'])
