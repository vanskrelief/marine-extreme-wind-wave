"""巴威复合事件原型：四邻域区域、时间有向图、事件族及敏感性分析。

运行：.venv-wind/Scripts/python.exe identify_events.py
所有输出由run_member_b统一保存到outputs/member_B_runs/<run_id>；输入只读。
"""
from pathlib import Path
from collections import deque
import json
import numpy as np
import pandas as pd
import xarray as xr

ROOT=Path(__file__).resolve().parents[2]
OUT=ROOT/'outputs/event_identification'
R=6371.0088

def distance(a,b,c,d):
    a,b,c,d=map(np.deg2rad,(a,b,c,d))
    h=np.sin((c-a)/2)**2+np.cos(a)*np.cos(c)*np.sin((d-b)/2)**2
    return R*2*np.arcsin(np.sqrt(np.clip(h,0,1)))

def components(mask, periodic_longitude=False):
    """只沿四邻域搜索，绝不跨越未选中格点。"""
    seen=np.zeros(mask.shape,bool); result=[]
    for y,x in zip(*np.where(mask)):
        if seen[y,x]: continue
        seen[y,x]=True; q=deque([(y,x)]); cells=[]
        while q:
            a,b=q.popleft(); cells.append((a,b))
            for c,d in ((a-1,b),(a+1,b),(a,b-1),(a,b+1)):
                if periodic_longitude:
                    d %= mask.shape[1]
                if 0<=c<mask.shape[0] and 0<=d<mask.shape[1] and mask[c,d] and not seen[c,d]:
                    seen[c,d]=True; q.append((c,d))
        result.append(np.array(cells,dtype=int))
    return result

def link(a,b,area,lat,lon,cfg,*,area_fraction_atol=0.):
    common=np.intersect1d(a['cells'],b['cells'])
    overlap=float(area[common].sum()/min(a['area_km2'],b['area_km2']))
    center=float(distance(a['latitude'],a['longitude'],b['latitude'],b['longitude']))
    ratio=min(a['area_km2'],b['area_km2'])/max(a['area_km2'],b['area_km2'])
    near=0. if common.size else float(distance(lat[a['cells']][:,None],lon[a['cells']][:,None],lat[b['cells']][None,:],lon[b['cells']][None,:]).min())
    primary=overlap>=cfg['minimum_overlap']-area_fraction_atol and center<=cfg['maximum_centroid_distance_km_when_overlapping']
    fallback=center<=cfg['fallback_centroid_distance_km'] and near<=cfg['fallback_minimum_cell_center_distance_km'] and ratio>=cfg['fallback_minimum_area_ratio']-area_fraction_atol
    return (('overlap' if primary else 'fallback') if primary or fallback else None),overlap,center,near,ratio


def build_review_queue(edges, nodes):
    """列出需要人工判读的连接；只给证据，不替D成员作审核结论。"""
    rows = []
    for edge in edges:
        source = nodes[edge['source'] - 1]
        target = nodes[edge['target'] - 1]
        reasons = []
        if edge['method'] == 'fallback':
            reasons.append('fallback_connection')
        if source['outdegree'] > 1:
            reasons.append('split_branch')
        if target['indegree'] > 1:
            reasons.append('merge_branch')
        if not reasons:
            continue
        source_event = source.get('event_id')
        target_event = target.get('event_id')
        rows.append(dict(
            review_id=f"R-{edge['source']:04d}-{edge['target']:04d}",
            source=edge['source'], target=edge['target'],
            source_time_utc=source['time_utc'], target_time_utc=target['time_utc'],
            event_id=source_event if source_event == target_event else None,
            review_reasons=';'.join(reasons), method=edge['method'],
            overlap_fraction=edge['overlap_fraction'],
            centroid_distance_km=edge['centroid_distance_km'],
            nearest_cell_distance_km=edge['nearest_cell_distance_km'],
            area_ratio=edge['area_ratio'],
            source_indegree=source['indegree'], source_outdegree=source['outdegree'],
            target_indegree=target['indegree'], target_outdegree=target['outdegree'],
            review_status='not_reviewed', reviewer=None, review_decision=None,
            review_note=None,
        ))
    return rows

