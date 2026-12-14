import sys,json
from pathlib import Path
import numpy as np
from unittest.mock import patch
sys.path.insert(0,'logic')
import self_hom_analysis as hom
from TimeTagger import FileReader
root=Path('F:/Data/NuclearOps/Qinu/self_hom_two_pulse/20261126-h16m00s47_self_hom_two_pulse/hom_raw')
source=root/'16f287dfead34e93ada2d1e2cfc28ab2.npz';raw=source.with_suffix('.ttbin');meta=json.loads(raw.with_suffix('.json').read_text())
compared=[]
def verify(stream,**arrays):
 with np.load(source,allow_pickle=False) as z:
  for key,value in arrays.items():
   if key=='metadata_json':continue
   if not np.array_equal(z[key],value):raise AssertionError('Raw/compact mismatch in '+key)
   compared.append((key,int(np.asarray(value).size)))
 np.savez(stream,diagnostic_only=np.array(True))
with patch.object(hom.np,'savez_compressed',side_effect=verify):
 hom.compact_recording(Path('tmp/hom_current_audit/native_validation.ttbin'),meta,
  expected_shots=meta['expected_shots'],reader_factory=lambda _:FileReader(str(raw)))
print('Native raw reconstruction exactly matches saved compact arrays:',compared)
