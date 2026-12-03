const fs=require("fs"),vm=require("vm"),assert=require("assert"),{EventEmitter}=require("events");
const {gzipSync}=require("zlib");
const P=require("../assets/map/vis_protocol.js");
const T=require("../assets/map/frame_transition.js");
const GlobeRotation=require("../assets/map/globe_rotation.js");
// No snapshot is shown before the first complete render, after a failed copy, or after disposal.
{
 const canvas={width:0,height:0};
 let fail=false,copied=0;
 const cover={style:{},setAttribute(){},remove(){this.removed=true;},getContext(){return {drawImage(){if(fail)throw Error('lost context');copied++;}};}};
 const snapshot=new T.FrameTransition(canvas,{appendChild(){}},{createElement(){return cover;}});
 snapshot.hold();assert.equal(cover.style.display,'none');
 snapshot.remember();assert.equal(copied,0);
 canvas.width=800;canvas.height=600;snapshot.remember();snapshot.hold();
 assert.equal(cover.style.display,'');assert.equal(cover.width,800);assert.equal(cover.height,600);
 snapshot.release();canvas.width=1200;canvas.height=700;snapshot.remember();
 assert.equal(cover.width,1200);assert.equal(cover.height,700,'resized render must use the new framebuffer dimensions');
 fail=true;snapshot.remember();snapshot.hold();assert.equal(cover.style.display,'none');
 snapshot.dispose();assert(cover.removed);assert.equal(cover.width,0);
}
const palette=require("../assets/map/vis_style.json");
const gradientPaint=field=>['interpolate',['linear'],['get','value'],...palette[field].stops.flat()];
const context={session_id:"s",dataset_version:"v",manifest_sha256:"h",case_id:"c",cycle_id:null,frame_index:0,valid_time:"t0"};
const grid={latitude:[34,33.5],longitude:[125,125.5],bounds:[124.75,33.25,125.75,34.25]};
const p=new P.Controller();p.commit(context);
const a=p.request(125.2,33.7,grid),b=p.request(125.4,33.6,grid);
assert(!p.accept(a));assert(p.accept(b));assert.equal(b.grid_latitude_index,1);assert.equal(b.grid_longitude_index,1);
assert.equal(p.request(0,0,grid).grid_latitude_index,null);
p.commit({...context,frame_index:1});assert(!p.accept(b));p.dispose();assert.equal(p.request(125,34,grid),null);
const reload=new P.Controller();reload.commit({...context,request_sequence:10});assert(reload.request(125,34,grid).request_id==="s:11");
const elements={};const el=id=>elements[id]||(elements[id]={style:{},dataset:{},textContent:"",value:"65",checked:true,parentElement:{style:{}},classList:{add(){}},replaceChildren(){},append(){},appendChild(child){this.lastChild=child;},setAttribute(k,v){this[k]=v;},addEventListener(){},clientWidth:1000});
el("show-land-wind").checked=false;
const checks=["field","event-fill,event-halo,event-line,event-hover-halo,event-hover-line,centers,comparison-old-halo,comparison-old","track-halo,track-line,track-nodes,track-interpolated,current","peaks"].map(v=>Object.assign(el(v),{dataset:{layers:v}}));
let constructions=0,removals=0,disconnects=0,updates=0;
class Map extends EventEmitter{
constructor(options){super();constructions++;this.sources={};this.layers={satellite:{}};this.view={center:[125,27],zoom:4,bearing:0};this.canvas={style:{},width:1000,height:746,frame:'t0'};this.options=options;this.loading=new Set();}
addSource(id,opts){this.sources[id]={...opts,setData(data){this.data=data;updates++;}};}
getSource(id){return this.sources[id];}isSourceLoaded(id){return Boolean(this.sources[id])&&!this.loading.has(id);}addLayer(obj){this.layers[obj.id]=obj;}getLayer(id){return this.layers[id];}
getContainer(){return el("map");}getCanvas(){return this.canvas;}getCanvasContainer(){return el('canvas-container');}getCenter(){return{toArray:()=>this.view.center};}getZoom(){return this.view.zoom;}getBearing(){return this.view.bearing;}
getLayoutProperty(id,name){return this.layers[id]?.layout?.[name];}getPaintProperty(id,name){return this.layers[id]?.paint?.[name];}
setLayoutProperty(id,k,v){this.layers[id][k]=v;}setPaintProperty(id,k,v){this.layers[id].paint[k]=v;}addControl(){}addImage(){}setFilter(){}resize(){}triggerRepaint(){}fitBounds(){this.fitted=true;}
setProjection(){}flyTo(){}jumpTo(pose){Object.assign(this.view,pose);}project(coords){return {x:coords.lng,y:coords.lat};}queryRenderedFeatures(){return [];}remove(){removals++;this.removeAllListeners();}
}
class Marker{setLngLat(){return this;}addTo(){return this;}}
class Popup{setLngLat(){return this;}setDOMContent(){return this;}addTo(){return this;}remove(){}}
let scheduled=null;
const messages=[];
const events={},parent={postMessage(message){if(message.type==="streamlit:setComponentValue")messages.push(message.value);}};
const sandbox={console,URL,Blob,Response,DecompressionStream,atob,clearTimeout(){scheduled=null;},setTimeout(fn){scheduled=fn;return 1;},performance,Path2D:class{},VisProtocol:P,VisFrameTransition:T,maplibregl:{Map,Marker,Popup,NavigationControl:class{},ScaleControl:class{}},
GlobeRotation:{create:(map,options)=>GlobeRotation.create(map,{...options,requestFrame:()=>1,cancelFrame(){}})},
ResizeObserver:class{observe(){}disconnect(){disconnects++;}},sessionStorage:{getItem(){return null;},setItem(){}},
document:{getElementById:el,querySelector(selector){return selector.includes('event-fill')?checks[1]:checks[2];},querySelectorAll(){return checks;},createElement:id=>id==="canvas"?{style:{},setAttribute(){},remove(){this.removed=true;},getContext(){return {stroke(){},getImageData(){return {};},drawImage:canvas=>{el('canvas-container').lastChild.frame=canvas.frame;}};}}:el(id),createTextNode:x=>x,addEventListener(n,cb){events["doc:"+n]=cb;}},
window:{parent,location:{href:"http://127.0.0.1/assets/map/index.html"},addEventListener(n,cb){assert(!events[n],"duplicate global listener "+n);events[n]=cb;}}};
vm.createContext(sandbox);
new vm.Script(fs.readFileSync("assets/map/wind_land_mask.js","utf8")).runInContext(sandbox);
const html=fs.readFileSync("assets/map/index.html","utf8");const script=html.slice(html.lastIndexOf("<script>")+8,html.lastIndexOf("</script>"));new vm.Script(script).runInContext(sandbox);
const empty={type:"FeatureCollection",features:[]};
function payload(index=0){return {case:"c",case_label:"c",event:"e",time:"t"+index,field:"风速",unit:"m/s",zmax:30,palette,bounds:grid.bounds,
...Object.fromEntries(["cells","footprint","study","track","current","peaks","centers","targets"].map(k=>[k,empty])),
wind_vectors:{...empty,features:[{geometry:{type:"Point",coordinates:[125,27]},properties:{speed:index+1}}]},
interaction:{...context,frame_index:index,valid_time:"t"+index},grid,payload_identity:"frame"+index};}
function render(d){return events.message({source:parent,data:{type:"streamlit:render",args:{payload:d}}});}
render(payload());const map=vm.runInContext("activeMap",sandbox);map.emit("load");map.emit('render');
map.view={center:[126,28],zoom:6,bearing:45};const camera=JSON.stringify(map.view);
const cover=el('canvas-container').lastChild;
assert.equal(cover.frame,'t0','the complete first render must be cached');
map.loading.add('cells');
render(payload(1));render(payload(2));
assert.notEqual(map.canvas.style.visibility,'hidden','loading must never hide the WebGL canvas');
assert.equal(cover.style.display,'','the previous complete frame must cover loading sources');
assert.equal(el('map').dataset.frameState,'loading');
assert.equal(el('map').dataset.frameIndex,'0','time must keep describing the visible complete frame');
map.canvas.frame='partial-t2';map.emit('render');
assert.equal(cover.frame,'t0','a partial render must not overwrite the saved complete frame');
assert.equal(el('map').dataset.validTime,'t0');
map.loading.clear();map.emit('idle');
assert.equal(el('map').dataset.validTime,'t0','source readiness must wait for an actual rendered frame');
map.canvas.frame='t2';map.emit("render");
assert.equal(cover.style.display,'none');assert.equal(cover.frame,'t2');
assert.equal(el('map').dataset.frameState,'ready');
assert.equal(constructions,1);assert.equal(removals,0);assert.equal(JSON.stringify(map.view),camera);
assert.equal(el("map").dataset.validTime,"t2");assert(updates>=20);assert.equal(map.getSource("wind_vectors").data.features[0].properties.speed,3);
assert.equal(map.layers["wind-arrows"].layout["icon-rotation-alignment"],"map");
assert.deepEqual(map.layers.field.paint["fill-color"],gradientPaint("风速"));
assert.equal(el("legend-title").textContent,"风速 · m/s");
el("opacity").value="40";el("opacity").oninput();const variable=payload(2);variable.field="有效波高";variable.payload_identity="frame2hs";render(variable);map.emit("render");
assert.equal(el("opacity").value,"40");assert.equal(constructions,1);
assert.deepEqual(map.layers.field.paint["fill-color"],gradientPaint("有效波高"));
assert.equal(el("legend-title").textContent,"有效波高 Hs · m");
assert.deepEqual(vm.runInContext("fieldPaint({stops:[[0,'#171717'],[15,'#ffffff']]})",sandbox),
 ['interpolate',['linear'],['get','value'],0,'#171717',15,'#ffffff']);
