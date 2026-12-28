#!/usr/bin/env python3
"""Query Thai DOH highway centerlines from a Shapefile ZIP. Coordinates WGS84, metres locally projected."""
import argparse, json, math, os, struct, zipfile
from pathlib import Path
import numpy as np
from scipy.signal import savgol_filter

DEFAULT_DATA = Path(os.environ.get("ROAD_GIS_ZIP", Path(__file__).resolve().parents[1] / "assets" / "highways.zip"))

def km(v):
    return float(v.replace('+', '')) if '+' not in v else 1000*int(v.split('+')[0])+float(v.split('+')[1])

def label(v):
    return f'{int(v//1000)}+{v%1000:06.2f}'

def records(data):
    n, header, width = struct.unpack_from('<IHH', data, 4)
    fields=[]; off=32
    while data[off]!=13:
        f=data[off:off+32]; fields.append((f[:11].split(b'\0')[0].decode(),f[16])); off+=32
    for i in range(n):
        off=header+i*width+1; row={}
        for key,size in fields:
            row[key]=data[off:off+size].decode('cp874','replace').strip();off+=size
        yield row

def shapes(data):
    off=100
    while off<len(data):
        length=struct.unpack_from('>I',data,off+4)[0]*2
        buf=data[off+8:off+8+length]
        count,vertices=struct.unpack_from('<II',buf,36)
        parts=list(struct.unpack_from('<'+'I'*count,buf,44)) + [vertices]
        p=np.frombuffer(buf,dtype='<f8',count=vertices*2,offset=44+count*4).reshape(-1,2).copy()
        yield [p[parts[i]:parts[i+1]] for i in range(count)]
        off+=8+length

def load(data_zip: Path = DEFAULT_DATA):
    if not data_zip.exists():
        raise FileNotFoundError(f"Highway Shapefile ZIP not found: {data_zip} (pass --shapefile-zip or set ROAD_GIS_ZIP)")
    out=[]
    with zipfile.ZipFile(data_zip) as z:
        for name in z.namelist():
            if not name.endswith('.shp') or name.endswith(('_E.shp','_S.shp')) or name.endswith('section.shp'):continue
            stem=name[:-4]
            for row,parts in zip(records(z.read(stem+'.dbf')),shapes(z.read(name))):
                if row['ROAD_CODE'].isdigit():
                    for part in parts:
                        if len(part)>1:out.append((row,part))
    return out

def metric(points):
    lat=math.radians(float(np.mean(points[:,1])))
    scale=np.array([111412.84*math.cos(lat)-93.5*math.cos(3*lat),111132.92-559.82*math.cos(2*lat)+1.175*math.cos(4*lat)])
    xy=(points-points[0])*scale
    dist=np.r_[0,np.cumsum(np.linalg.norm(np.diff(xy,axis=0),axis=1))]
    return xy,dist,scale

def station_on(points,xy,dist,scale,lat,lon):
    q=(np.array([lon,lat])-points[0])*scale
    start=xy[:-1]; vector=np.diff(xy,axis=0)
    t=np.clip(np.sum((q-start)*vector,axis=1)/np.maximum(np.sum(vector*vector,axis=1),1e-12),0,1)
    delta=np.linalg.norm(start+t[:,None]*vector-q,axis=1); j=int(np.argmin(delta))
    return float(dist[j]+t[j]*(dist[j+1]-dist[j])),float(delta[j])

def position(points,dist,s):
    return [round(float(np.interp(s,dist,points[:,1])),7),round(float(np.interp(s,dist,points[:,0])),7)]

