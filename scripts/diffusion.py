"""Deterministic watercolor diffusion shared with the preview canvas."""
import math
import numpy as np

def smooth(x):return x*x*(3-2*x)
def noise(x,y,s):
    ix=np.floor(x);iy=np.floor(y);fx=smooth(x-ix);fy=smooth(y-iy)
    def hash(a,b):
        v=np.sin(a*127.1+b*311.7+s*17.3)*43758.5453
        return v-np.floor(v)
    a=hash(ix,iy);b=hash(ix+1,iy);c=hash(ix,iy+1);d=hash(ix+1,iy+1)
    return (a+(b-a)*fx)*(1-fy)+(c+(d-c)*fx)*fy

def arrival(region,seed):
    w,h=region['width'],region['height']
    gw=max(12,int(math.floor(384*w/max(w,h)+.5)))
    gh=max(12,int(math.floor(384*h/max(w,h)+.5)))
    u,v=np.meshgrid(np.linspace(0,1,gw),np.linspace(0,1,gh))
    a=u+.095*(noise(u*2.5,v*2.5,seed+1)-.5)
    b=v+.095*(noise(u*2.5,v*2.5,seed+2)-.5)
    cx=.46+.055*math.sin(seed);cy=.49+.045*math.cos(seed)
    d1=np.hypot((a-cx)/.78,(b-cy)/.74)
    d2=np.hypot((a-.25)/.80,(b-.65)/.78)+.08
    d3=np.hypot((a-.73)/.80,(b-.31)/.78)+.13
    raw=np.minimum(np.minimum(d1,d2),d3)+.12*(noise(u*3,v*3,seed+3)-.5)+.06*(noise(u*8,v*8,seed+4)-.5)+.018*(noise(u*33,v*33,seed+5)-.5)
    return ((raw-raw.min())/(raw.max()-raw.min())).astype(np.float32)

