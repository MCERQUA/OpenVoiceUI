"""Fit the suited body to JamBot's skeleton. Stage 1: same pose, JamBot's lengths. Stage 2: turn every bone into JamBot's rest pose
(dual quaternions, so the shoulders keep their volume). Writes body.json for build-body.mjs (positions in metres, y up, facing +z)."""
import numpy as np, json, struct, sys, os
S=sys.argv[1].rstrip('/')+'/'          # work folder: body.npz (extract.py), character-raw.glb (unpack.mjs), color.jpg (texture.py)
SH_R,SH_IT,SH_DY,SH_DX=.12,10,.004,.005
KH=1.16                                   # hand size against the scan
# ---- JamBot's rest skeleton
b=open(S+'character-raw.glb','rb').read(); n=struct.unpack('<I',b[12:16])[0]; G=json.loads(b[20:20+n]); N=G['nodes']
def qm(q): x,y,z,w=q; return np.array([[1-2*(y*y+z*z),2*(x*y-z*w),2*(x*z+y*w)],[2*(x*y+z*w),1-2*(x*x+z*z),2*(y*z-x*w)],[2*(x*z-y*w),2*(y*z+x*w),1-2*(x*x+y*y)]])
WR,WP,PAR={},{},{}
def walk(i,R,P,sc,pn):
    o=N[i]; t=np.array(o.get('translation',[0,0,0]),float); r=qm(o.get('rotation',[0,0,0,1])); s=o.get('scale',[1,1,1])
    P=P+R@(t*sc); R=R@r; sc=sc*s[0]; WR[o['name']],WP[o['name']],PAR[o['name']]=R,P,pn
    for c in o.get('children',[]): walk(c,R,P,sc,o['name'])
for r in G['scenes'][0]['nodes']: walk(r,np.eye(3),np.zeros(3),1.0,'')
P=WP
# ---- the scan
d=np.load(S+'body.npz',allow_pickle=True); co=d['co']; vg=list(d['vg']); W0=d['w']; H={x:h for x,h in zip(d['bones'],d['head'])}; mat=d['mat']; tri=d['tri']; lv=d['lv']; uv=d['uv']; no=d['no']
from subdiv import loop,relax,islands
root=islands(tri,lv,uv)
par={x:p for x,p in zip(d['bones'],d['parent'])}
M={'Bip01 Pelvis':'T','Bip01 Spine':'T','Bip01 Spine1':'T','Bip01 Spine2':'T','Bip01 Neck':'T'}
FN=('Thumb','Index','Middle','Ring','Pinky')
for a,s in(('L','Left'),('R','Right')):
    q=f'Bip01 {a} '; M.update({q+'Clavicle':s+'Shoulder',q+'UpperArm':s+'Arm',q+'Forearm':s+'ForeArm',q+'Hand':s+'Hand',q+'Thigh':s+'UpLeg',q+'Calf':s+'Leg',q+'Foot':s+'Foot',q+'Toe0':s+'ToeBase'})
    for k,f in enumerate(FN):
        for j in range(3): M[q+f'Finger{k}'+(str(j) if j else '')]=s+'Hand'+f+str(j+1)
inv={v:k for k,v in M.items() if v!='T'}; h=lambda n: H[inv[n]]
unit=lambda v: v/np.linalg.norm(v)
def minrot(a,b):
    a,b=unit(a),unit(b); v=np.cross(a,b); c=a@b; K=np.array([[0,-v[2],v[1]],[v[2],0,-v[0]],[-v[1],v[0],0]]); return np.eye(3)+K+K@K/(1+c)
def kabsch(A,B):
    U,_,V=np.linalg.svd(A.T@B); D=np.diag([1,1,np.sign(np.linalg.det(V.T@U.T))]); return V.T@D@U.T
# torso map: hip joints and shoulder joints land on JamBot's
yh,ys=h('LeftUpLeg')[1],h('LeftArm')[1]; Yh,Ys=P['LeftUpLeg'][1],P['LeftArm'][1]
def torso(v):
    o=v.copy(); a=(Ys-Yh)/(ys-yh); o[:,1]=Yh+(v[:,1]-yh)*a
    waist=np.exp(-((o[:,1]-1.17)/0.12)**2); up=np.clip((o[:,1]-1.0)/0.35,0,1)
    sx=1.045-0.05*waist; sz=1.0-0.05*waist
    o[:,0]=v[:,0]*sx; o[:,2]=(v[:,2]-h('LeftArm')[2])*sz+h('LeftArm')[2]+(P['LeftArm'][2]-h('LeftArm')[2])*up+(P['LeftUpLeg'][2]-h('LeftUpLeg')[2])*(1-up); return o
