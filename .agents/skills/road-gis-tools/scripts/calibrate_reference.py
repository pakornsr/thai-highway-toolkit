#!/usr/bin/env python3
"""Piecewise local linear-reference calibration, NEVER extrapolates.

Anchor s_m is the estimated *marker* projection distance along the chosen GIS
geometry, not the Street View camera distance. marker_m is read official chainage.
u_s_m bounds marker s-position uncertainty; output bounds propagate that only.
They do not include unmeasured centerline, datum or marker-label systematic errors.
No operational anchors are supplied: current evidence is insufficient.
"""
from dataclasses import dataclass
from bisect import bisect_right

@dataclass(frozen=True)
class Anchor:
    road: str
    control: str
    marker_m: float
    s_m: float
    u_s_m: float
    verified: bool
    evidence: str

class Calibration:
    def __init__(self, anchors):
        self.anchors=sorted(anchors,key=lambda a:a.marker_m)
        a=self.anchors
        if len(a)<2:raise ValueError('At least two verified markers are required')
        if len({(x.road,x.control) for x in a})!=1:raise ValueError('Do not mix roads/control sections')
        if any(not x.verified or not x.evidence or x.u_s_m<0 for x in a):raise ValueError('All markers need verification, evidence and nonnegative uncertainty')
        if any(y.marker_m<=x.marker_m for x,y in zip(a[:-1],a[1:])):raise ValueError('Duplicate station')
        differences=[y.s_m-x.s_m for x,y in zip(a[:-1],a[1:])]
        self.direction=1 if differences[0]>0 else -1
        if any(d*self.direction<=0 for d in differences):raise ValueError('Geometry order reverses or repeats; check route/topology/markers')
        if any(abs(y.s_m-x.s_m)<=x.u_s_m+y.u_s_m for x,y in zip(a[:-1],a[1:])):raise ValueError('Anchor position uncertainty overlaps; insufficient support')
    def station_to_geometry(self,k):
        a=self.anchors
        if not a[0].marker_m<=k<=a[-1].marker_m:raise ValueError('Extrapolation forbidden; obtain surrounding markers')
        j=min(max(bisect_right([x.marker_m for x in a],k)-1,0),len(a)-2);x,y=a[j:j+2]
        t=(k-x.marker_m)/(y.marker_m-x.marker_m)
        s=(1-t)*x.s_m+t*y.s_m;u=(1-t)*x.u_s_m+t*y.u_s_m
        return {'s_m':s,'s_interval_m':[s-u,s+u],'marker_bracket_m':[x.marker_m,y.marker_m],
                'geometry_m_per_station_m':(y.s_m-x.s_m)/(y.marker_m-x.marker_m),
                'uncertainty_scope':'anchor-position bounds only; independent QA and geometry accuracy still required'}

def tests():
    # Synthetic anchors only: a known varying offset/scale must interpolate
    # piecewise, and reverse geometry must remain a supported ordered route.
    a=[Anchor('TEST','X',0,100,2,True,'synthetic'),Anchor('TEST','X',1000,1110,4,True,'synthetic'),Anchor('TEST','X',2000,2100,2,True,'synthetic')]
    c=Calibration(a)
    assert c.station_to_geometry(500)['s_m']==605
    assert c.station_to_geometry(1500)['s_m']==1605
    assert c.station_to_geometry(500)['s_interval_m']==[602,608]
    reverse=Calibration([Anchor('TEST','X',0,2100,2,True,'synthetic'),Anchor('TEST','X',1000,1110,4,True,'synthetic')])
    assert reverse.station_to_geometry(500)['s_m']==1605
    for anchors,k in [(a,2001),(a,-1),([a[0]],0),([a[0],Anchor('TEST','X',1000,1110,4,False,'synthetic')],500)]:
        try:Calibration(anchors).station_to_geometry(k)
        except ValueError:pass
        else:raise AssertionError('Unverified/single-anchor/extrapolation must fail')
    print('PASS: piecewise scaling, uncertainty bounds, reverse orientation, no extrapolation, verified-anchor gates')
if __name__=='__main__':tests()
