#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
nearby_features.py —— 在 KML 坐标点附近抓取 道路/高速/河流 等 OSM 要素
====================================================================
两种模式（结果可二选一，也可交叉校验）：
  1) --mode online   走 Overpass API（多端点重试 + 退避，专治你日志里的 502/超时）
  2) --mode offline  走本地离线 OSM 数据（Geofabrik .osm.pbf -> GeoJSON -> 空间匹配），断网也能跑

输出：CSV，每个 KML 点对应最近的若干条 道路/高速/河流 及名称/等级/距离(米)。
依赖：  online:  pip install requests
        offline: pip install shapely
        读 KML : 标准库即可

离线数据准备（一次性）：
  wget https://download.geofabrik.de/asia/china-latest.osm.pbf
  osmium tags-filter china-latest.osm.pbf w/highway w/waterway -o rw.pbf
  osmium extract -b 103.5,30.1,104.9,31.2 rw.pbf -o rw_small.pbf   # bbox=左,下,右,上(WGS84)
  osmium export rw_small.pbf -f geojson -o rw.geojson
  python3 nearby_features.py --mode offline --kml my.kml --geojson rw.geojson -o result.csv
"""
import argparse, csv, json, math, sys, time, xml.etree.ElementTree as ET

OVERPASS_ENDPOINTS = [
    "https://overpass-api.de/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
    "https://overpass.private.coffee/api/interpreter",
    "https://overpass.osm.ch/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass-api.de/api/interpreter",
]
KML_NS = "{http://www.opengis.net/kml/2.2}"

def parse_kml_points(path):
    root = ET.parse(path).getroot(); pts = []
    for pm in root.iter(KML_NS + "Placemark"):
        ne = pm.find(KML_NS + "name")
        name = ne.text if (ne is not None and ne.text) else ""
        for co in pm.iter(KML_NS + "coordinates"):
            for t in co.text.strip().split():
                p = t.split(",")
                if len(p) >= 2:
                    try: pts.append((name, float(p[0]), float(p[1])))
                    except ValueError: pass
    if not pts:
        for co in root.iter():
            if co.tag.endswith("coordinates") and co.text:
                for t in co.text.strip().split():
                    p = t.split(",")
                    if len(p) >= 2:
                        try: pts.append(("", float(p[0]), float(p[1])))
                        except ValueError: pass
    return pts

def haversine_m(lo1, la1, lo2, la2):
    R=6371000.0; p1,p2=math.radians(la1),math.radians(la2)
    dp=math.radians(la2-la1); dl=math.radians(lo2-lo1)
    a=math.sin(dp/2)**2+math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2*R*math.asin(math.sqrt(a))

def bbox(lon, lat, r):
    dlat=r/111320.0; dlon=r/(111320.0*(math.cos(math.radians(lat)) or 1))
    return (lat-dlat, lon-dlon, lat+dlat, lon+dlon)

def query_overpass_one(ep, lon, lat, r, timeout=30):
    import requests
    s,w,n,e = bbox(lon, lat, r); box=f"({s},{w},{n},{e})"
    q = ('[out:json][timeout:25];'
         f'(way["highway"]{box};way["waterway"]{box};);out body tags qt;')
    r_ = requests.post(ep, data={"data": q}, timeout=timeout,
        headers={"Content-Type":"application/x-www-form-urlencoded",
                 "User-Agent":"nearby-features/1.0"})
    r_.raise_for_status(); return r_.json()

def online_search(pts, radius, max_feat, out_csv):
    rows=[]
    for i,(name,lon,lat) in enumerate(pts,1):
        data=None; last=None
        for ep in OVERPASS_ENDPOINTS:
            ok=False
            for attempt in range(2):
                try: data=query_overpass_one(ep,lon,lat,radius); ok=True; break
                except Exception as ex:
                    last=ex; time.sleep(2+attempt*3)
            if ok: break
            print(f"[warn] {ep} 失败({type(last).__name__})，换端点…", file=sys.stderr)
        if data is None:
            print(f"[error] 第{i}点({lon},{lat}) 全部端点失败：{last}", file=sys.stderr); continue
        feats=[]
        for el in data.get("elements", []):
            if el.get("type")!="way": continue
            tags=el.get("tags", {})
            if "highway" in tags: kind="highway"
            elif "waterway" in tags: kind="waterway"
            else: continue
            nodes=el.get("geometry") or []
            if not nodes: continue
            dist=min(haversine_m(lon,lat,nd["lon"],nd["lat"]) for nd in nodes)
            feats.append((dist,kind,tags.get("name",""),
                          tags.get("highway") or tags.get("waterway",""), tags.get("ref","")))
        feats.sort(key=lambda x:x[0])
        for dist,kind,fnm,fcls,ref in feats[:max_feat]:
            rows.append([i,name,f"{lon:.6f}",f"{lat:.6f}",kind,fnm,fcls,ref,round(dist,1)])
        print(f"[ok] 第{i}点 命中 {len(feats)} 条", file=sys.stderr)
    write_csv(rows,out_csv)

def offline_search(pts, geojson_path, radius, max_feat, out_csv):
    from shapely.geometry import shape, Point
    from shapely.strtree import STRtree
    gj=json.load(open(geojson_path, encoding="utf-8"))
    geoms=[]; props=[]
    for f in gj.get("features", []):
        g=shape(f["geometry"])
        if g.is_empty: continue
        geoms.append(g); p=f.get("properties",{})
        kind="highway" if p.get("highway") else ("waterway" if p.get("waterway") else None)
        props.append((kind,p.get("name",""),p.get("highway") or p.get("waterway",""),p.get("ref","")))
    tree=STRtree(geoms); rows=[]
    for i,(name,lon,lat) in enumerate(pts,1):
        s,w,n,e=bbox(lon,lat,radius)
        search=shape({"type":"Polygon","coordinates":[[[w,s],[e,s],[e,n],[w,n],[w,s]]]})
        cand=tree.query(search); feats=[]
        p0=Point(lon,lat)
        for ci in cand:
            g=geoms[int(ci)]
            dd=g.distance(p0)*111320.0
            feats.append((dd,*props[int(ci)]))
        feats.sort(key=lambda x:x[0])
        for dist,kind,fnm,fcls,ref in feats[:max_feat]:
            if dist<=radius:
                rows.append([i,name,f"{lon:.6f}",f"{lat:.6f}",kind,fnm,fcls,ref,round(dist,1)])
    write_csv(rows,out_csv)

def write_csv(rows,out_csv):
    header=["point_id","point_name","lon","lat","要素类型","名称","等级/类型","编号ref","最近距离(米)"]
    with open(out_csv,"w",newline="",encoding="utf-8-sig") as f:
        w=csv.writer(f); w.writerow(header); w.writerows(rows)
    print(f"[done] 写入 {len(rows)} 行 -> {out_csv}", file=sys.stderr)

def main():
    ap=argparse.ArgumentParser(description="KML 点附近 道路/高速/河流 抓取工具")
    ap.add_argument("--mode",choices=["online","offline"],default="online")
    ap.add_argument("--kml",required=True)
    ap.add_argument("--radius",type=float,default=1000,help="搜索半径(米),默认1000")
    ap.add_argument("--max-features",type=int,default=5,help="每点保留最近N条,默认5")
    ap.add_argument("--geojson",help="offline:osmium export 出的道路/水系 geojson")
    ap.add_argument("-o","--out",default="nearby_features.csv")
    a=ap.parse_args()
    pts=parse_kml_points(a.kml)
    print(f"[info] 解析到 {len(pts)} 个坐标点", file=sys.stderr)
    if not pts: sys.exit("KML 里没找到 Point 坐标。")
    if a.mode=="online": online_search(pts,a.radius,a.max_features,a.out)
    else:
        if not a.geojson: sys.exit("offline 模式必须用 --geojson 指定离线数据。")
        offline_search(pts,a.geojson,a.radius,a.max_features,a.out)

if __name__=="__main__": main()