assert.notDeepEqual(map.layers["comparison-old"].paint["line-dasharray"],map.layers["cumulative-line"].paint["line-dasharray"]);
map.emit("error",{sourceId:"satellite",error:new Error("network unavailable")});assert.equal(map.layers.satellite.visibility,"none");
assert(map.getSource("world-land"));assert.equal(map.getSource("land-detail").type,"vector");
assert.equal(map.layers["event-fill"].paint["fill-opacity"],0);
const legacy=payload(3);delete legacy.payload_identity;delete legacy.interaction;render(legacy);map.emit('render');const count=updates;const another={...legacy,time:'t4'};render(another);map.emit('render');assert(updates>count,'legacy time must update without payload_identity');
const rows=[[1,2,3,4],[2,3,4,5],[3,4,5,6]];
const replay={...payload(),subtitle:"t0 · 历史资料",replay:{times:["t0","t1","t2"],wind:rows,wave:rows,analysis:rows,
 to:rows,from:rows,objects:{},tracks:{},wind_peak:[4,5,6],wave_peak:[4,5,6]}};
render(replay);map.emit("render");
el("replay-speed").value="2";
el("replay-play").onclick();
scheduled();map.emit("render");
assert.equal(el("map").dataset.frameIndex,"1");
assert.equal(messages.length,0,"automatic frames must remain in the browser");
scheduled(); // Frame 2 has started loading but has not committed.
el("replay-play").onclick();
map.emit("render");
assert.equal(el("map").dataset.frameIndex,"1","pause must restore the last complete frame");
assert.equal(messages.at(-1).frame_index,1);
assert.equal(scheduled,null);
el("replay-next").onclick();map.emit("render");
assert.equal(el("map").dataset.frameIndex,"2");
assert.equal(el("replay-cursor").x1,400);
// The v2 selection owns playback positions; an empty map must suppress legacy fixes.
const assocPoint={type:'Feature',geometry:{type:'Point',coordinates:[126,26]},properties:{label:'v2',point_status:'interpolated'}};
render({...replay,payload_identity:'association-v2',association_tracks_by_time:{t1:[assocPoint]},show_track_layer:true});map.emit('render');
el('replay-next').onclick();map.emit('render');
assert.equal(map.getSource('current').data.features[0].properties.label,'v2');
render({...replay,payload_identity:'association-empty',association_tracks_by_time:{},replay:{...replay.replay,tracks:{t1:[assocPoint]}}});map.emit('render');
el('replay-next').onclick();map.emit('render');
assert.equal(map.getSource('current').data.features.length,0,'missing v2 position must not use legacy track');
render({...replay,payload_identity:'click-while-loading'});map.emit('render');
el('replay-play').onclick();scheduled();map.emit('render');
scheduled(); // The canvas is loading t2 while t1 is still the committed time.
map.emit('click',{lngLat:{lng:125.4,lat:33.6}});
const pendingClick=messages.at(-1);
assert.equal(pendingClick.action,'select_point');
assert.equal(pendingClick.valid_time,'t1');
assert.equal(pendingClick.grid_longitude_index,1);
map.emit('render');
assert.equal(el('map').dataset.frameIndex,'1');
assert.equal(el('replay-play').textContent,'播放');
el('replay-next').onclick();map.emit('render');
assert.equal(el('map').dataset.frameIndex,'1','the click must be acknowledged before advancing');
render({...replay,...payload(1),interaction:{...pendingClick,request_sequence:99},selection_response:{...pendingClick,status:'out_of_domain'}});
map.emit('render');
assert.match(el('status').textContent,/超出资料覆盖范围/);
async function checkCompressedReplay(){
 const wire=gzipSync(JSON.stringify(replay.replay)).toString('base64');
 const stale=render({...replay,replay:wire});
 const current=render({...replay,...payload(1),replay:wire});
 await Promise.all([stale,current]);
 map.emit("render");
 assert.equal(el("map").dataset.frameIndex,"1","decoding must commit only the newest queued render");
 assert.equal(el("replay-cursor").x1,200);
 events.pagehide();
 assert.equal(removals,1);
 assert.equal(disconnects,1);
 assert(cover.removed);assert.equal(cover.width,0);
 console.log(JSON.stringify({status:"passed",single_map_instance:constructions,removed_on_dispose:removals,resize_disconnects:disconnects,source_updates:updates,checks:["latest_request","frame_version_lock","domain_no_snap","sequence_after_reload","single_map","camera_preserved","no_hidden_canvas","complete_frame_retained_during_load","partial_frame_never_cached","render_before_time_commit","latest_frame_commit","click_uses_committed_frame","compressed_replay_race","association_same_frame_no_legacy_fallback","variable_and_opacity","offline_fallback","unload_cleanup"]}));
}
checkCompressedReplay().catch(error=>{console.error(error);process.exitCode=1;});
