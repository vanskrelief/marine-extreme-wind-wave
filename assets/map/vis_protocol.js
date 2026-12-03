/* VIS-02: version-locked map/selection protocol; no scientific calculations. */
(function(root,factory){const api=factory();if(typeof module==="object"&&module.exports)module.exports=api;root.VisProtocol=api;})(typeof globalThis!=="undefined"?globalThis:this,function(){
const KEYS=["session_id","dataset_version","manifest_sha256","case_id","cycle_id","frame_index","valid_time"];
function same(a,b){return KEYS.every(k=>a?.[k]===b?.[k]);}
function identity(d){return JSON.stringify([d.mode||"history",d.dataset_version||d.handoff_run_id||"legacy",d.manifest_sha256||"",d.comparison_mode?[d.old_cycle_id,d.new_cycle_id]:(d.context_id||d.case),d.comparison_mode?null:(d.cycle_id||null)]);}
function gridCell(lon,lat,grid){
 const centre=grid.longitude_wrap_center;
 const gridLon=Number.isFinite(centre)?((lon-centre+180)%360+360)%360-180+centre:lon;
 const inside=(grid.periodic_longitude||(gridLon>=grid.bounds[0]&&gridLon<=grid.bounds[2]))&&lat>=grid.bounds[1]&&lat<=grid.bounds[3];
 if(!inside)return null;
 const nearest=(values,value)=>values.reduce((best,v,i)=>Math.abs(v-value)<Math.abs(values[best]-value)?i:best,0);
 const cyclicDistance=v=>Math.abs(((v-gridLon+180)%360+360)%360-180);
 const y=nearest(grid.latitude,lat),x=grid.periodic_longitude?grid.longitude.reduce((best,v,i)=>cyclicDistance(v)<cyclicDistance(grid.longitude[best])?i:best,0):nearest(grid.longitude,gridLon);
 if(grid.coverage_tiles){const sy=grid.latitude[y],sx=grid.longitude[x];if(!grid.coverage_tiles.some(([n,w,s,e])=>sy<=n&&sy>=s&&sx>=w&&sx<=e))return null;}
 return {y,x};
}
class Controller{
constructor(){this.context=null;this.latest=null;this.sequence=0;this.playing=false;this.disposed=false;}
commit(context){if(this.disposed)return;const changed=this.context&&!same(this.context,context);this.sequence=Math.max(this.sequence,context.request_sequence||0);this.context={...context};if(changed){this.latest=null;this.playing=false;}}
request(lon,lat,grid){if(!this.context||this.disposed||!Number.isFinite(lon)||!Number.isFinite(lat))return null;this.playing=false;
const cell=gridCell(lon,lat,grid);
const r={...this.context,action:"select_point",request_id:this.context.session_id+":"+(++this.sequence),click_longitude:lon,click_latitude:lat,
grid_latitude_index:cell?.y??null,grid_longitude_index:cell?.x??null};
this.latest=r;return r;}
accept(response){return Boolean(!this.disposed&&this.latest&&same(response,this.context)&&same(response,this.latest)&&response.request_id===this.latest.request_id);}
dispose(){this.disposed=true;this.latest=null;this.playing=false;this.context=null;}
}
return {Controller,same,identity,gridCell,KEYS};
});