J1,R2,J2={},{},{}     # joints after stage 1, rotation and place in stage 2
S1={}                 # stage 1 map per bone
def seg(name,a0,dirv,along,radial,at):
    dv=unit(dirv)
    def f(v):
        r=v-a0; l=r@dv; return at+np.outer(l*along,dv)+(r-np.outer(l,dv))*radial
    S1[name]=f
for s in('Left','Right'):
    q=lambda x:s+x
    S1[q('Shoulder')]=torso; J1[q('Shoulder')]=torso(h(q('Shoulder'))[None])[0]; R2[q('Shoulder')]=np.eye(3); J2[q('Shoulder')]=J1[q('Shoulder')]
    A,F,Hd=h(q('Arm')),h(q('ForeArm')),h(q('Hand')); LA=np.linalg.norm(P[q('ForeArm')]-P[q('Arm')]); LF=np.linalg.norm(P[q('Hand')]-P[q('ForeArm')])
    J1[q('Arm')]=torso(A[None])[0]; dA=unit(F-A); dF=unit(Hd-F)
    J1[q('ForeArm')]=J1[q('Arm')]+dA*LA; J1[q('Hand')]=J1[q('ForeArm')]+dF*LF
    seg(q('Arm'),A,dA,LA/np.linalg.norm(F-A),0.96,J1[q('Arm')]); seg(q('ForeArm'),F,dF,LF/np.linalg.norm(Hd-F),0.98,J1[q('ForeArm')])
    J2[q('Arm')],J2[q('ForeArm')],J2[q('Hand')]=P[q('Arm')],P[q('ForeArm')],P[q('Hand')]
    R2[q('Arm')]=minrot(dA,P[q('ForeArm')]-P[q('Arm')]); R2[q('ForeArm')]=minrot(R2[q('Arm')]@dF,P[q('Hand')]-P[q('ForeArm')])@R2[q('Arm')]
    S1[q('Hand')]=lambda v,Hd=Hd,j=J1[q('Hand')]: j+(v-Hd)*KH
    ks=[q('Hand')+f+'1' for f in FN[1:]]; X=np.array([h(k)-Hd for k in ks]); Y=np.array([P[k]-P[q('Hand')] for k in ks]); X/=np.linalg.norm(X,axis=1)[:,None]; Y/=np.linalg.norm(Y,axis=1)[:,None]
    R2[q('Hand')]=kabsch(X,Y)
    for f in FN:
        prev=q('Hand')
        for j in(1,2,3):
            k=q('Hand')+f+str(j); J1[k]=J1[q('Hand')]+(h(k)-Hd)*KH; S1[k]=S1[q('Hand')]
            J2[k]=J2[prev]+R2[prev]@(J1[k]-J1[prev]); nx=q('Hand')+f+str(j+1)
            tgt=P[nx]-P[k]; src=(h(nx)-h(k)) if j<3 else (h(k)-h(q('Hand')+f+'2'))
            R2[k]=minrot(R2[prev]@src,tgt)@R2[prev]; prev=k
        J2[q('Hand')+f+'4']=J2[prev]+unit(P[q('Hand')+f+'4']-P[prev])*np.linalg.norm(J2[prev]-J2[q('Hand')+f+'2'])*0.95
    U,K,Ft=h(q('UpLeg')),h(q('Leg')),h(q('Foot')); dU=unit(K-U); dK=unit(Ft-K); JU,JK,JF=P[q('UpLeg')],P[q('Leg')],P[q('Foot')]
    J1[q('UpLeg')]=JU; J1[q('Leg')]=JU+dU*np.linalg.norm(JK-JU); J1[q('Foot')]=J1[q('Leg')]+dK*np.linalg.norm(JF-JK)
    seg(q('UpLeg'),U,dU,np.linalg.norm(JK-JU)/np.linalg.norm(K-U),0.96,JU)
    kk=(0.102-0)/(np.linalg.norm(Ft-K)); seg(q('Leg'),K,dK,np.linalg.norm(JF-JK)/np.linalg.norm(Ft-K),0.93,J1[q('Leg')])
    J2[q('UpLeg')],J2[q('Leg')],J2[q('Foot')]=JU,JK,JF; R2[q('UpLeg')]=minrot(dU,JK-JU); R2[q('Leg')]=minrot(R2[q('UpLeg')]@dK,JF-JK)@R2[q('UpLeg')]
    # the shoe stands flat on the floor, turned out like JamBot's foot
    ya=np.arctan2(*(P[q('ToeBase')]-JF)[[0,2]]); yb=np.arctan2(*(h(q('Toe0'.replace('Toe0','ToeBase')))-Ft)[[0,2]]); t=ya-yb; Ry=np.array([[np.cos(t),0,np.sin(t)],[0,1,0],[-np.sin(t),0,np.cos(t)]])
    fwd=P[q('ToeBase')]-JF; shift=0.5*(np.linalg.norm(fwd[[0,2]])-np.linalg.norm((h(q('ToeBase'))-Ft)[[0,2]]))
    def fm(v,Ft=Ft,j=J1[q('Foot')]): o=j+(v-Ft); o[:,1]=j[1]+(v[:,1]-JF[1]); return o     # ankle bone 4 cm above the scan's: same floor
    S1[q('Foot')]=S1[q('ToeBase')]=fm; J1[q('ToeBase')]=J1[q('Foot')]; R2[q('Foot')]=R2[q('ToeBase')]=Ry; f2=unit(np.array([fwd[0],0,fwd[2]]))*shift; J2[q('Foot')]=JF+f2; J2[q('ToeBase')]=J2[q('Foot')]
