#!/usr/bin/env python3
"""Road-network material haul distances; standard library + curl, no browser."""
import argparse, concurrent.futures, datetime as dt, hashlib, json, math, subprocess, sys, threading, time
from pathlib import Path
from urllib.parse import urlencode
ROOT=Path(__file__).resolve().parents[1]
ENGINE='Valhalla auto shortest=true disable_hierarchy_pruning=true'
URL='https://valhalla1.openstreetmap.de/route'
def decode(s):
 i=lat=lon=0;out=[]
 while i<len(s):
  vals=[]
  for _ in range(2):
   shift=result=0
   while True:
    b=ord(s[i])-63;i+=1;result|=(b&31)<<shift;shift+=5
    if b<32:break
   vals.append(~(result>>1) if result&1 else result>>1)
  lat+=vals[0];lon+=vals[1];out.append([lon/1e6,lat/1e6])
 return out
def link(d,lat,lon):
 return 'https://www.google.com/maps/dir/?'+urlencode({'api':1,'origin':f"{d['lat']},{d['lon']}",'destination':f'{lat},{lon}','travelmode':'driving'})
def escape(s):return str(s).replace('|','\\|').replace('\n',' ')
def main():
 p=argparse.ArgumentParser();p.add_argument('--lat',type=float,required=True);p.add_argument('--lon',type=float,required=True);p.add_argument('--out',type=Path,required=True);p.add_argument('--sources',type=Path,default=ROOT/'assets/sources.json',help='Path to material sources JSON (see assets/sources.example.json)');p.add_argument('--refresh',action='store_true');p.add_argument('--limit',type=int);a=p.parse_args()
 if not math.isfinite(a.lat) or not math.isfinite(a.lon) or abs(a.lat)>90 or abs(a.lon)>180:p.error('Invalid lat/long')
 if a.limit is not None and a.limit<1:p.error('limit must be positive')
 src_path = a.sources if a.sources.exists() else (ROOT/'assets/sources.example.json')
 if not src_path.exists():p.error(f'Sources JSON not found: {a.sources}')
 raw=src_path.read_bytes();data=json.loads(raw);data=data[:a.limit] if a.limit else data
 digest=hashlib.sha256(raw).hexdigest();key={'lat':a.lat,'lon':a.lon,'sources_sha256':digest,'engine':ENGINE}
 a.out.mkdir(parents=True,exist_ok=True);result_path=a.out/'results.json';cache={};now=dt.datetime.now(dt.timezone.utc)
 if not a.refresh:
  for f in [ROOT/'assets/previous-result.json',result_path]:
   if not f.exists():continue
   old=json.loads(f.read_text(encoding='utf-8'))
   if old.get('key')==key:
    for r in old.get('rows',[]):
     try:age=(now-dt.datetime.fromisoformat(r['calculated_at'])).total_seconds()
     except (ValueError,KeyError):continue
     if 0<=age<7*86400 and 'km' in r:cache[r['id']]=r
 lock=threading.Lock();last=[0.0]
 def compute(d):
  if d['id'] in cache:return {**cache[d['id']], 'cached':True,'link':link(d,a.lat,a.lon)}
  r={**d,'link':link(d,a.lat,a.lon),'cached':False}
  payload={'locations':[{'lat':d['lat'],'lon':d['lon']},{'lat':a.lat,'lon':a.lon}],'costing':'auto','costing_options':{'auto':{'shortest':True,'disable_hierarchy_pruning':True}},'units':'kilometers'}
  for attempt in range(3):
   with lock:
    time.sleep(max(0,1.2-(time.monotonic()-last[0])));last[0]=time.monotonic()
   try:
    proc=subprocess.run(['curl','-sS','--max-time','40','-G',URL,'--data-urlencode','json='+json.dumps(payload,separators=(',',':'))],capture_output=True,text=True,timeout=45)
    if proc.returncode:raise RuntimeError(proc.stderr.strip() or f'curl exit {proc.returncode}')
    j=json.loads(proc.stdout);trip=j.get('trip',{})
    if trip.get('status')!=0 or not isinstance(trip.get('summary',{}).get('length'),(int,float)):raise RuntimeError(j.get('error','No route returned'))
    r.update(km=trip['summary']['length'],shapes=[leg['shape'] for leg in trip['legs']],warnings=trip.get('warnings',[]),calculated_at=dt.datetime.now(dt.timezone.utc).isoformat());r.pop('error',None);break
   except (RuntimeError,ValueError,KeyError,OSError,subprocess.TimeoutExpired) as e:
    r['error']=str(e)[:300]
    if attempt<2:time.sleep(2*(attempt+1))
  return r
 rows=[]
 with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
  for r in pool.map(compute,data):
   rows.append(r);tmp=result_path.with_suffix('.tmp');tmp.write_text(json.dumps({'key':key,'rows':rows},ensure_ascii=False), encoding='utf-8');tmp.replace(result_path)
   print(f"{len(rows)}/{len(data)} {r['code']} {r.get('km',r.get('error'))}",file=sys.stderr,flush=True)
 lines=[f'ไซต์: {a.lat}, {a.lon} — แหล่งวัสดุ → ไซต์ (ระยะขาเดียว)',f"สำเร็จ {sum('km' in r for r in rows)}/{len(rows)} แห่ง | {ENGINE}",'','ลิงก์เปิด Google Maps อาจเลือกแนวเส้นทางต่างจากระยะ Valhalla ที่คำนวณไว้','']
 for typ in dict.fromkeys(r['type'] for r in rows):
  lines.extend([f'**{typ}**','','| รหัส | แหล่งวัสดุ | จังหวัด | กม. | เปิดเส้นทาง | วันที่คำนวณ (UTC) |','|---|---|---|---:|---|---|'])
  for r in sorted((r for r in rows if r['type']==typ),key=lambda r:r.get('km',float('inf'))):
   dist=f"{r['km']:.2f}" if 'km' in r else 'คำนวณไม่สำเร็จ: '+escape(r.get('error',''))
   lines.append(f"| {escape(r['code'])} | {escape(r['name'])} | {escape(r['province'])} | {dist} | [เปิดเส้นทาง]({r['link']}) | {r.get('calculated_at','—')}{' (ผลเดิม)' if r.get('cached') else ''} |")
  lines.append('')
 (a.out/'table.md').write_text('\n'.join(lines),encoding='utf-8')
 features=[]
 for r in rows:
  if 'km' not in r:continue
  for shape in r.get('shapes',[]):features.append({'type':'Feature','properties':{k:r[k] for k in ['id','code','name','type','km']},'geometry':{'type':'LineString','coordinates':decode(shape)}})
 (a.out/'routes.geojson').write_text(json.dumps({'type':'FeatureCollection','features':features},ensure_ascii=False), encoding='utf-8')
 print(json.dumps({'success':sum('km' in r for r in rows),'total':len(rows),'table':str(a.out/'table.md'),'results':str(result_path)},ensure_ascii=False))
if __name__=='__main__':main()
