"""Colours of the suit: his blue tie, a crisp white shirt; colour and normal map as WebP."""
import numpy as np
from PIL import Image, ImageFilter
import sys
T,O=(a.rstrip('/')+'/' for a in sys.argv[1:3])          # texture.py <the scan's Textures folder> <work folder>
import os; os.makedirs(O,exist_ok=True)
a=np.asarray(Image.open(T+'m020_body_color.tga').convert('RGB')).astype(np.float32); H=2048
y,x=np.mgrid[0:H,0:H]/H
lum=a@np.array([.3,.55,.15],np.float32)
# tie: his blue silk, the stripes stay as a tone-on-tone weave
tie=(y>.842)&(x>.355)&(x<.615)&(a[...,1]>a[...,0]*1.04)
k=np.clip(lum/150,0,1.3)[...,None]; blue=np.array([16,92,196],np.float32)*(0.42+0.62*k)+np.array([60,80,90],np.float32)*np.clip(k-.75,0,1)
a=np.where(tie[...,None],blue,a)
# shirt: crisp white
sh=(lum>70)&(np.abs(a[...,0]-a[...,2])<12)&(y<.62)&~tie
a=np.where(sh[...,None],np.clip(255*(np.clip(a/235,0,1)**.62),0,250),a)
c=Image.fromarray(np.clip(a,0,255).astype(np.uint8)); c.resize((1024,1024),Image.LANCZOS).save(O+'color.webp',quality=84,method=6)
n=Image.open(T+'m020_body_normal.tga').convert('RGB'); n.resize((1024,1024),Image.LANCZOS).save(O+'normal.webp',quality=88,method=6)
for f in('color','normal'): print(f,os.path.getsize(O+f+'.webp'))
Image.open(T+'m020_body_color.tga').convert('RGB').resize((1100,1100)).save(O+'color.jpg',quality=85)      # fit.py sorts the parts by this