S1['T']=torso; J1['T']=J2['T']=np.zeros(3); R2['T']=np.eye(3)
# ---- weights by JamBot bone
bn=['T']+[k for k in S1 if k!='T']; W=np.zeros((len(co),len(bn)))
for i,x in enumerate(vg):
    y=x
    while y not in M and y: y=par.get(y,'')
    W[:,bn.index(M.get(y,'T'))]+=W0[:,i]
W/=W.sum(1)[:,None]
p1=np.zeros_like(co)
for i,k in enumerate(bn):
    m=W[:,i]>0
    if m.any(): p1[m]+=W[m,i][:,None]*S1[k](co[m])
def quat(R):
    w=np.sqrt(max(0,1+R[0,0]+R[1,1]+R[2,2]))/2
    if w>1e-3: return np.array([w,(R[2,1]-R[1,2])/(4*w),(R[0,2]-R[2,0])/(4*w),(R[1,0]-R[0,1])/(4*w)])
    raise SystemExit('half turn')
def qmul(a,b): w,x,y,z=a; W_,X,Y,Z=b; return np.array([w*W_-x*X-y*Y-z*Z,w*X+x*W_+y*Z-z*Y,w*Y-x*Z+y*W_+z*X,w*Z+x*Y-y*X+z*W_])
Q=[];D=[]
for k in bn:
    q=quat(R2[k]); t=J2[k]-R2[k]@J1[k]; Q.append(q); D.append(0.5*qmul(np.r_[0,t],q))
