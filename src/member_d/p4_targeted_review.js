/* P4-02 targeted reference workbench. Source evidence is read-only; no human field is prefilled. */
'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const text = (id, value) => { $(id).textContent = value == null ? '未提供' : String(value); };
  const pretty = value => typeof value === 'string' ? value : JSON.stringify(value, null, 2);
  const need = (value, message) => { if (!value) throw Error(message); };
  const fmt = (value, n = 2) => Number.isFinite(value) ? value.toFixed(n) : '未知／无效';
  const stamp = value => Date.parse(value);
  const utc = value => new Date(value).toISOString().replace('.000Z', 'Z');
  const F = {
    timing: ['起止时间', '逐时核对采样范围；仍时间截断时，只确认窗内部分。'],
    footprint: ['事件范围', '看当前时刻的实际事件描边及触边情况，不把所有超阈格点都算入此事件。'],
    typhoon_support: ['台风支持', '核对同刻覆盖比例和同一连续有向分支；空间靠近或候选名称不足以确认支持。'],
    event_type: ['事件类型', '结合同点同刻风浪/P95、空间连通及持续条件，不用异地峰值代替同步证据。']
  };
  const words = {spatial:'空间三组对照',temporal:'时间外扩',supported:'达到程序支持规则',unknown:'未知／资料不足',insufficient_evidence:'未达到支持规则',exact:'原始定位',interpolated:'有限区间内插',missing:'缺定位',spatial_boundary_touched:'触空间边界',left_time_censored:'左侧时间截断',right_time_censored:'右侧时间截断'};
  let META, D, groups, tasks, groupMap, taskMap, viewMap;
  const labels = new Map(), opinions = new Map(), datasets = new Map(), masks = new Map();
  let current = null, shown = [], timeline = [], timeIndex = 0, selectedView = null, selectedTask = null;
  let pick = null, commonBounds = null, evidenceReady = false, localKey = '';
  const fail = error => { $('fatal').hidden = false; text('fatalMessage', error.message || error); $('article').hidden = true; $('saveLabel').disabled = true; text('globalStatus','材料校验未通过，未保存任何新意见。'); };

  function decodeField(field, shape) {
    need(field && Array.isArray(field.shape) && field.shape.length === 3 && field.shape.every((x,i) => Number.isInteger(x) && x > 0 && x === shape[i]), '格点数组形状与时间/坐标不符');
    need((field.byte_order || 'little') === 'little', '不支持的数组字节顺序');
    const Type = {float32:Float32Array,float64:Float64Array,uint8:Uint8Array}[field.dtype];
    need(Type && typeof field.data_base64 === 'string', '格点数组类型或编码无效');
    const raw = atob(field.data_base64), bytes = new Uint8Array(raw.length);
    for (let i=0; i<raw.length; i++) bytes[i] = raw.charCodeAt(i);
    need(bytes.byteLength === shape.reduce((a,b)=>a*b,1)*Type.BYTES_PER_ELEMENT, '格点数组长度不符');
    const little = new Uint8Array(new Uint16Array([1]).buffer)[0] === 1;
    if (little || Type === Uint8Array) return new Type(bytes.buffer);
    const input = new DataView(bytes.buffer), output = new Type(shape.reduce((a,b)=>a*b,1));
    for (let i=0; i<output.length; i++) output[i] = Type === Float32Array ? input.getFloat32(i*4,true) : input.getFloat64(i*8,true);
    return output;
  }

  function dataset(id) {
    if (datasets.has(id)) return datasets.get(id);
    const data = D.datasets[id]; need(data, '缺少实际运行资料：'+id);
    const lat = data.latitudes, lon = data.longitudes, times = data.times_utc;
    need(Array.isArray(lat) && lat.length > 1 && lat.every(Number.isFinite) && Array.isArray(lon) && lon.length > 1 && lon.every(Number.isFinite), '网格坐标无效');
    need(new Set(lat).size === lat.length && new Set(lon).size === lon.length, '网格坐标重复');
    need(lat.slice(1).every((v,i)=>Math.abs(Math.abs(v-lat[i])-.5)<1e-9) && lon.slice(1).every((v,i)=>Math.abs(Math.abs(v-lon[i])-.5)<1e-9), '网格不是冻结的 0.5 度网格');
    need(Array.isArray(times) && times.length && times.every(t=>Number.isFinite(stamp(t))), '实际时次无效');
    const ts = times.map(stamp); need(new Set(ts).size === ts.length && ts.slice(1).every((t,i)=>t>ts[i]), '实际时次重复或未升序');
    const shape = [times.length,lat.length,lon.length], fields = {};
    for (const name of ['wind_ms','wave_m','wind_P95_ms','wave_P95_m','wind_valid','wave_valid','joint_valid']) fields[name] = decodeField(data.encoded_fields[name], shape);
    for (const name of ['wind_valid','wave_valid','joint_valid']) need(fields[name].every(x=>x===0||x===1), '有效性字段不为 0/1');
    const value = {lat,lon,times,ts,fields,T:times.length,Y:lat.length,X:lon.length,timeMap:new Map(ts.map((t,i)=>[t,i])),latMap:new Map(lat.map((t,i)=>[t,i])),lonMap:new Map(lon.map((t,i)=>[t,i]))};
    datasets.set(id,value); return value;
  }
  function maskFor(view) {
    if (masks.has(view.view_id)) return masks.get(view.view_id);
    const ds=dataset(view.dataset_id), value=decodeField(view.mask,[ds.T,ds.Y,ds.X]);
    need(value.every(x=>x===0||x===1||x===255), '事件掩膜须为 0/1/255'); masks.set(view.view_id,value); return value;
  }
  const currentTime = () => timeline[timeIndex];
  const pointIndex = (ds, point=pick) => { if (!point) return null; const y=ds.latMap.get(point.lat),x=ds.lonMap.get(point.lon); return y===undefined||x===undefined ? null : {y,x}; };
  const sample = (ds,name,ti,y,x) => ds.fields[name][(ti*ds.Y+y)*ds.X+x];
  function ratio(ds,kind,ti,y,x) {
    const [field,threshold,validity] = kind==='wind' ? ['wind_ms','wind_P95_ms','wind_valid'] : ['wave_m','wave_P95_m','wave_valid'];
    const a=sample(ds,field,ti,y,x),b=sample(ds,threshold,ti,y,x);
    return sample(ds,validity,ti,y,x)===1 && Number.isFinite(a) && Number.isFinite(b) && b>0 ? a/b : NaN;
  }
  function labelValid(row) {
    need(row && typeof row==='object', '人工意见必须是对象');
    const task=taskMap.get(row.task_id); need(task && row.task_fingerprint===task.task_fingerprint, '任务编号或新版证据指纹不匹配');
    need(row.actor_type==='human' && typeof row.reviewer==='string' && row.reviewer.trim(), '意见须由具名人工填写');
    need(typeof row.reviewed_at_utc==='string' && /(?:Z|\+00:00)$/.test(row.reviewed_at_utc) && Number.isFinite(stamp(row.reviewed_at_utc)), '核对时间必须为有效 UTC');
    need(row.reference_scope==='observed_window', '仅接受该运行观测窗口内的参考意见');
    need(['accept_observed_window','needs_revision','insufficient_data'].includes(row.decision), '总意见无效');
    need(row.field_decisions && !Array.isArray(row.field_decisions) && Object.keys(row.field_decisions).length===4 && Object.keys(row.field_decisions).every(key=>Object.hasOwn(F,key)), '意见只能包含四个明确支持的字段');
    const fields=Object.keys(F).map(key=>row.field_decisions?.[key]);
    need(fields.every(value=>['accept','needs_revision','insufficient_data'].includes(value)), '请明确填写全部四项意见');
    need(row.decision!=='accept_observed_window' || fields.every(v=>v==='accept'), '接受记录须四项均明确相符');
    need(row.decision!=='needs_revision' || fields.includes('needs_revision'), '总意见需要修改时，至少有一项需要修改');
    need(row.decision!=='insufficient_data' || fields.includes('insufficient_data'), '总意见资料不足时，至少有一项资料不足');
    need(row.decision==='accept_observed_window' || (typeof row.notes==='string' && row.notes.trim()), '需要修改或资料不足时必须说明依据');
    need(typeof row.notes==='string', '意见说明格式无效'); return row;
  }
  function opinionValid(row) {
    const group=groupMap.get(row?.group_id);
    need(group && group.connection_review_required && row.evidence_fingerprint===group.evidence_fingerprint, '连接身份意见的组或证据指纹不匹配');
    need(row.actor_type==='human' && typeof row.reviewer==='string' && row.reviewer.trim(), '连接意见须由具名人工填写');
    need(typeof row.reviewed_at_utc==='string' && /(?:Z|\+00:00)$/.test(row.reviewed_at_utc) && Number.isFinite(stamp(row.reviewed_at_utc)), '连接意见时间必须为有效 UTC');
    need(['same_process','separate_processes','uncertain'].includes(row.connection_identity), '请选择连接身份意见，证据不足可选不能确定');
    need(typeof row.notes==='string' && row.notes.trim(), '连接身份意见必须填写依据或缺少的证据'); return row;
  }
  function validateExport(value, allowEmpty=false) {
    need(value && value.schema_version==='p4-targeted-human-reference-export-v1.0' && value.workbench_run_id===META.run_id, '文件不属于本定向判读版本；旧两轮意见不能导入');
    need(Array.isArray(value.labels) && Array.isArray(value.group_opinions), '人工意见与连接意见必须为数组');
    need(allowEmpty || value.labels.length+value.group_opinions.length>0, '尚未保存本轮意见，不能导出空白记录');
    const ids=new Set(),gids=new Set();
    for (const row of value.labels) { labelValid(row); need(!ids.has(row.task_id),'文件含重复人工任务，未导入'); ids.add(row.task_id); }
    for (const row of value.group_opinions) { opinionValid(row); need(!gids.has(row.group_id),'文件含重复连接意见，未导入'); gids.add(row.group_id); }
    return value;
  }
  function makeExport(allowEmpty=false) { return validateExport({schema_version:'p4-targeted-human-reference-export-v1.0',workbench_run_id:META.run_id,labels:[...labels.values()],group_opinions:[...opinions.values()]},allowEmpty); }
  function persist() { try { localStorage.setItem(localKey, JSON.stringify({...makeExport(true),reviewer:$('reviewer').value})); } catch(error) { text('globalStatus','浏览器未能保存草稿，请及时导出：'+error.message); } }
  function restore(value) {
    validateExport(value,true); // Validate the entire incoming file before changing any state.
    for (const row of value.labels) { const old=labels.get(row.task_id); need(!old || old.reviewer===row.reviewer || JSON.stringify(old)===JSON.stringify(row),'与本地其他核对人的意见冲突，未导入'); }
    for (const row of value.group_opinions) { const old=opinions.get(row.group_id); need(!old || old.reviewer===row.reviewer || JSON.stringify(old)===JSON.stringify(row),'与本地其他核对人的连接意见冲突，未导入'); }
    for (const row of value.labels) labels.set(row.task_id,row);
    for (const row of value.group_opinions) opinions.set(row.group_id,row);
  }
  function stats() {
    $('stats').replaceChildren();
    const spatial=groups.filter(g=>g.kind==='spatial').length,temporal=groups.filter(g=>g.kind==='temporal').length;
    for (const [n,word] of [[spatial,'组空间证据'],[temporal,'组时间证据'],[labels.size+'/'+tasks.length,'条新事件已保存'],[opinions.size+'/'+groups.filter(g=>g.connection_review_required).length,'组连接意见已保存']]) {
      const span=document.createElement('span'); span.className='metric'; const b=document.createElement('b'); b.textContent=n; span.append(b,' '+word); $('stats').append(span);
    }
  }
  const groupComplete = group => group.review_task_ids.every(id=>labels.has(id)) && (!group.connection_review_required||opinions.has(group.group_id));
  function refreshGroups(keepId=current?.group_id) {
    const kind=$('kindFilter').value,q=$('search').value.toLowerCase().trim();
    shown=groups.filter(group=>(!kind||kind===group.kind)&&(!$('pendingOnly').checked||!groupComplete(group))&&(!q||JSON.stringify(group).toLowerCase().includes(q)));
    $('groupList').replaceChildren();
    for (const group of shown) { const option=document.createElement('option'); option.value=group.group_id; option.textContent=(groupComplete(group)?'✓ ':'○ ')+(words[group.kind]||group.kind)+' · '+group.title; $('groupList').append(option); }
    const next=shown.find(g=>g.group_id===keepId)||shown[0]||null; selectGroup(next); stats();
  }
  function selectedTaskForView(viewId) { return current.review_task_ids.map(id=>taskMap.get(id)).find(task=>task.view_id===viewId); }
  function selectGroup(group) {
    current=group; evidenceReady=false; $('article').hidden=!group; $('empty').hidden=!!group; $('status').textContent=''; if (!group) return;
    try {
      $('groupList').value=group.group_id; text('groupTitle',group.title); text('position',(shown.indexOf(group)+1)+' / '+shown.length);
      $('prevGroup').disabled=shown.indexOf(group)<=0; $('nextGroup').disabled=shown.indexOf(group)>=shown.length-1;
      $('groupBadges').replaceChildren();
      for (const label of [words[group.kind]||group.kind,group.case_id,group.views.filter(v=>v.is_review_target).length+' 个本轮新事件']) { const badge=document.createElement('span');badge.className='badge';badge.textContent=label;$('groupBadges').append(badge); }
      text('explanation',pretty(group.explanation||'本组程序证据仅供新窗口判读，旧意见不自动沿用。')); text('oldContext',pretty(group.old_human_context??'本项没有对应原人工意见。'));
      text('sourceInfo',pretty(group.views.map(view=>({label:view.label,source_event_id:view.source_event_id,source_run_id:view.source_run_id,manifest_ref:view.manifest_ref}))));
      $('metricsRows').replaceChildren();
      for (const view of group.views) {
        const tr=document.createElement('tr');
        for (const value of [view.label,view.source_event_id,pretty(view.metrics)]) { const td=document.createElement('td');td.textContent=value;tr.append(td); } $('metricsRows').append(tr);
      }
      const views=group.views.map(view=>({view,ds:dataset(view.dataset_id)})); for(const {view} of views) maskFor(view);
      const union=new Set(views.flatMap(row=>row.ds.ts)); timeline=[...union].sort((a,b)=>a-b); need(timeline.length,'本组无可用实际时次');
      commonBounds={minLat:Math.min(...views.flatMap(row=>row.ds.lat))-.25,maxLat:Math.max(...views.flatMap(row=>row.ds.lat))+.25,minLon:Math.min(...views.flatMap(row=>row.ds.lon))-.25,maxLon:Math.max(...views.flatMap(row=>row.ds.lon))+.25};
      selectedTask=taskMap.get(group.review_task_ids[0]); selectedView=group.views.find(v=>v.view_id===selectedTask.view_id);
      timeIndex=Math.max(0,timeline.indexOf(stamp(selectedTask.observed_window.start_utc)));
      const ds=dataset(selectedView.dataset_id),ti=ds.timeMap.get(currentTime()),mask=maskFor(selectedView),start=(ti??0)*ds.Y*ds.X;
      const index=mask.subarray(start,start+ds.Y*ds.X).findIndex(v=>v===1);
      pick=index>=0?{lat:ds.lat[Math.floor(index/ds.X)],lon:ds.lon[index%ds.X]}:{lat:ds.lat[Math.floor(ds.Y/2)],lon:ds.lon[Math.floor(ds.X/2)]};
      $('time').max=String(timeline.length-1); $('time').value=String(timeIndex);
      $('maps').replaceChildren(); $('maps').classList.toggle('one',group.views.length===1); $('maps').classList.toggle('three',group.views.length===3);
      $('criticalTimes').replaceChildren(); $('criticalTimes').hidden=!group.connection_review_required;
      if(group.connection_review_required){
        const targets=group.views.filter(view=>view.is_review_target).sort((a,b)=>stamp(a.observed_window.start_utc)-stamp(b.observed_window.start_utc));
        const description=document.createElement('span');description.textContent='程序断点前后对照（物理身份仍需另行判读）：';$('criticalTimes').append(description);
        for(const [label,time] of [['前一子组末时刻',targets[0].observed_window.end_utc],['后一子组首时刻',targets[1].observed_window.start_utc]]){
          const index=timeline.indexOf(stamp(time));need(index>=0,'断点时刻缺少实际资料');const button=document.createElement('button');button.type='button';button.textContent=label+' '+time;button.onclick=()=>{timeIndex=index;renderTime();};$('criticalTimes').append(button);
        }
      }
      $('evidenceView').replaceChildren(); $('reviewTask').replaceChildren();
      for (const view of group.views) {
        const option=document.createElement('option');option.value=view.view_id;option.textContent=view.label+' · '+view.source_event_id;$('evidenceView').append(option);
        const card=document.createElement('div');card.className='card';const title=document.createElement('div');title.className='view-title';title.textContent=view.label;
        const info=document.createElement('div');info.id='info-'+view.view_id;info.className='muted view-info';
        const canvas=document.createElement('canvas');canvas.width=700;canvas.height=540;canvas.id='map-'+view.view_id;canvas.setAttribute('aria-label',view.label+'逐时格点与事件描边');canvas.onclick=event=>mapClick(event,canvas);
        card.append(title,info,canvas);$('maps').append(card);
      }
      for (const id of group.review_task_ids) { const task=taskMap.get(id),view=group.views.find(v=>v.view_id===task.view_id),option=document.createElement('option');option.value=id;option.textContent=(labels.has(id)?'✓ ':'○ ')+view.label+' · '+task.source_event_id;$('reviewTask').append(option); }
      $('evidenceView').value=selectedView.view_id; $('reviewTask').value=selectedTask.task_id;
      $('connectionPanel').hidden=!group.connection_review_required;
      const opinion=opinions.get(group.group_id);$('connectionIdentity').value=opinion?.connection_identity||'';$('connectionNotes').value=opinion?.notes||'';text('connectionStatus',opinion?'本组连接意见已保存：'+opinion.reviewer+' · '+opinion.reviewed_at_utc:'本组连接意见尚未保存。可以明确选择证据不足。');
      evidenceReady=true;$('saveLabel').disabled=false; renderForm(); setupCandidates(); renderTime();
    } catch(error) { evidenceReady=false;$('saveLabel').disabled=true;text('status','本组证据无法显示：'+error.message+'。未保存任何意见。');text('globalStatus','请保留错误信息，材料完整显示前不要签署本组意见。'); }
  }
  function renderForm() {
    const row=labels.get(selectedTask.task_id),window=selectedTask.observed_window;
    text('taskScope','本次填写：'+selectedTask.source_event_id+'；观测窗口 '+window.start_utc+' → '+window.end_utc+'。'+((selectedTask.boundary_flags||[]).length?'限制：'+selectedTask.boundary_flags.map(v=>words[v]||v).join('、')+'。':'原运行未标出空间或时间触边，仍不等于独立观测真值。'));
    for(const key of Object.keys(F)) $('f-'+key).value=row?.field_decisions?.[key]||'';
    $('decision').value=row?.decision||'';$('notes').value=row?.notes||'';text('saved',row?'已保存：'+row.reviewer+' · '+row.reviewed_at_utc:'此新事件尚未保存人工意见，原窗口意见不会自动沿用。');
  }
  function geometry(canvas) { const l=62,r=18,t=24,b=52;return {...commonBounds,l,r,t,b,w:canvas.width-l-r,h:canvas.height-t-b}; }
  function project(g,lat,lon) { return [g.l+(lon-g.minLon)/(g.maxLon-g.minLon)*g.w,g.t+(g.maxLat-lat)/(g.maxLat-g.minLat)*g.h]; }
  function axes(canvas,g) {
    const c=canvas.getContext('2d');c.strokeStyle='#657c87';c.lineWidth=1;c.strokeRect(g.l,g.t,g.w,g.h);c.fillStyle='#405c68';c.font='18px system-ui';c.textAlign='center';
    for(let i=0;i<=4;i++){const x=g.l+g.w*i/4;c.fillText((g.minLon+(g.maxLon-g.minLon)*i/4).toFixed(1)+'°E',x,g.t+g.h+29);}
    c.textAlign='right';for(let i=0;i<=4;i++){const y=g.t+g.h*i/4;c.fillText((g.maxLat-(g.maxLat-g.minLat)*i/4).toFixed(1)+'°N',g.l-7,y+6);}
  }
  const ratioColor = value => !Number.isFinite(value)?'#c8d0d6':value<.8?'#d8eaf7':value<1?'#8dc2d8':value<1.2?'#f2d078':'#dd865f';
  function drawMap(view) {
    const canvas=$('map-'+view.view_id),c=canvas.getContext('2d'),g=geometry(canvas),ds=dataset(view.dataset_id),ti=ds.timeMap.get(currentTime()),type=$('mapField').value,mask=maskFor(view);
    c.clearRect(0,0,canvas.width,canvas.height);c.fillStyle='#c8d0d6';c.fillRect(g.l,g.t,g.w,g.h);
    let count=0,known=0,unknown=0;
    const cellW=.5/(g.maxLon-g.minLon)*g.w,cellH=.5/(g.maxLat-g.minLat)*g.h;
    if(ti!==undefined){
      for(let y=0;y<ds.Y;y++)for(let x=0;x<ds.X;x++){
        const wr=ratio(ds,'wind',ti,y,x),hr=ratio(ds,'wave',ti,y,x),joint=sample(ds,'joint_valid',ti,y,x)===1&&Number.isFinite(wr)&&Number.isFinite(hr);
        c.fillStyle=type==='wind'?ratioColor(wr):type==='wave'?ratioColor(hr):!joint?'#c8d0d6':wr>=1&&hr>=1?'#388fa7':'#ffffff';
        const [px,py]=project(g,ds.lat[y],ds.lon[x]);c.fillRect(px-cellW/2,py-cellH/2,cellW+.6,cellH+.6);
        const mv=mask[(ti*ds.Y+y)*ds.X+x];if(mv===255)unknown++;else known++;if(mv===1)count++;
      }
      const dy=ds.lat[1]>ds.lat[0]?-cellH:cellH,dx=ds.lon[1]>ds.lon[0]?cellW:-cellW;
      const getMask=(y,x)=>y<0||x<0||y>=ds.Y||x>=ds.X?0:mask[(ti*ds.Y+y)*ds.X+x];
      c.strokeStyle='#c35a20';c.lineWidth=2.4;
      for(let y=0;y<ds.Y;y++)for(let x=0;x<ds.X;x++)if(getMask(y,x)===1){
        const [px,py]=project(g,ds.lat[y],ds.lon[x]);
        for(const [ny,nx,a,b] of [[y-1,x,[-cellW/2,-dy/2],[cellW/2,-dy/2]],[y+1,x,[-cellW/2,dy/2],[cellW/2,dy/2]],[y,x-1,[-dx/2,-cellH/2],[-dx/2,cellH/2]],[y,x+1,[dx/2,-cellH/2],[dx/2,cellH/2]]]) if(getMask(ny,nx)!==1){c.beginPath();c.moveTo(px+a[0],py+a[1]);c.lineTo(px+b[0],py+b[1]);c.stroke();}
      }
    }
    if(pick){const [px,py]=project(g,pick.lat,pick.lon);c.strokeStyle='#a62b69';c.lineWidth=2.5;c.beginPath();c.moveTo(px-9,py);c.lineTo(px+9,py);c.moveTo(px,py-9);c.lineTo(px,py+9);c.stroke();}
    axes(canvas,g);
    text('info-'+view.view_id,view.source_event_id+'；'+(ti===undefined?'此运行无该 UTC 时次，不使用其它时次代替。':known?'所选事件 '+count+' 格；无效/未知标签 '+unknown+' 格。':'此时事件标签未知，不作 0 格处理。')+(pointIndex(ds)?'':' 当前选点在此运行域外。'));
  }
  function mapClick(event,canvas) {
    if(!evidenceReady)return;const rect=canvas.getBoundingClientRect(),px=(event.clientX-rect.left)*canvas.width/rect.width,py=(event.clientY-rect.top)*canvas.height/rect.height,g=geometry(canvas);
    if(px<g.l||px>g.l+g.w||py<g.t||py>g.t+g.h)return;
    const lon=g.minLon+(px-g.l)/g.w*(g.maxLon-g.minLon),lat=g.maxLat-(py-g.t)/g.h*(g.maxLat-g.minLat);
    pick={lat:Math.round(lat*2)/2,lon:Math.round(lon*2)/2};renderTime();
  }
  function renderTime() {
    if(!evidenceReady)return;$('time').value=String(timeIndex);text('timeLabel',utc(currentTime())+' · '+(timeIndex+1)+' / '+timeline.length);$('timePrev').disabled=timeIndex<=0;$('timeNext').disabled=timeIndex>=timeline.length-1;
    for(const view of current.views)drawMap(view);renderPoint();renderTrack();
  }
  function renderPoint() {
    const ds=dataset(selectedView.dataset_id),pos=pointIndex(ds),ti=ds.timeMap.get(currentTime());
    let description='查看对象：'+selectedView.label+' / '+selectedView.source_event_id+'；同一选点 '+fmt(pick.lat,2)+'°N，'+fmt(pick.lon,2)+'°E。';
    if(!pos)description+='此点在该运行域外，不把它替换成边缘格点，曲线为空。';
    else if(ti===undefined)description+='此运行没有当前 UTC 时次；仍显示该点实际可用时次的曲线。';
    else{
      const {y,x}=pos,wr=ratio(ds,'wind',ti,y,x),hr=ratio(ds,'wave',ti,y,x),wv=sample(ds,'wind_valid',ti,y,x)===1,hv=sample(ds,'wave_valid',ti,y,x)===1,jv=sample(ds,'joint_valid',ti,y,x)===1;
      description+='当前风 '+fmt(wv?sample(ds,'wind_ms',ti,y,x):NaN)+' m/s / P95 '+fmt(wv?sample(ds,'wind_P95_ms',ti,y,x):NaN)+'（比值 '+fmt(wr)+'）；浪 '+fmt(hv?sample(ds,'wave_m',ti,y,x):NaN)+' m / P95 '+fmt(hv?sample(ds,'wave_P95_m',ti,y,x):NaN)+'（比值 '+fmt(hr)+'）。';
      description+=jv&&Number.isFinite(wr)&&Number.isFinite(hr)?wr>=1&&hr>=1?'此点此刻风浪双达阈值。':'此点此刻未同时双达阈值。':'此点当前联合资料不足，不能判断共同超阈。';
      const member=maskFor(selectedView)[(ti*ds.Y+y)*ds.X+x];description+=member===1?' 此点属于当前时刻所选事件。':member===255?' 此点当前事件标签未知。':' 此点不属于当前时刻所选事件；可用于上下文查看。';
    }
    text('pointInfo',description);drawCurve(ds,pos);
  }
  function drawCurve(ds,pos) {
    const canvas=$('pointCurve'),c=canvas.getContext('2d'),l=68,r=24,t=25,b=67,w=canvas.width-l-r,h=canvas.height-t-b;
    c.clearRect(0,0,canvas.width,canvas.height);c.fillStyle='#fff';c.fillRect(0,0,canvas.width,canvas.height);
    const low=timeline[0],high=timeline[timeline.length-1],xx=value=>l+(high === low ? .5 : (value-low)/(high-low))*w;
    const values=pos?['wind','wave'].map(kind=>ds.ts.map((_,i)=>ratio(ds,kind,i,pos.y,pos.x))):[[],[]];
    let maximum=1.5;for(const array of values)for(const v of array)if(Number.isFinite(v))maximum=Math.max(maximum,v*1.08);
    const yy=value=>t+h-value/maximum*h,task=selectedTaskForView(selectedView.view_id),metrics=selectedView.metrics||{};
    const start=stamp(task?.observed_window?.start_utc||metrics.start_utc),end=stamp(task?.observed_window?.end_utc||metrics.end_utc);
    if(Number.isFinite(start)&&Number.isFinite(end)){c.fillStyle='#e6eff4';c.fillRect(Math.max(l,xx(start)),t,Math.max(0,Math.min(l+w,xx(end))-Math.max(l,xx(start))),h);}
    c.strokeStyle='#a3b8c3';c.strokeRect(l,t,w,h);c.fillStyle='#48636f';c.font='16px system-ui';c.textAlign='right';for(let i=0;i<=4;i++)c.fillText((maximum*i/4).toFixed(1),l-10,yy(maximum*i/4)+5);
    c.setLineDash([8,6]);c.strokeStyle='#596f79';c.beginPath();c.moveTo(l,yy(1));c.lineTo(l+w,yy(1));c.stroke();c.setLineDash([]);
    for(let j=0;j<2;j++){c.strokeStyle=j?'#187fa6':'#c47a24';c.lineWidth=2.5;c.beginPath();let previous=-1;for(let i=0;i<ds.T;i++){const value=values[j][i];if(!Number.isFinite(value)){previous=-1;continue;}const x=xx(ds.ts[i]),y=yy(value);if(previous>=0&&ds.ts[i]-ds.ts[previous]===10800000)c.lineTo(x,y);else c.moveTo(x,y);previous=i;}c.stroke();}
    c.strokeStyle='#9a316b';c.lineWidth=1.7;c.beginPath();c.moveTo(xx(currentTime()),t);c.lineTo(xx(currentTime()),t+h);c.stroke();
    c.fillStyle='#48636f';for(let i=0;i<=4;i++){const ti=Math.round((timeline.length-1)*i/4);c.textAlign=i===0?'left':i===4?'right':'center';c.fillText(utc(timeline[ti]).replace('T',' ').replace(':00:00Z','Z'),xx(timeline[ti]),t+h+30);}c.textAlign='center';
    c.fillText(pos?'同一选点的风/风 P95（橙）与浪/浪 P95（蓝），P95 = 1':'此选点在所选运行域外，无该点曲线；请切换对象或选点',canvas.width/2,canvas.height-8);
  }
  function setupCandidates(keepStorm=null) {
    $('candidate').replaceChildren();const candidates=selectedView.track?.candidates||[];
    for(const [i,row] of candidates.entries()){const option=document.createElement('option');option.value=String(i);option.textContent=row.storm_id+(row.name&&row.name!==row.storm_id?' '+row.name:'')+' · '+(words[row.status]||row.status);$('candidate').append(option);}
    if(!candidates.length){const option=document.createElement('option');option.value='';option.textContent='未提供可评估的候选路径';$('candidate').append(option);}
    const index=candidates.findIndex(row=>row.storm_id===keepStorm);if(index>=0)$('candidate').value=String(index);$('candidate').disabled=!candidates.length;
  }
  const candidate = () => selectedView?.track?.candidates?.[Number($('candidate').value)]||null;
  const currentNodes = ca => (ca?.nodes||[]).filter(node=>stamp(node.time_utc)===currentTime());
  const point = value => value && Number.isFinite(value.latitude??value.lat) && Number.isFinite(value.longitude??value.lon) ? {lat:value.latitude??value.lat,lon:value.longitude??value.lon} : null;
  function renderTrack() {
    const ca=candidate(),nodes=currentNodes(ca),previous=$('node').value;$('node').replaceChildren();
    for(const [i,node] of nodes.entries()){const option=document.createElement('option');option.value=String(i);option.textContent=String(node.node_id);$('node').append(option);}
    if(!nodes.length){const option=document.createElement('option');option.value='';option.textContent='本时刻无此事件节点';$('node').append(option);}
    if(nodes[Number(previous)])$('node').value=previous;$('node').disabled=!nodes.length;$('nodeRows').replaceChildren();
    for(const node of nodes){const tr=document.createElement('tr');for(const value of [node.node_id,Number.isFinite(node.area_fraction_within_radius)?fmt(node.area_fraction_within_radius*100,2)+'%':'未知',words[node.point?.status]||node.track_status||'缺定位',node.associated_path_nodes_to_this_node??'未提供']){const td=document.createElement('td');td.textContent=value;tr.append(td);}$('nodeRows').append(tr);}
    if(!nodes.length){const tr=document.createElement('tr'),td=document.createElement('td');td.colSpan=4;td.textContent='此时没有该事件的节点，不据此认定整条事件有或没有台风支持。';tr.append(td);$('nodeRows').append(tr);}
    if(ca){const known=ca.known_times_utc||[],missing=ca.missing_times_utc||[];text('trackStatus','候选 '+ca.storm_id+' '+(ca.name||'')+'；程序状态：'+(words[ca.status]||ca.status)+'。事件时次有定位 '+known.length+' 个、缺定位 '+missing.length+' 个；当前 '+nodes.length+' 个节点。候选清单未证明穷尽，程序支持不表示因果。'+(missing.length?' 缺定位时次：'+missing.join('、'):' 本候选给定事件时次中未记录缺定位。'));}
    else text('trackStatus','本条没有可显示的候选路径证据，不能将候选列表为空解释为没有台风。');
    renderWitness(ca);text('trackRaw',pretty(ca||selectedView.track||{}));drawTrack();
  }
  function renderWitness(ca) {
    $('witnessRows').replaceChildren();const witness=ca?.support_witness;
    if(!witness){text('witnessSummary','没有可读的连续分支见证，仅看某一时刻圈内比例不足以确认支持。');return;}
    const ids=witness.node_ids||[],byId=new Map((ca.nodes||[]).map(node=>[String(node.node_id),node])),edges=new Set((witness.edges||[]).map(edge=>String(edge.source)+'>'+String(edge.target)));
    text('witnessSummary','程序连续分支：'+(witness.meets_support_rule?'达到冻结支持规则':'尚未达到冻结支持规则')+'；同一条链 '+ids.length+' 个节点，首末跨度 '+fmt(witness.first_to_last_hours,1)+' h。下表显示完整链，不把平行分支累计为连续节点。');
    for(const [i,id] of ids.entries()){
      const node=byId.get(String(id)),tr=document.createElement('tr');tr.className='click-row'+(node&&stamp(node.time_utc)===currentTime()?' current-row':'');
      const time=node?.time_utc||witness.times_utc?.[i]||'未知';const linked=i?edges.has(String(ids[i-1])+'>'+String(id))?'是（实际有向边）':'未提供合法边':'链首';
      for(const value of [time,id,node&&Number.isFinite(node.area_fraction_within_radius)?fmt(node.area_fraction_within_radius*100,2)+'%':'未知',words[node?.point?.status]||node?.track_status||'缺定位',linked]){const td=document.createElement('td');td.textContent=value;tr.append(td);}
      tr.onclick=()=>{const index=timeline.indexOf(stamp(time));if(index>=0){timeIndex=index;renderTime();}};$('witnessRows').append(tr);
    }
  }
  function destination(lat,lon,bearing,km) {const r=Math.PI/180,p=lat*r,l=lon*r,b=bearing*r,a=km/6371.0088,p2=Math.asin(Math.sin(p)*Math.cos(a)+Math.cos(p)*Math.sin(a)*Math.cos(b)),l2=l+Math.atan2(Math.sin(b)*Math.sin(a)*Math.cos(p),Math.cos(a)-Math.sin(p)*Math.sin(p2));return{lat:p2/r,lon:((l2/r+540)%360)-180};}
  function drawTrack() {
    const canvas=$('trackMap'),c=canvas.getContext('2d'),g=geometry(canvas),ca=candidate(),nodes=currentNodes(ca),selected=nodes[Number($('node').value)]||nodes[0],per=(ca?.per_time||[]).find(row=>stamp(row.time_utc)===currentTime());
    const fix=point(selected?.point)||point(per?.point);c.clearRect(0,0,canvas.width,canvas.height);c.fillStyle='#eef5f7';c.fillRect(g.l,g.t,g.w,g.h);c.save();c.beginPath();c.rect(g.l,g.t,g.w,g.h);c.clip();
    for(const node of nodes){c.fillStyle=node===selected?'#287f9a':'#a0c4d1';for(const cell of node.geometry?.cells_lat_lon||[]){const lat=Array.isArray(cell)?cell[0]:cell.latitude,lon=Array.isArray(cell)?cell[1]:cell.longitude;if(!Number.isFinite(lat)||!Number.isFinite(lon))continue;const [x,y]=project(g,lat,lon),w=.5/(g.maxLon-g.minLon)*g.w,h=.5/(g.maxLat-g.minLat)*g.h;c.fillRect(x-w/2,y-h/2,w+.3,h+.3);}}
    if(fix){c.strokeStyle='#be5731';c.lineWidth=2.4;c.setLineDash([7,5]);c.beginPath();let last=null;for(let bearing=0;bearing<=360;bearing+=2){const next=destination(fix.lat,fix.lon,bearing,800),[x,y]=project(g,next.lat,next.lon);if(!last||Math.abs(next.lon-last.lon)>180)c.moveTo(x,y);else c.lineTo(x,y);last=next;}c.stroke();c.setLineDash([]);const[x,y]=project(g,fix.lat,fix.lon);c.fillStyle='#9c3535';c.beginPath();c.arc(x,y,6,0,Math.PI*2);c.fill();c.font='18px system-ui';c.fillText('同刻中心',x+9,y-9);}
    c.restore();axes(canvas,g);c.fillStyle='#425e6b';c.font='17px system-ui';c.textAlign='left';c.fillText(utc(currentTime()),g.l,18);
    if(!fix){c.fillStyle='#8d4227';c.fillText(nodes.length?'本时刻定位未知，不绘制中心或距离圈':'本时刻无此事件节点，无同刻定位证据',g.l+12,g.t+32);}
    else{const outside=fix.lat<g.minLat||fix.lat>g.maxLat||fix.lon<g.minLon||fix.lon>g.maxLon;c.fillStyle='#8d4227';c.fillText('中心 '+fmt(fix.lat,2)+'°N / '+fmt(fix.lon,2)+'°E · 800 km'+(outside?'（中心在图框外）':''),g.l,canvas.height-8);}
  }
  function readForm() { return labelValid({task_id:selectedTask.task_id,task_fingerprint:selectedTask.task_fingerprint,actor_type:'human',reviewer:$('reviewer').value.trim(),reviewed_at_utc:new Date().toISOString(),reference_scope:'observed_window',decision:$('decision').value,field_decisions:Object.fromEntries(Object.keys(F).map(key=>[key,$('f-'+key).value])),notes:$('notes').value.trim()}); }
  function readOpinion() {return opinionValid({group_id:current.group_id,evidence_fingerprint:current.evidence_fingerprint,actor_type:'human',reviewer:$('reviewer').value.trim(),reviewed_at_utc:new Date().toISOString(),connection_identity:$('connectionIdentity').value,notes:$('connectionNotes').value.trim()});}
  function install() {
    META=JSON.parse($('targeted-meta').textContent);D=window.P4_TARGETED_DATA;
    need(META&&typeof META.run_id==='string'&&/^[a-f0-9]{64}$/.test(META.run_id),'缺少新版判读版本号');
    need(D&&Array.isArray(D.groups)&&D.groups.length&&Array.isArray(D.tasks)&&D.tasks.length&&D.datasets,'缺少 data.js 或定向证据资料');
    groups=D.groups;tasks=D.tasks;groupMap=new Map(groups.map(group=>[group.group_id,group]));taskMap=new Map(tasks.map(task=>[task.task_id,task]));viewMap=new Map();
    need(groupMap.size===groups.length&&taskMap.size===tasks.length,'组或人工任务编号重复');
    for(const group of groups){need(['spatial','temporal'].includes(group.kind)&&Array.isArray(group.views)&&group.views.length&&Array.isArray(group.review_task_ids)&&group.review_task_ids.length,'判读组缺少对象或新任务');for(const view of group.views){need(!viewMap.has(view.view_id),'查看对象编号重复');viewMap.set(view.view_id,view);}}
    for(const task of tasks){const group=groupMap.get(task.group_id),view=viewMap.get(task.view_id);need(group&&group.views.includes(view)&&view.is_review_target&&group.review_task_ids.includes(task.task_id),'人工任务不属于对应新运行');need(task.source_event_id===view.source_event_id&&task.source_run_id===view.source_run_id&&JSON.stringify(task.manifest_ref)===JSON.stringify(view.manifest_ref),'人工任务与查看运行错配');need(typeof task.task_fingerprint==='string'&&task.task_fingerprint.length===64,'缺少新版任务证据指纹');}
    for(const group of groups)need(group.review_task_ids.every(id=>taskMap.get(id)?.group_id===group.group_id)&&new Set(group.review_task_ids).size===group.review_task_ids.length,'组的人工任务清单无效');
    localKey='p4-targeted-review-'+META.run_id;
    for(const [key,[name,help]] of Object.entries(F)){const div=document.createElement('div');div.className='field';const label=document.createElement('label');label.htmlFor='f-'+key;label.textContent=name;const select=document.createElement('select');select.id='f-'+key;for(const[value,title]of[['','尚未判读'],['accept','与证据相符（仅窗内）'],['needs_revision','需要修改'],['insufficient_data','资料不足／无法确认']]){const option=document.createElement('option');option.value=value;option.textContent=title;select.append(option);}const paragraph=document.createElement('p');paragraph.className='help';paragraph.textContent=help;div.append(label,select,paragraph);$('reviewFields').append(div);}
    try{const cached=JSON.parse(localStorage.getItem(localKey)||'null');if(cached){restore(cached);$('reviewer').value=cached.reviewer||'';}}catch(error){text('globalStatus','未载入本地草稿：'+error.message);}
    $('kindFilter').onchange=()=>refreshGroups();$('pendingOnly').onchange=()=>refreshGroups();$('search').oninput=()=>refreshGroups();$('groupList').onchange=()=>selectGroup(groupMap.get($('groupList').value));
    $('prevGroup').onclick=()=>{const index=shown.indexOf(current);if(index>0)selectGroup(shown[index-1]);};$('nextGroup').onclick=()=>{const index=shown.indexOf(current);if(index>=0&&index<shown.length-1)selectGroup(shown[index+1]);};
    $('time').oninput=()=>{timeIndex=Number($('time').value);renderTime();};$('timePrev').onclick=()=>{if(timeIndex>0){timeIndex--;renderTime();}};$('timeNext').onclick=()=>{if(timeIndex<timeline.length-1){timeIndex++;renderTime();}};$('mapField').onchange=renderTime;
    $('evidenceView').onchange=()=>{const storm=candidate()?.storm_id;selectedView=viewMap.get($('evidenceView').value);setupCandidates(storm);renderPoint();renderTrack();};$('candidate').onchange=renderTrack;$('node').onchange=drawTrack;
    $('reviewTask').onchange=()=>{selectedTask=taskMap.get($('reviewTask').value);selectedView=viewMap.get(selectedTask.view_id);$('evidenceView').value=selectedView.view_id;renderForm();setupCandidates();renderPoint();renderTrack();text('status','已切换本次填写对象；每个新事件分别保存。');};
    $('saveLabel').onclick=()=>{try{need(evidenceReady&&selectedTask,'本组证据尚未载入');const row=readForm();let opinion=null;if(current.connection_review_required&&$('connectionIdentity').value)opinion=readOpinion();labels.set(row.task_id,row);if(opinion)opinions.set(opinion.group_id,opinion);persist();const keep=current.group_id;refreshGroups(keep);text('status','已保存本条人工意见。'+(current?.connection_review_required&&!opinions.has(current.group_id)?' 此组连接身份意见尚未保存，可另选证据不足并说明。':''));}catch(error){text('status',error.message);}};
    $('clear').onclick=()=>{if(!selectedTask)return;labels.delete(selectedTask.task_id);persist();const keep=current.group_id;refreshGroups(keep);text('status','已清除此条意见，原两轮意见不受影响。');};
    $('saveConnection').onclick=()=>{try{need(evidenceReady&&current?.connection_review_required,'本组不需要连接意见');const row=readOpinion();opinions.set(row.group_id,row);persist();stats();text('connectionStatus','已保存本组连接身份意见，不修改正式图或事件编号。');}catch(error){text('connectionStatus',error.message);}};
    $('clearConnection').onclick=()=>{if(!current)return;opinions.delete(current.group_id);$('connectionIdentity').value='';$('connectionNotes').value='';persist();stats();text('connectionStatus','本组连接身份意见已清除。');};
    $('reviewer').onchange=persist;
    $('exportBtn').onclick=()=>{try{const value=makeExport(),blob=new Blob([JSON.stringify(value,null,2)],{type:'application/json;charset=utf-8'}),url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='p4-targeted-human-reference-'+META.run_id.slice(0,12)+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),2000);text('globalStatus','已导出 '+value.labels.length+' 条新事件意见和 '+value.group_opinions.length+' 条连接身份意见。请保留 JSON 文件并把路径发回对话。');}catch(error){text('globalStatus',error.message);}};
    $('importBtn').onclick=()=>$('importFile').click();$('importFile').onchange=async event=>{try{const file=event.target.files[0];if(!file)return;const value=JSON.parse(await file.text());validateExport(value);restore(value);persist();refreshGroups();text('globalStatus','已恢复 '+value.labels.length+' 条新事件意见和 '+value.group_opinions.length+' 条连接意见。');}catch(error){text('globalStatus','未导入任何意见：'+error.message);}finally{event.target.value='';}};
    text('version','本页版本 '+META.run_id+' · 新窗口分别签署 · 原意见只读 · 独立计分未开放');
    window.P4Targeted={validateLabel:labelValid,validateOpinion:opinionValid,validateExport,makeExport,decodeField,getState:()=>({run_id:META.run_id,group_id:current?.group_id,task_id:selectedTask?.task_id,view_id:selectedView?.view_id,time_utc:timeline.length?utc(currentTime()):null,point:pick?{...pick}:null,saved_labels:labels.size,saved_group_opinions:opinions.size,group_count:groups.length,task_count:tasks.length,evidence_ready:evidenceReady,groups:groups.map(g=>({group_id:g.group_id,kind:g.kind,title:g.title,task_ids:g.review_task_ids})),tasks:tasks.map(t=>({task_id:t.task_id,group_id:t.group_id,view_id:t.view_id,task_fingerprint:t.task_fingerprint}))}),selectGroup:id=>{need(groupMap.has(id),'未知组');selectGroup(groupMap.get(id));},selectTask:id=>{need(taskMap.has(id),'未知任务');const task=taskMap.get(id);selectGroup(groupMap.get(task.group_id));$('reviewTask').value=id;$('reviewTask').onchange();}};
    refreshGroups();
  }
  try{install();}catch(error){fail(error);}
})();

