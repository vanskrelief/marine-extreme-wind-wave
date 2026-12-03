// Exercise the actual event-locate handler with frames that contain gaps.
const assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm');
const html=fs.readFileSync('assets/map/index.html','utf8');
const start=html.indexOf('function locateEvent(){');
const end=html.indexOf('const stateLabels=',start);
assert(start>=0&&end>start,'the map event navigation handler must be available');
const shape=index=>({type:'Feature',properties:{event_id:'selected',index},geometry:{type:'Polygon',coordinates:[[[index,0],[index+1,0],[index+1,1],[index,0]]]}});
const first=shape(1),peak=shape(3);
const bundle={times:['t0','t1','t2','t3','t4'],objects:{t1:[first],t3:[peak]},
 process:{event:{wave_peak:{occurrences:[{frame_index:2},{frame_index:3}]},wind_peak:{occurrences:[{frame_index:1}]}}}};
const calls=[];
const sandbox={committed:{event:'selected',time:'t0',footprint:{features:[]},replay:bundle},
 toolbarBusy:false,pendingPointTiming:null,d:{},
 pendingFrame:null,pause(){calls.push(['pause']);sandbox.pendingFrame=null;},replayReady(){return true;},
 seek(index,report){calls.push(['seek',index,report]);},
 eventBounds(features){return features;},fit(bounds){calls.push(['fit',bounds]);}};
vm.createContext(sandbox);vm.runInContext(html.slice(start,end),sandbox);
sandbox.locateEvent();
assert.equal(calls.find(row=>row[0]==='seek')[1],3,'a gap/stale peak must not be used as the event frame');
assert.strictEqual(calls.at(-1)[1][0],peak,'fit the actual outline of the frame being opened');
calls.length=0;sandbox.committed={...sandbox.committed,time:'t1',footprint:{features:[first]}};
sandbox.pendingFrame='t2'; // A playback frame is loading while t1 is still visible.
sandbox.locateEvent();
assert.equal(calls[0][0],'pause','locating must restore the last complete frame before fitting it');
assert.equal(sandbox.pendingFrame,null,'an in-flight playback frame must not replace the located frame');
assert(!calls.some(row=>row[0]==='seek'),'locating a current event must retain its time');
assert.strictEqual(calls.at(-1)[1][0],first);
calls.length=0;sandbox.committed={...sandbox.committed,time:'t0',footprint:{features:[]},replay:{...bundle,process:{event:{}}}};
sandbox.locateEvent();
assert.equal(calls.find(row=>row[0]==='seek')[1],1,'without peaks open the first frame that has an outline');
calls.length=0;sandbox.toolbarBusy=true;sandbox.locateEvent();
assert.equal(calls.length,0,'do not navigate through an in-flight dataset/event change');
calls.length=0;sandbox.toolbarBusy=false;sandbox.pendingPointTiming={};sandbox.locateEvent();
assert.equal(calls.length,0,'keep point-query and frame identity synchronized');
console.log(JSON.stringify({status:'passed',checks:['actual_peak_frame','same_time_locate','pause_inflight_locate','first_outline_fallback','request_lock']}));
