"""Mesh helpers for fit.py: Loop subdivision that keeps seams and creases, a non-shrinking smoother, texture islands."""
import numpy as np
def loop(tri,P,A,NC,crease=0.70,pin=None):
    """one Loop step. tri: faces into welded vertices, P positions, A per-vertex data (weights), NC: per-corner data list [normal, uv].
    Edges where the corner normals break stay sharp."""
    F=len(tri); nV=len(P); E={}; el=[]
    for f,(a,b,c) in enumerate(tri):
        for k,(i,j) in enumerate(((a,b),(b,c),(c,a))):
            e=(i,j) if i<j else (j,i)
            if e not in E: E[e]=len(el); el.append([])
            el[E[e]].append((f,k))
    EV=np.array(list(E.keys())); n=NC[0].reshape(F,3,3); mid=np.zeros((len(EV),3)); sharp=np.zeros(len(EV),bool)
    for i,fs in enumerate(el):
        a,b=EV[i]; m=(P[a]+P[b])/2; s=len(fs)!=2
        if not s:
            (f,k),(g,l)=fs; na=n[f,k] if tri[f][k]==a else n[f,(k+1)%3]; nb=n[g,l] if tri[g][l]==a else n[g,(l+1)%3]; s=(na@nb)<crease
            if not s: m=0.375*(P[a]+P[b])+0.125*(P[tri[f][(k+2)%3]]+P[tri[g][(l+2)%3]])
        sharp[i]=s; mid[i]=m
    nb=[[] for _ in range(nV)]; sb=[[] for _ in range(nV)]
    for i,(a,b) in enumerate(EV): nb[a].append(b); nb[b].append(a); (sb[a].append(b),sb[b].append(a)) if sharp[i] else None
    Q=P.copy()
    for v in range(nV):
        if len(sb[v])==2: Q[v]=.75*P[v]+.125*(P[sb[v][0]]+P[sb[v][1]])
        elif len(sb[v])==0 and len(nb[v])>2: k=len(nb[v]); be=(.625-(.375+.25*np.cos(2*np.pi/k))**2)/k; Q[v]=(1-k*be)*P[v]+be*P[nb[v]].sum(0)
    if pin is not None: Q[pin]=P[pin]; e=pin[EV[:,0]]&pin[EV[:,1]]; mid[e]=(P[EV[e,0]]+P[EV[e,1]])/2
    P2=np.r_[Q,mid]; A2=np.r_[A,(A[EV[:,0]]+A[EV[:,1]])/2]; T2=np.empty((F*4,3),int)
    ei=np.array([[nV+E[(min(tri[f][k],tri[f][(k+1)%3]),max(tri[f][k],tri[f][(k+1)%3]))] for k in range(3)] for f in range(F)])
    T2[0::4]=np.c_[tri[:,0],ei[:,0],ei[:,2]]; T2[1::4]=np.c_[tri[:,1],ei[:,1],ei[:,0]]; T2[2::4]=np.c_[tri[:,2],ei[:,2],ei[:,1]]; T2[3::4]=ei
    out=[]
    for c in NC:
        c=c.reshape(F,3,-1); m=[(c[:,k]+c[:,(k+1)%3])/2 for k in range(3)]; r=np.empty((F*4,3,c.shape[2])); r[0::4]=np.stack([c[:,0],m[0],m[2]],1); r[1::4]=np.stack([c[:,1],m[1],m[0]],1); r[2::4]=np.stack([c[:,2],m[2],m[1]],1); r[3::4]=np.stack(m,1); out.append(r.reshape(F*12,-1))
    out[0]/=np.linalg.norm(out[0],axis=1)[:,None]+1e-9
    return T2,P2,A2,out
def relax(tri,P,mask,it=10,lam=.5):
    e=np.unique(np.sort(np.r_[tri[:,[0,1]],tri[:,[1,2]],tri[:,[2,0]]],1),axis=0); deg=np.bincount(e.ravel(),minlength=len(P))[:,None]
    f=np.sort(np.r_[tri[:,[0,1]],tri[:,[1,2]],tri[:,[2,0]]],1); u,c=np.unique(f,axis=0,return_counts=True); bd=np.zeros(len(P),bool); bd[u[c==1].ravel()]=True; mask=mask*~bd
    P=P.copy()
    for i in range(it*2):
        s=np.zeros_like(P); np.add.at(s,e[:,0],P[e[:,1]]); np.add.at(s,e[:,1],P[e[:,0]]); L=s/np.maximum(deg,1)-P; P+=L*((lam if i%2==0 else -lam*0.9)*mask)[:,None]     # Taubin: smooths without shrinking
    return P
def islands(tri,lv,uv):
    """texture island of every triangle"""
    key={}; cid=np.empty(len(lv),int)
    for i in range(len(lv)): cid[i]=key.setdefault((lv[i],round(uv[i,0],4),round(uv[i,1],4)),len(key))
    p=np.arange(len(key))
    def f(a):
        while p[a]!=a: p[a]=p[p[a]]; a=p[a]
        return a
    for t in tri:
        a,b,c=(f(cid[x]) for x in t); p[b]=a; p[f(c)]=a
    return np.array([f(cid[t[0]]) for t in tri])
