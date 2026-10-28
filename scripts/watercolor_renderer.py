"""Render polygon groups over a separately painted, intact decorative background."""
from pathlib import Path
import math
import cv2
import numpy as np

def curve_polygon(path,sx,sy):
    points=[];at=None
    for cmd in path:
        if cmd[0]=='M': at=np.array(cmd[1:3],np.float64);points.append(at)
        elif cmd[0]=='C':
            b,c,d=(np.array(cmd[i:i+2],np.float64) for i in (1,3,5))
            length=sum(np.linalg.norm(v-u) for u,v in [(at,b),(b,c),(c,d)])
            for t in np.linspace(0,1,max(8,int(length/3)))[1:]:
                points.append((1-t)**3*at+3*(1-t)**2*t*b+3*(1-t)*t*t*c+t**3*d)
            at=d
        elif cmd[0]=='L': at=np.array(cmd[1:3],np.float64);points.append(at)
    return np.rint(np.array(points)*[sx,sy]).astype(np.int32)

def foreground_paths(e,cfg):
    if e.get('cutouts'):return e['cutouts']
    return [{'path':[['M',*poly[0]]]+[['L',*pt] for pt in poly[1:]]+[['Z']],
             'matte':e['matte'],'edgeFeatherPx':0} for poly in e.get('polygons',[])]

class WatercolorRenderer:
    def __init__(self,image,cfg,width,arrival,smooth):
        self.cfg=cfg;self.w=width;self.h=round(width*cfg['canvas']['height']/cfg['canvas']['width']/2)*2
        self.smooth=smooth;self.items=[];self.full_mattes=[]
        def read(p): return cv2.resize(cv2.imdecode(np.frombuffer(Path(p).read_bytes(),np.uint8),cv2.IMREAD_COLOR),(self.w,self.h),interpolation=cv2.INTER_AREA)
        self.source=read(image);self.background=read(Path(image).parent/cfg['backgroundImage'])
        bg=cfg.get('backgroundColor','#F6FBFF').lstrip('#')
        self.bg=np.array([int(bg[i:i+2],16) for i in (4,2,0)],np.uint8)
        sx=self.w/cfg['canvas']['width'];sy=self.h/cfg['canvas']['height']
        ink=smooth(np.clip((255-self.source.min(axis=2).astype(np.float32)-8)/65,0,1))
        for e in cfg['elements']:
            r=e['region'];x=math.floor(r['x']*sx);y=math.floor(r['y']*sy)
            x2=min(self.w,math.ceil((r['x']+r['width'])*sx));y2=min(self.h,math.ceil((r['y']+r['height'])*sy))
            matte=np.ones((self.h,self.w),np.float32) if e['type']=='background' else np.zeros((self.h,self.w),np.float32)
            for cut in foreground_paths(e,cfg):
                hard=np.zeros((self.h,self.w),np.uint8)
                cv2.fillPoly(hard,[curve_polygon(cut['path'],sx,sy)],1)
                edge=cut.get('edgeFeatherPx',12)*sx
                shape=np.clip(cv2.GaussianBlur(hard.astype(np.float32),(0,0),max(.5,edge/2)),0,1) if edge else hard.astype(np.float32)
                if cut.get('matte')=='ink':shape*=ink
                matte=np.maximum(matte,shape)
            for protected in ([] if e['type']=='background' else e['reveal'].get('protectedRegions',[])):
                px=math.floor(protected['x']*sx);py=math.floor(protected['y']*sy)
                px2=math.ceil((protected['x']+protected['width'])*sx);py2=math.ceil((protected['y']+protected['height'])*sy)
                matte[py:py2,px:px2]=0
            self.items.append((e,(x,y,x2,y2),matte[y:y2,x:x2],arrival(r,e['reveal'].get('seed',e['sequence']))))
            self.full_mattes.append(matte)
        self.occupied=[(m>.02)&(ink>.15) for m in self.full_mattes]
        if cfg.get('protectFutureForeground'):
            future=np.zeros((self.h,self.w),np.uint8)
            radius=max(1,round(3*sx));kernel=cv2.getStructuringElement(cv2.MORPH_ELLIPSE,(radius*2+1,radius*2+1))
            for i in range(len(self.items)-1,0,-1):
                e,(x,y,x2,y2),matte,field=self.items[i]
                matte=matte*(1-future[y:y2,x:x2])
                self.items[i]=(e,(x,y,x2,y2),matte,field)
                # Protection must stay inside a future group's real coverage.
                # Otherwise the guard erases pixels that no later group paints,
                # leaving hairline background seams along shared polygon edges.
                guard=cv2.dilate(self.occupied[i].astype(np.uint8),kernel)
                future|=guard*(self.full_mattes[i]>.02).astype(np.uint8)
        self.final=self.frame(cfg['sceneDurationMs'])

    def frame(self,t):
        frame=np.empty_like(self.source);frame[:]=self.bg
        f=self.cfg['bloom']['feather']
        for e,(x,y,x2,y2),matte,field in self.items:
            p=min(1,max(0,(t-e['reveal']['startMs'])/e['reveal']['durationMs']))
            if not p:continue
            alpha=matte if p>=1 else cv2.resize(self.smooth(np.clip((p*(1+f)-field)/f,0,1)),(x2-x,y2-y),interpolation=cv2.INTER_LINEAR)*matte
            source=self.background if e['type']=='background' else self.source
            frame[y:y2,x:x2]=np.rint(frame[y:y2,x:x2]*(1-alpha[:,:,None])+source[y:y2,x:x2]*alpha[:,:,None]).astype(np.uint8)
        return frame

    def verify(self):
        assert np.all(self.frame(0)==self.bg)
        bg_end=self.items[0][0]['reveal']['durationMs']
        assert np.array_equal(self.frame(bg_end),self.background),'完整底图不能扣除后续内容'
        assert np.array_equal(self.frame(self.cfg['sceneDurationMs']-1),self.final)
        assert all(e['reveal']['startMs']>=bg_end for e,_,_,_ in self.items[1:])
        assert all(e['reveal']['startMs']+e['reveal']['durationMs']<=self.cfg['sceneDurationMs']-self.cfg.get('endingHoldMs',500) for e,_,_,_ in self.items)
        for e,box,matte,field in self.items:
            assert matte.min()>=0 and matte.max()<=1
            for cut in foreground_paths(e,self.cfg):
                assert any(c[0] in {'C','L'} for c in cut['path'])
            masks=[self.smooth(np.clip((p*(1+self.cfg['bloom']['feather'])-field)/self.cfg['bloom']['feather'],0,1)) for p in (.2,.5,.8)]
            assert np.all(masks[0]<=masks[1]) and np.all(masks[1]<=masks[2])
        if self.cfg.get('protectFutureForeground'):
            for i,(e,_,_,_) in enumerate(self.items[1:],1):
                before=self.frame(e['reveal']['startMs']-1)
                for j,(other,_,_,_) in enumerate(self.items[1:],1):
                    if j>i and other['reveal']['startMs']<e['reveal']['startMs']:
                        raise AssertionError('后续模块时序不得早于前序模块')
                assert np.array_equal(before[self.occupied[i]],self.background[self.occupied[i]]),'未开始模块的笔墨不得提前露出: '+e['label']
        return {'intactIndependentBackground':True,'polygonContours':self.cfg.get('renderMode')=='polygon_watercolor_groups','preservedSourceColor':True,'monotonicDiffusion':True,'contentTimingPreserved':True}
