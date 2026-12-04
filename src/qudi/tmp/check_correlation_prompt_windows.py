exec(open('tmp/diagnose_correlation_peaks.py',encoding='utf-8-sig').read().split('fig,axes=')[0])
h=c.cached_photon_histogram(a.cache,e['COUNT_SETTINGS'])
for ranges in [((3,11),(414,422)),((2,12),(413,423)),((4,10),(415,421))]:
 try:
  r=c.locate_prompt_peaks(h['time_ns'],h['counts'],ranges)
  print('ranges',ranges,'centers',r['centers_ns'],'widths',{k:v[2] for k,v in r['gaussian_params'].items()})
 except Exception as ex:print('ranges',ranges,'FAIL',str(ex))