def parse_anchor(v):
    k,lat,lon=v.split(','); return km(k),float(lat),float(lon)

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--shapefile-zip',type=Path,default=DEFAULT_DATA,help='Path to highway Shapefile ZIP (or set ROAD_GIS_ZIP)')
    p.add_argument('--road',required=True,help='highway number, e.g. 2')
    p.add_argument('--km',help='single station, e.g. 165+750')
    p.add_argument('--start',help='project start station')
    p.add_argument('--end',help='project end station')
    p.add_argument('--anchor',action='append',default=[],help='known station,lat,lon; repeat for both endpoints')
    p.add_argument('--curves',action='store_true')
    args=p.parse_args()
    if not args.km and not (args.start and args.end):p.error('provide --km or both --start and --end')
    requested=[km(v) for v in ([args.km] if args.km else [args.start,args.end])]
    anchors=[parse_anchor(v) for v in args.anchor]
    if len(anchors)>2:p.error('more than two anchors: use calibrate_reference.py for piecewise calibration; do not discard intermediate markers')
    if len(anchors)==2:
        if anchors[0][0]==anchors[1][0]:p.error('anchor stations must be distinct')
        if any(not min(a[0] for a in anchors)<=k<=max(a[0] for a in anchors) for k in requested):
            p.error('requested station outside bracketing anchors; extrapolation forbidden')
    candidates=[]
    for row,points in load(args.shapefile_zip):
        if int(row['ROAD_CODE'])!=int(args.road):continue
        low,high=sorted((float(row['KM_START']),float(row['KM_END'])))
        if not all(low-100<=v<=high+100 for v in requested):continue
        xy,dist,scale=metric(points);length=dist[-1]
        if not length:continue
        matches=[(k,*station_on(points,xy,dist,scale,la,lo)) for k,la,lo in anchors if low-100<=k<=high+100]
        error=sum(d for _,_,d in matches)
        candidates.append((error,row,points,xy,dist,scale,matches))
    if not candidates:p.error('no matching section for road and station; verify highway number and control section')
    candidates.sort(key=lambda c:c[0]);_,row,points,xy,dist,scale,matches=candidates[0]
    low=float(row['KM_START']);high=float(row['KM_END']);length=float(dist[-1]);warnings=[]
    warnings.append('anchor evidence is not validated by this script; camera coordinates and user-labelled pins are not verified milestones; establish STA and verified references before confirmed estimating')
    if matches and max(d for _,_,d in matches)>30:warnings.append('anchor >30 m from centerline; check highway or pin')
    # Determine geometry direction from supplied anchors; fallback compares geographic first point
    # to station orientation in original GIS; section endpoints generally ordered by station.
    if len(matches)>=2:
        k0,s0,_=matches[0];k1,s1,_=matches[1]
        slope=(s1-s0)/(k1-k0)
        if abs(slope)<1e-12:p.error('anchors project to the same geometry location; check marker coordinates')
        if slope<=0: warnings.append('geometry reverses station direction; anchors used for calibration')
        if not .7<=abs(slope)<=1.3:warnings.append('anchor distance differs >30% from station span; check inputs')
        def to_s(k):return s0+(k-k0)*slope
        def to_k(s):return k0+(s-s0)/slope
        calibration='two anchors'
    elif len(matches)==1:
        k0,s0,_=matches[0]
        slope=length/(high-low)
        def to_s(k):return s0+(k-k0)*slope
        def to_k(s):return k0+(s-s0)/slope
        calibration='one anchor, GIS length scaled by section length'
        warnings.append('station direction assumed increasing along GIS line')
    else:
        def to_s(k):return (k-low)*length/(high-low)
        def to_k(s):return low+s*(high-low)/length
        calibration='section endpoints, linear interpolation'
        warnings.append('station without measured kilometer pins is approximate; may shift at chainage equations or realignment')
    result={'road':row['ROAD_CODE'],'section':row['NAME'],'section_km':[label(low),label(high)],'calibration':calibration,'anchor_offsets_m':[round(m[2],2) for m in matches], 'warnings':warnings}
    result['chainage_status']='UNVERIFIED_INPUT_REFERENCES' if matches else 'UNVERIFIED_SECTION_INTERPOLATION'
    result['suitable_for_confirmed_estimate']=False
    result['points']=[{'km':label(k),'lat_lon':position(points,dist,np.clip(to_s(k),0,length))} for k in requested]
    if args.curves:
        # Resample at 5 m; smooth heading over ~100 m; candidate deflection >=3 degrees.
        a,b=sorted([to_s(k) for k in requested]);a=max(0,a);b=min(length,b)
        grid=np.arange(max(0,a-100),min(length,b+100)+.01,5)
        xx=np.column_stack([np.interp(grid,dist,xy[:,j]) for j in range(2)])
        smooth=np.column_stack([savgol_filter(xx[:,j],min(41,len(grid)//2*2-1),2) for j in range(2)])
        heading=np.unwrap(np.arctan2(np.gradient(smooth[:,1]),np.gradient(smooth[:,0])))
        curvature=np.gradient(heading,grid)
        # Group sustained turns by sign. Opposite bends must not be bridged.
        signed=np.where(curvature>1/8000,1,np.where(curvature<-1/8000,-1,0))
        for i in range(1,len(signed)-11):
            if signed[i-1] and signed[i]==0:
                same=np.where(signed[i:i+11]==signed[i-1])[0]
                opposite=np.where(signed[i:i+11]==-signed[i-1])[0]
                if len(same) and (not len(opposite) or same[0]<opposite[0]):signed[i:i+same[0]]=signed[i-1]
        groups=[];start=0
        for j in range(1,len(signed)+1):
            if j==len(signed) or signed[j]!=signed[start]:
                if signed[start]:groups.append((start,j))
                start=j
        curves=[]
        for i,j in groups:
            x=max(a,grid[i]);y=min(b,grid[j-1]);theta=heading[j-1]-heading[i]
            if y-x<60 or abs(math.degrees(theta))<3:continue
            radius=abs((y-x)/theta)
            curves.append({'start_km':label(to_k(x)),'end_km':label(to_k(y)), 'start_lat_lon':position(points,dist,x),'end_lat_lon':position(points,dist,y),'length_m':round(y-x),'estimated_radius_m':round(radius),'direction':('left' if theta>0 else 'right') if to_s(requested[-1])>=to_s(requested[0]) else ('right' if theta>0 else 'left')})
        result['curves']=curves
        result['warnings'].append('curves/radii screened from GIS centerline; verify PC/PT and widening with surveyed design')
    print(json.dumps(result,ensure_ascii=False,indent=2))
if __name__=='__main__':main()