Q,D=np.array(Q),np.array(D); q=W@Q; e=W@D; l=np.linalg.norm(q,axis=1)[:,None]; q/=l; e/=l
w0,v0=q[:,:1],q[:,1:]; we,ve=e[:,:1],e[:,1:]
rot=lambda v,w0,v0: v+2*np.cross(v0,np.cross(v0,v)+w0*v)
p2=rot(p1,w0,v0)+2*(w0*ve-we*v0+np.cross(v0,ve))
nn=rot(no,w0[lv],v0[lv])
# ---- runtime weights: the torso is shared out over JamBot's spine by height
Wo={k:W[:,i].copy() for i,k in enumerate(bn) if k!='T'}; T=W[:,0]; y=p2[:,1]
st=lambda a,w: (lambda u:u*u*(3-2*u))(np.clip((y-a+w)/(2*w),0,1))
a1,a2,a3,a4=st(P['Spine'][1],.09),st(P['Spine1'][1],.08),st(P['Spine2'][1]-.03,.07),st(P['Neck'][1]+.055,.03)*0.35
Wo['Hips']=T*(1-a1); Wo['Spine']=T*a1*(1-a2); Wo['Spine1']=T*a1*a2*(1-a3); Wo['Spine2']=T*a1*a2*a3*(1-a4); Wo['Neck']=T*a1*a2*a3*a4
names=[k for k in WP if k in Wo]; WW=np.stack([Wo[k] for k in names],1)
# ---- parts, by texture island
from PIL import Image
im=np.asarray(Image.open(S+'color.jpg').convert('RGB')).astype(float); cls={}
for r in np.unique(root):
    k=np.where(root==r)[0]
    if mat[k[0]]!=0: continue
    m=uv[tri[k].ravel()].reshape(-1,3,2).mean(1); px=im[np.clip(((1-m[:,1])*1100).astype(int),0,1099),np.clip((m[:,0]*1100).astype(int),0,1099)].mean(0); c=co[lv[tri[k].ravel()]]
    cls[r]='Skin' if px[0]>1.2*px[2] and px[0]>120 else 'Shirt' if px[0]>140 else 'Accent' if px[1]>1.1*px[0] and px[1]>60 else 'Shoes' if c[:,1].max()<.14 else 'Body'
out={'parts':{}}
# weld by place, one Loop step, then calm the shoulder that was turned down from the scan's pose
_,first,wid=np.unique(np.round(co,5),axis=0,return_index=True,return_inverse=True); wid=wid.ravel()
def vnormal(t,p):
    f=np.cross(p[t[:,1]]-p[t[:,0]],p[t[:,2]]-p[t[:,0]]); n=np.zeros_like(p)
    for k in range(3): np.add.at(n,t[:,k],f)
    return n/(np.linalg.norm(n,axis=1)[:,None]+1e-12)