def run(ds,track,cfg,folder,thresholds,context):
    folder.mkdir(parents=True,exist_ok=True)
    U=ds.u10_speed.values; H=ds.hs.values; valid=ds.joint_valid.values==1
    times=pd.DatetimeIndex(ds.valid_time.values)
    assert np.all(np.diff(times.values)==np.timedelta64(3,'h'))
    assert np.allclose(np.abs(np.diff(ds.latitude)),.5) and np.allclose(np.diff(ds.longitude),.5)
    lat,lon=np.meshgrid(ds.latitude.values,ds.longitude.values,indexing='ij'); lat=lat.ravel();lon=lon.ravel()
    area=R**2*np.deg2rad(.5)*(np.sin(np.deg2rad(lat+.25))-np.sin(np.deg2rad(lat-.25)))
    core=valid&(U>=thresholds.wind_threshold_ms.values)&(H>=thresholds.hs_threshold_m.values)
    labels=np.zeros(U.shape,np.int32); nodes=[]; bytime=[]; rejected=0
    nlat,nlon=U.shape[1:]
    for t in range(len(times)):
        ids=[]
        for cells in components(core[t]):
            if len(cells)<cfg['minimum_component_cells']:
                rejected+=1;continue
            ix=np.ravel_multi_index(cells.T,(nlat,nlon)); weights=area[ix]; node_id=len(nodes)+1
            clat=float(np.average(lat[ix],weights=weights));clon=float(np.average(lon[ix],weights=weights))
            tr=track.reindex([times[t]]).iloc[0]
            known=bool(pd.notna(tr.latitude) and pd.notna(tr.longitude))
            dist=distance(lat[ix],lon[ix],tr.latitude,tr.longitude) if known else np.full(len(ix),np.nan)
            fraction=float(weights[dist<=cfg['typhoon_association']['radius_km']].sum()/weights.sum()) if known else None
            invalid_touch=any(0<=yy<nlat and 0<=xx<nlon and not valid[t,yy,xx] for y,x in cells for yy,xx in [(y-1,x),(y+1,x),(y,x-1),(y,x+1)])
            row=dict(node_id=node_id,t=t,time_utc=times[t].isoformat()+'Z',cells=ix,cell_count=len(ix),area_km2=float(weights.sum()),latitude=clat,longitude=clon,
                lat_min=float(lat[ix].min()),lat_max=float(lat[ix].max()),lon_min=float(lon[ix].min()),lon_max=float(lon[ix].max()),
                spatial_boundary_touched=bool(np.any((cells[:,0]==0)|(cells[:,0]==nlat-1)|(cells[:,1]==0)|(cells[:,1]==nlon-1))),invalid_boundary_touched=bool(invalid_touch),
                track_known=known,area_fraction_within_radius=fraction,associated_node=bool(known and fraction>=cfg['typhoon_association']['minimum_component_area_fraction_in_radius']),
                minimum_center_distance_km=float(dist.min()) if known else None,
                centroid_center_distance_km=float(distance(clat,clon,tr.latitude,tr.longitude)) if known else None)
            for key,values in [('wind',U),('wave',H)]:
                peak=int(ix[np.argmax(values[t].ravel()[ix])]);row.update({key+'_peak':float(values[t].ravel()[peak]),key+'_peak_lat':float(lat[peak]),key+'_peak_lon':float(lon[peak])})
            nodes.append(row);ids.append(node_id);labels[t].ravel()[ix]=node_id
        bytime.append(ids)
    edges=[]; parents={n['node_id']:[] for n in nodes}; children={n['node_id']:[] for n in nodes}
    for t in range(len(times)-1):
        for a in bytime[t]:
            for b in bytime[t+1]:
                method,ov,cd,nd,ratio=link(nodes[a-1],nodes[b-1],area,lat,lon,cfg['tracking'])
                if method:
                    edges.append(dict(source=a,target=b,method=method,overlap_fraction=ov,centroid_distance_km=cd,nearest_cell_distance_km=nd,area_ratio=ratio))
                    parents[b].append(a);children[a].append(b)
    # 动态规划验证连续路径长度；按时间生成节点，所以父节点总在前。
    for n in nodes:
        ps=parents[n['node_id']]
        n['path_length']=1+max([nodes[p-1]['path_length'] for p in ps],default=0)
        n['associated_path_length']=(1+max([nodes[p-1]['associated_path_length'] for p in ps],default=0)) if n['associated_node'] else 0
        n['indegree']=len(ps);n['outdegree']=len(children[n['node_id']])
    groups=[];seen=set()
    for n in nodes:
        root=n['node_id']
        if root in seen:continue
        q=[root];seen.add(root);group=[]
        while q:
            a=q.pop();group.append(a)
            for b in parents[a]+children[a]:
                if b not in seen:seen.add(b);q.append(b)
        groups.append(group)
    groups.sort(key=lambda g:min((nodes[i-1]['t'],nodes[i-1]['latitude'],nodes[i-1]['longitude']) for i in g))
    events=[];eventmask=np.zeros_like(labels); series=[]
    for group in groups:
        ns=[nodes[i-1] for i in group]
        if max(n['path_length'] for n in ns)<cfg['minimum_consecutive_nodes_on_directed_path']:continue
        ts=sorted(set(n['t'] for n in ns));span=(times[ts[-1]]-times[ts[0]]).total_seconds()/3600
        if span<cfg['minimum_sampled_span_hours']:continue
        eid=f"{cfg['case_id']}-C{len(events)+1:03d}";number=len(events)+1
        for n in ns:n['event_id']=eid;eventmask[n['t']].ravel()[n['cells']]=number
        associated=max(n['associated_path_length'] for n in ns)>=cfg['typhoon_association']['minimum_consecutive_associated_nodes_on_directed_path']
        event=dict(event_id=eid,rule_version=cfg['version'],start_utc=times[ts[0]].isoformat()+'Z',end_utc=times[ts[-1]].isoformat()+'Z',sampled_span_hours=span,time_count=len(ts),node_count=len(ns),
            max_path_nodes=max(n['path_length'] for n in ns),association='associated' if associated else ('unknown' if any(not n['track_known'] for n in ns) else 'insufficient_evidence'),
            split_nodes=sum(n['outdegree']>1 for n in ns),merge_nodes=sum(n['indegree']>1 for n in ns),
            left_time_censored=ts[0]==0,right_time_censored=ts[-1]==len(times)-1,spatial_boundary_touched=any(n['spatial_boundary_touched'] for n in ns),invalid_boundary_touched=any(n['invalid_boundary_touched'] for n in ns),
            union_area_km2=float(area[np.unique(np.concatenate([n['cells'] for n in ns]))].sum()),climatological_percentile=None,operational_risk=None,
            source_status=cfg['source_status'],start_beijing=(times[ts[0]]+pd.Timedelta(hours=8)).isoformat()+'+08:00',end_beijing=(times[ts[-1]]+pd.Timedelta(hours=8)).isoformat()+'+08:00')
        for key in ['wind','wave']:
            peak=max(ns,key=lambda n:(n[key+'_peak'],-n['t']))
            for suffix in ['peak','peak_lat','peak_lon']:event[key+'_'+suffix]=peak[key+'_'+suffix]
            event[key+'_peak_time_utc']=peak['time_utc']
        for t in ts:
            ix=np.where(eventmask[t].ravel()==number)[0]
            series.append(dict(event_id=eid,time_utc=times[t].isoformat()+'Z',area_km2=float(area[ix].sum()),wind_peak=float(U[t].ravel()[ix].max()),wave_peak=float(H[t].ravel()[ix].max())))
        event['maximum_instant_area_km2']=max(s['area_km2'] for s in series if s['event_id']==eid)
        event.update(context, event_type='regional_compound_family', storm_id=cfg['storm_id'],
                     threshold_reference='../thresholds.json',
                     association_scope='at least one qualifying consecutive node path, not the whole family')
        events.append(event)
    review_queue = build_review_queue(edges, nodes)
    # 固定表头：即使没有对象/事件或疑难连接，也能被C和D直接读取。
    node_columns='node_id t time_utc cell_count area_km2 latitude longitude lat_min lat_max lon_min lon_max spatial_boundary_touched invalid_boundary_touched track_known area_fraction_within_radius associated_node minimum_center_distance_km centroid_center_distance_km wind_peak wind_peak_lat wind_peak_lon wave_peak wave_peak_lat wave_peak_lon path_length associated_path_length indegree outdegree event_id'.split()
    tables = [
        ('nodes.csv', [{k:v for k,v in n.items() if k!='cells'} for n in nodes], node_columns),
        ('edges.csv', edges, ['source','target','method','overlap_fraction','centroid_distance_km','nearest_cell_distance_km','area_ratio']),
        ('review_queue.csv', review_queue,
         ['review_id','source','target','source_time_utc','target_time_utc','event_id','review_reasons','method',
          'overlap_fraction','centroid_distance_km','nearest_cell_distance_km','area_ratio',
          'source_indegree','source_outdegree','target_indegree','target_outdegree',
          'review_status','reviewer','review_decision','review_note']),
        ('event_timeseries.csv', series, ['event_id','time_utc','area_km2','wind_peak','wave_peak'])]
    for name, rows, columns in tables:
        frame = pd.DataFrame(rows, columns=columns)
        for key, value in context.items(): frame[key] = value
        frame.to_csv(folder/name,index=False,encoding='utf-8-sig')
    (folder/'events.json').write_text(json.dumps(events,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    (folder/'rules.json').write_text(json.dumps(dict(cfg, _run=context),ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    from .event_geojson import write_objects
    feature_count = write_objects(folder/'objects.geojson',nodes,labels,ds,context)
    output=xr.Dataset({'component_id':(ds.u10_speed.dims,labels),'event_number':(ds.u10_speed.dims,eventmask),'joint_valid':ds.joint_valid},coords={k:ds.coords[k] for k in ds.u10_speed.dims})
    output.attrs.update(rule_version=cfg['version'],event_number_mapping=json.dumps({i+1:e['event_id'] for i,e in enumerate(events)}),zero_label='no retained component/event; consult joint_valid for missing data')
    output.attrs.update({k:int(v) if isinstance(v,bool) else v for k,v in context.items()})
    with (folder/'event_masks.nc').open('w+b') as f:output.to_netcdf(f,engine='h5netcdf')
    # 输出独立回读核查：所有标签满足阈值，区域为单一四邻域，面积和峰值从掩膜重算。
    with (folder/'event_masks.nc').open('rb') as f,xr.open_dataset(f,engine='h5netcdf') as opened:re=opened.load()
    assert np.all(core[re.event_number.values>0])
    for edge in edges:
        a,b=nodes[edge['source']-1],nodes[edge['target']-1]
        assert b['t']-a['t']==1
        ma=re.component_id.values[a['t']].ravel()==a['node_id']
        mb=re.component_id.values[b['t']].ravel()==b['node_id']
        ov=area[ma&mb].sum()/min(area[ma].sum(),area[mb].sum())
        np.testing.assert_allclose(ov,edge['overlap_fraction'])
        if edge['method']=='overlap':
            assert ov>=cfg['tracking']['minimum_overlap'] and edge['centroid_distance_km']<=cfg['tracking']['maximum_centroid_distance_km_when_overlapping']
    for n in nodes:
        mask=re.component_id.values[n['t']]==n['node_id'];assert len(components(mask))==1 and mask.sum()>=cfg['minimum_component_cells']
    for i,e in enumerate(events,1):
        mask=re.event_number.values==i; tt=np.where(mask.any((1,2)))[0]
        assert (tt[-1]-tt[0])*3==e['sampled_span_hours']
        np.testing.assert_allclose(U[mask].max(),e['wind_peak']);np.testing.assert_allclose(H[mask].max(),e['wave_peak'])
        np.testing.assert_allclose((mask.reshape(len(times),-1)*area).sum(1).max(),e['maximum_instant_area_km2'])
        np.testing.assert_allclose(area[mask.any(0).ravel()].sum(),e['union_area_km2'])
    summary=dict(event_count=len(events),nodes=len(nodes),edges=len(edges),fallback_edges=sum(e['method']=='fallback' for e in edges),
                 review_items=len(review_queue), review_fallback_edges=sum('fallback_connection' in r['review_reasons'] for r in review_queue),
                 review_split_edges=sum('split_branch' in r['review_reasons'] for r in review_queue),
                 review_merge_edges=sum('merge_branch' in r['review_reasons'] for r in review_queue),
                 rejected_small_components=rejected,discarded_short_families=len(groups)-len(events),checks='passed')
    summary.update(context, geojson_features=feature_count, geojson_grid_roundtrip='passed')
    (folder/'validation.json').write_text(json.dumps(summary,indent=2),encoding='utf-8')
    return events,summary,eventmask

def self_checks():
    # 有意义的边界算例：对角不能相连；缺测隔离；位移回退与远距离拒绝。
    assert len(components(np.eye(3,dtype=bool)))==3
    assert len(components(np.array([[1,0,1],[1,0,1]],bool)))==2
    cfg=json.loads((ROOT/'config/event_rules_v0.1.json').read_text())['tracking']
    def node(c,x):return dict(cells=np.array(c),area_km2=float(len(c)),latitude=0.,longitude=x)
    a=node([0],0);b=node([1],.5);c=node([2],5)
    assert link(a,b,np.ones(3),np.zeros(3),np.array([0,.5,5]),cfg)[0]=='fallback'
    assert link(a,c,np.ones(3),np.zeros(3),np.array([0,.5,5]),cfg)[0] is None

def main():
    # 旧文件名仍可执行，但统一进入版本化流程，避免生成混合结果。
    from .run_member_b import cli
    cli()

if __name__=='__main__':main()
