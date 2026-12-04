exec(open('tmp/inspect_assignment_data.py',encoding='utf-8-sig').read().replace(".read_text()", ".read_text(encoding='utf-8')").split("for cuts in")[0])
for s,x in samples.items():
    b1=x[:,4]>=1;b2=x[:,5]>=1
    print('joint',s,{p:int(m.sum()) for p,m in {'BB':b1&b2,'BD':b1&~b2,'DB':~b1&b2,'DD':~b1&~b2}.items()})
# Out-of-sweep validation of 2D empirical count classifier, both inputs equal weighted.
for cap in (4,8,12):
 scores=[];baseline=[];disagree=0
 for held in range(10):
    hist=[];test=[]
    for s in ('e1','e2'):
     train=np.concatenate([x for i,x in parts[s] if i!=held]);x=next(x for i,x in parts[s] if i==held)
     ij=np.minimum(train[:,4:6].astype(int),cap)
     h=np.full((cap+1,cap+1),.5);np.add.at(h,(ij[:,0],ij[:,1]),1);h/=h.sum();hist.append(h);test.append(x)
    for j,x in enumerate(test):
     ij=np.minimum(x[:,4:6].astype(int),cap)
     pred=hist[0][ij[:,0],ij[:,1]]>=hist[1][ij[:,0],ij[:,1]]
     scores.append(np.mean(pred if j==0 else ~pred))
     baseline.append(np.mean(x[:,4]>=1 if j==0 else x[:,4]<1))
 print('crossvalidated 2D cap',cap,'accuracy',np.mean(scores),'first-only',np.mean(baseline))