keep=np.array([r in cls for r in root])
for name in('Body','Shirt','Accent','Skin','Shoes'):
    ks=np.where([cls.get(r)==name for r in root])[0]; t0=wid[lv[tri[ks]]]; use,t=np.unique(t0,return_inverse=True); t=t.reshape(-1,3); ok=(t[:,0]!=t[:,1])&(t[:,1]!=t[:,2])&(t[:,0]!=t[:,2]); t=t[ok]; cor=tri[ks][ok].ravel()
    Pp=p2[first[use]]; Aw=WW[first[use]]; NC=[nn[cor],np.c_[uv[cor][:,0],1-uv[cor][:,1]]]
    if name=='Body':
        # trousers under the jacket go in a little; the jacket's skirt follows the thighs like the cloth under it
        tr=np.array([co[lv[tri[root==r].ravel()]][:,1].min()<.3 for r in root[ks]])[ok]; leg=np.zeros(len(Pp),bool); leg[t[tr].ravel()]=True; jk=np.zeros(len(Pp),bool); jk[t[~tr].ravel()]=True; vn=vnormal(t,Pp)
        lj=[names.index(x) for x in('LeftUpLeg','RightUpLeg','Hips')]
        sk=np.where(jk&~leg&(Pp[:,1]<1.03)&(np.abs(Pp[:,0])<.21))[0]; L=np.where(leg&(Pp[:,1]>.72))[0]
        D2=((Pp[sk][:,None]-Pp[L][None])**2).sum(2); o4=np.argsort(D2,1)[:,:5]; w5=1/(np.take_along_axis(D2,o4,1)+1e-5); w5/=w5.sum(1)[:,None]; got=(Aw[L][o4]*w5[...,None]).sum(1); f=(np.clip((1.03-Pp[sk][:,1])/.13,0,1)*.85)[:,None]
        near_arm=Aw[sk][:,[i for i,n_ in enumerate(names) if 'Arm' in n_ or 'Hand' in n_]].sum(1)<.02; sk,got,f=sk[near_arm],got[near_arm],f[near_arm]; Aw=Aw.copy(); Aw[sk]=Aw[sk]*(1-f)+got*f
        Pp=Pp.copy(); u=leg&~jk; Pp[u]-=vn[u]*(.013*np.clip((Pp[u][:,1]-.80)/.05,0,1))[:,None]; Pp[sk]+=vn[sk]*(.004*f)
        bt=(np.abs(Pp[:,0])<.05)&(Pp[:,1]>1.08)&(Pp[:,1]<1.27)&(Pp[:,2]>.05)
        t,Pp,Aw,NC=loop(t,Pp,Aw,NC,pin=bt)
    elif name!='Skin': t,Pp,Aw,NC=loop(t,Pp,Aw,NC)
    if name=='Body':
        m=np.zeros(len(Pp))
        for sd in('Left','Right'): m=np.maximum(m,np.exp(-(np.linalg.norm((Pp-(P[sd+'Arm']+np.array([0,.02,0])))*[1,.8,1],axis=1)/SH_R)**4))
        n0=vnormal(t,Pp); Pn=relax(t,Pp,np.clip(m*1.3,0,1),SH_IT); 
        # the padded shoulder line: rounder at the sleeve head
        for sd,sx in(('Left',1),('Right',-1)):
            q=Pn-P[sd+'Arm']; ox=q[:,0]*sx; k=np.exp(-((q[:,1]-.055)/.055)**2)*np.clip((ox+.02)/.07,0,1)*(np.abs(q[:,2])<.12); Pn[:,1]-=SH_DY*k*(q[:,1]>0); Pn[:,0]-=sx*SH_DX*k
        n1=vnormal(t,Pn); c=NC[0]; v=t.ravel(); ax=np.cross(n0[v],n1[v]); NC[0]=c+np.cross(ax,c); NC[0]/=np.linalg.norm(NC[0],axis=1)[:,None]; Pp=Pn
        # a sharper waist and a trouser leg that does not balloon
    idx={}; V=[]; I=[]; tv=t.ravel(); nc,uc=NC
    key=np.c_[tv,np.round(uc,5),np.round(nc,1)]
    u,fi,ii=np.unique(key,axis=0,return_index=True,return_inverse=True); ii=ii.ravel(); cnt=np.bincount(ii); nm=np.stack([np.bincount(ii,nc[:,k]) for k in range(3)],1); nm/=np.linalg.norm(nm,axis=1)[:,None]
    vi=tv[fi]; ww=Aw[vi]; o=np.argsort(-ww,1)[:,:4]; w4=np.take_along_axis(ww,o,1); w4/=w4.sum(1)[:,None]
    out['parts'][name]=dict(pos=Pp[vi].round(5).ravel().tolist(),nor=nm.round(4).ravel().tolist(),uv=uc[fi].round(5).ravel().tolist(),joints=o.ravel().tolist(),weights=w4.round(4).ravel().tolist(),index=ii.tolist())
    print(name,len(t),'tris',len(vi),'verts',Pp.min(0).round(3),Pp.max(0).round(3))
out['jointNames']=names
# finger joints move in to the smaller hand: new local translations
out['trans']={k:(WR[PAR[k]].T@(J2[k]-(J2[PAR[k]] if PAR[k] in J2 else P[PAR[k]]))).round(6).tolist() for k in J2 if 'Hand' in k and k[-1].isdigit()}
k='LeftHand'; dd=unit(P[k]-P['LeftForeArm']); a=P[k]-dd*.010; back=R2[k]@np.cross(unit(h('LeftHandIndex1')-h('LeftHandPinky1')),unit(h('LeftHandMiddle1')-h(k))); back=back-dd*(back@dd); back=unit(back)
back=back if back[0]>0 else -back
sel=np.array([cls.get(r)=='Skin' for r in root]); pts=p2[np.unique(lv[tri[sel].ravel()])]; r=pts-a; near=(np.abs(r@dd)<.007)&(pts[:,0]>0); r=r[near]-np.outer(r[near]@dd,dd); sd=np.cross(dd,back); c0=r.mean(0); r=r-c0
out['watch']=dict(p=(a+c0+dd*.026).tolist(),d=dd.tolist(),n=back.tolist(),rx=.0385,rz=.0295); print('watch',out['watch'])
json.dump(out,open(S+'body.json','w')); print('floor',p2[:,1].min().round(4),'max weightloss',float((1-np.sort(WW,1)[:,-4:].sum(1)).max().round(3)))
