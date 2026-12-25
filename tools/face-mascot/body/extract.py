# blender -b -P extract.py -- fbx out.npz : mesh corners + weights + rest skeleton in metres, Y up, facing +Z
import bpy,sys,numpy as np,json
fbx,out=sys.argv[sys.argv.index('--')+1:][:2]
bpy.ops.wm.read_factory_settings(use_empty=True); bpy.ops.import_scene.fbx(filepath=fbx)
me=[o for o in bpy.data.objects if o.type=='MESH'][0]; ar=[o for o in bpy.data.objects if o.type=='ARMATURE'][0]
C=np.array([[1,0,0],[0,0,1],[0,-1,0]],float)
W=np.array(me.matrix_world); A=np.array(ar.matrix_world); m=me.data; nv=len(m.vertices)
co=np.empty(nv*3); m.vertices.foreach_get('co',co); co=co.reshape(-1,3)@W[:3,:3].T+W[:3,3]; co=co@C.T
m.calc_loop_triangles(); T=len(m.loop_triangles); lt=np.empty(T*3,int); m.loop_triangles.foreach_get('loops',lt); mi=np.empty(T,int); m.loop_triangles.foreach_get('material_index',mi)
lv=np.empty(len(m.loops),int); m.loops.foreach_get('vertex_index',lv); uv=np.empty(len(m.loops)*2); m.uv_layers.active.data.foreach_get('uv',uv); uv=uv.reshape(-1,2)
no=np.array([c.vector for c in m.corner_normals])@np.linalg.inv(W[:3,:3]); no/=np.linalg.norm(no,axis=1)[:,None]; no=no@C.T
vg=[g.name for g in me.vertex_groups]; w=np.zeros((nv,len(vg)))
for v in m.vertices:
    for g in v.groups: w[v.index,g.group]=g.weight
B=[b.name for b in ar.data.bones]; head=np.array([list(b.head_local) for b in ar.data.bones])@A[:3,:3].T+A[:3,3]; par=[b.parent.name if b.parent else '' for b in ar.data.bones]
np.savez_compressed(out,co=co,tri=lt.reshape(-1,3),mat=mi,lv=lv,uv=uv,no=no,w=w,vg=vg,bones=B,head=head@C.T,parent=par,mats=[s.name for s in me.material_slots])
H=head@C.T; print('BBOX',co.min(0),co.max(0))
for b,h,p in zip(B,H,par): 
    if ' R ' not in b: print('BONE',b,h.round(3),'<',p,'wt',round(float(w[:,vg.index(b)].sum()),1) if b in vg else '-')
