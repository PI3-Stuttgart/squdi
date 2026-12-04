from pathlib import Path
import json,sys
import numpy as np,pandas as pd
from scipy.optimize import least_squares
from scipy.stats import exponnorm,fisher_exact
import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
out=Path('tmp/hom_current_audit');summary=json.loads((out/'summary.json').read_text());rows=[]
fig,axes=plt.subplots(2,3,figsize=(13,6),constrained_layout=True)
for name in ['old','new']:
 row=next(r for r in summary if r['run']==name and r['subset']=='all')
 for j,label in enumerate(['a','b']):
  z=np.load(out/f'{name}_all_arrival_{label}.npz');x=z['x'];y=z['counts'];shots=int(z['shots']);base=row['centres'][label][0]
  for i,shift in enumerate([0.,56.,112.]):
   expected=base+shift;keep=(x>=expected-3)&(x<=expected+22);t=x[keep];obs=y[keep]
   def model(p):
    mu,sigma,tau,A,B,C=p
    return C+A*np.exp(-.5*((t-mu)/sigma)**2)+B*exponnorm.pdf(t-mu,tau/sigma,loc=0,scale=sigma)
   def res(p):
    mu=np.maximum(model(p),1e-10);d=mu-obs;good=obs>0;d[good]+=obs[good]*np.log(obs[good]/mu[good]);return np.sign(mu-obs)*np.sqrt(np.maximum(2*d,0))
   p0=[expected,.4,7.,obs.max()*.7,obs.max()*3.,max(obs[-5:].min(),.01)]
   fit=least_squares(res,p0,bounds=([expected-3,.15,1,0,0,0],[expected+3,2,30,np.inf,np.inf,np.inf]),x_scale='jac')
   mu,sigma,tau,A,B,C=fit.x
   rows.append(dict(run=name,detector=label,window=['E','M','L'][i],centre_ns=mu,fwhm_ns=sigma*2.35482,tau_ns=tau,
    decay_area=B,flat_background=C,deviance_per_bin=float(np.sum(res(fit.x)**2)/(len(obs)-6))))
   ax=axes[j,i];ax.step(t-expected,obs/shots*1e6,where='mid',label=name,color='#0072B2' if name=='old' else '#D55E00',alpha=.8)
   ax.set(yscale='log',xlabel='Time after nominal pulse centre (ns)',ylabel='Clicks / million attempts / 0.2 ns',title=f"Ch {label}: {['early','middle','late'][i]}")
   ax.axvspan(2,22,color='#009E73',alpha=.06);ax.grid(alpha=.1)
for ax in axes.flat:ax.legend(frameon=False)
fig.savefig(out/'old_new_arrival_comparison.png',dpi=160)
table=pd.DataFrame(rows);table.to_csv(out/'independent_pulse_fits.csv',index=False)
print(table.to_string(index=False))
old=next(r for r in summary if r['run']=='old' and r['subset']=='all');new=next(r for r in summary if r['run']=='new')
print('Old/new MM:EL Fisher test:',fisher_exact([[old['mm'],old['el']],[new['mm'],new['el']]]))
print('TIMING SPACINGS:')
for (name,label),g in table.groupby(['run','detector']):
 vals=g.set_index('window').centre_ns
 print(name,label,'M-E=',vals['M']-vals['E'],'L-M=',vals['L']-vals['M'])
