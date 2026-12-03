"""演示区球面面积暴露：已知超限、规则可判定和气象完整性分别保存。"""
import numpy as np
from shapely.geometry import Point, box, shape, mapping

from .forecast_adapter import require
from .forecast_events import cell_areas
from .point_activity import judge, timestamp, utc

VERSION='area-activity-1.0.0'


def representative_grid(ds,target):
    for axis in ('latitude','longitude'):
        values=ds[axis].values
        require(len(values)>=2 and np.allclose(np.abs(np.diff(values)),.5,rtol=0,atol=1e-10),'区域计算仅支持规则0.5度网格')
        require(np.all(np.diff(values)>0) or np.all(np.diff(values)<0),'网格坐标必须单调且不重复')
    geom=shape(target['geometry'])
    require(geom.geom_type in ('Polygon','MultiPolygon') and geom.is_valid and not geom.is_empty,'作业区多边形非法')
    area,lat,lon=cell_areas(ds)
    cells=[]
    for y,x in np.ndindex(area.shape):
        if geom.covers(Point(float(lon[y,x]),float(lat[y,x]))):
            cells.append({'latitude_index':y,'longitude_index':x,'latitude':float(lat[y,x]),'longitude':float(lon[y,x]),
                          'area_km2':float(area[y,x]),'geometry':mapping(box(lon[y,x]-.25,lat[y,x]-.25,lon[y,x]+.25,lat[y,x]+.25))})
    grid=box(float(ds.longitude.min())-.25,float(ds.latitude.min())-.25,float(ds.longitude.max())+.25,float(ds.latitude.max())+.25)
    status='fully_within_grid' if grid.covers(geom) else 'partly_or_fully_outside_grid'
    if not cells:status='no_representative_cells'
    return {'status':status,'cell_count':len(cells),'represented_area_km2':sum(c['area_km2'] for c in cells),
            'area_definition':'sum of full spherical representative cell areas; not polygon planar area','cells':cells}


def regional_state(represented,decidable,triggered,policy,geometry_status='fully_within_grid'):
    require(0<=policy['minimum_rule_decidable_coverage']<=1 and 0<policy['minimum_triggered_fraction_of_represented_area']<=1,'区域比例门槛非法')
    require(0<=triggered<=decidable+1e-8 and decidable<=represented+1e-8,'面积不守恒')
    if represented<=0:return {'state':'insufficient_information','reason':'no_representative_cells','coverage_fraction':None,'exceedance_fraction':None,'triggered_fraction_bounds':[None,None]}
    coverage=decidable/represented
    lower=triggered/represented;upper=min(1.,(triggered+max(0.,represented-decidable))/represented)
    threshold=policy['minimum_triggered_fraction_of_represented_area']
    if geometry_status!='fully_within_grid':state,reason='insufficient_information','target_not_fully_within_grid'
    elif coverage+1e-12<policy['minimum_rule_decidable_coverage']:state,reason='insufficient_information','insufficient_rule_decidable_coverage'
    elif lower+1e-12>=threshold:state,reason='triggered','known_triggered_area_reaches_threshold'
    elif upper<threshold-1e-12:state,reason='not_triggered','even_all_unknown_triggered_below_threshold'
    else:state,reason='insufficient_information','unknown_area_can_change_regional_decision'
    return {'state':state,'reason':reason,'coverage_fraction':coverage,'exceedance_fraction':triggered/decidable if decidable else None,
            'triggered_fraction_bounds':[lower,upper]}


def sample_area(ds,target,cell_rule,policy):
    grid=representative_grid(ds,target);rows=[];details=[]
    for t,value in enumerate(ds.valid_time.values):
        total=grid['represented_area_km2'];decidable=triggered=joint=wind=wave=0.;variables=set();indices=[]
        for c in grid['cells']:
            y,x=c['latitude_index'],c['longitude_index'];a=c['area_km2']
            result=judge(ds.u10_speed.values[t,y,x],ds.hs.values[t,y,x],ds.wind_valid.values[t,y,x]==1,ds.wave_valid.values[t,y,x]==1,cell_rule)
            effective=timestamp(cell_rule['effective_period']['start_utc'])<=timestamp(value)<=timestamp(cell_rule['effective_period']['end_utc'])
            if not effective:
                result.update(state='insufficient_information',triggered_variables=[]);result['data_coverage']['rule_decidable']=False
            coverage=result['data_coverage']
            wind+=a*coverage['wind_valid'];wave+=a*coverage['wave_valid'];joint+=a*coverage['joint_valid']
            decidable+=a*coverage['rule_decidable'];triggered+=a*(result['state']=='triggered');variables.update(result['triggered_variables'])
            details.append({'cycle_id':ds.attrs['cycle_id'],'valid_time_utc':utc(value),'grid_indices':[t,y,x],
                            'latitude':c['latitude'],'longitude':c['longitude'],'area_km2':a,**result,
                            'climate_analysis_available':bool(ds.analysis_valid.values[t,y,x]) if 'analysis_valid' in ds else None,
                            'event_number':int(ds.event_number.values[t,y,x]) if 'event_number' in ds else None})
            indices.append(len(details)-1)
        state=regional_state(total,decidable,triggered,policy,grid['status'])
        rows.append({'cycle_id':ds.attrs['cycle_id'],'valid_time_utc':utc(value),'lead_hours':float((value-ds.init_time.values)/np.timedelta64(1,'h')),
                     'represented_area_km2':total,'joint_valid_area_km2':joint,'wind_valid_area_km2':wind,'wave_valid_area_km2':wave,
                     'rule_decidable_area_km2':decidable,'triggered_area_km2':triggered,'unknown_area_km2':max(0.,total-decidable),
                     'known_not_triggered_area_km2':max(0.,decidable-triggered),**state,
                     'joint_valid_fraction':joint/total if total else None,
                     'triggered_variables':sorted(variables) if state['state']=='triggered' else [],'known_cell_triggered_variables':sorted(variables),
                     'geometry_status':grid['status'],'cell_result_indices':indices})
    return rows,details,grid
