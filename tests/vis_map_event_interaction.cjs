// Run the actual component script with a small browser/MapLibre double.
// These checks cover the two user choices and their frame/version boundaries.
const fs = require('node:fs');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const path = require('node:path');
const P = require('../assets/map/vis_protocol.js');
const T = require('../assets/map/frame_transition.js');
const GlobeRotation = require('../assets/map/globe_rotation.js');
const NativeGridOverview = require('../assets/map/native_grid_overview.js');
const palette = require('../assets/map/vis_style.json');
const windLandMask = fs.readFileSync(path.join(__dirname, '../assets/map/wind_land_mask.js'), 'utf8');

class Element {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase(); this.children = []; this.style = {}; this.dataset = {};
    this.attributes = {}; this.value = ''; this.checked = true; this.hidden = false;
    this.clientWidth = 1000; this.offsetTop = 0; this.offsetHeight = 100;
    this.className = ''; this._text = '';
    this.classList = { add: name => { this.className += ' ' + name; } };
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  get textContent() { return this._text + this.children.map(child => child.textContent).join(''); }
  append(...children) {
    for (let child of children) {
      if (typeof child !== 'object') { const text = new Element('#text'); text.textContent = child; child = text; }
      child.parentElement = this; this.children.push(child);
    }
  }
  appendChild(child) { this.append(child); return child; }
  replaceChildren(...children) { this.children = []; this._text = ''; this.append(...children); }
  get lastChild() { return this.children.at(-1); }
  get options() {
    return this.tagName === 'SELECT' ? descendants(this, node => node.tagName === 'OPTION') : undefined;
  }
  setAttribute(key, value) { this.attributes[key] = String(value); }
  removeAttribute(key) { delete this.attributes[key]; }
  getAttribute(key) { return this.attributes[key] ?? null; }
  addEventListener(name, fn) { this['on' + name] = fn; }
  scrollIntoView(options) { this.scroll = options; }
  remove() { this.removed = true; }
  getContext() { return { stroke() {}, getImageData() { return {}; }, drawImage() {} }; }
}
function descendants(root, predicate) {
  return root.children.flatMap(child => [...(predicate(child) ? [child] : []), ...descendants(child, predicate)]);
}

function createHarness() {
  const elements = {}, popups = [], markers = [], messages = [], checks = [], events = {};
  const el = id => {
    if (!elements[id]) { elements[id] = new Element(id === 'map-chart' ? 'select' : 'div'); elements[id].id = id; }
    return elements[id];
  };
  for (const layers of ['field', 'event-fill,event-halo,event-line,event-hover-halo,event-hover-line,centers,comparison-old-halo,comparison-old',
    'track-halo,track-line,track-nodes,track-interpolated,current', 'peaks']) {
    const input = new Element('input'); input.dataset.layers = layers; input.parentElement = new Element('label'); checks.push(input);
  }
  for (const value of ['', 'event-process', 'point-panel']) {
    const option = new Element('option'); option.value = value; el('map-chart').append(option);
  }
  el('opacity').value = '86'; el('wind-density').value = '2'; el('map-dataset-search').value = '';
  el('map-storm-search').value = ''; el('replay-speed').value = '1';
  el('show-land-wind').checked = false;
  class FakeMap extends EventEmitter {
    constructor(options) {
      super(); this.sources = {}; this.layers = { satellite: { layout: {} } }; this.loading = new Set();
      this.canvas = { style: {}, width: 1000, height: 580 }; this.hits = []; this.queries = [];
      this.projection = options.style.projection.type;
    }
    addSource(id, options) { this.sources[id] = { ...options, setData(data) { this.data = data; } }; }
    getSource(id) { return this.sources[id]; }
    isSourceLoaded(id) { return Boolean(this.sources[id]) && !this.loading.has(id); }
    areTilesLoaded() { return this.loading.size === 0; }
    addLayer(layer) { this.layers[layer.id] = layer; }
    getLayer(id) { return this.layers[id]; }
    getLayoutProperty(id, key) { return this.layers[id]?.layout?.[key]; }
    setLayoutProperty(id, key, value) { (this.layers[id].layout ||= {})[key] = value; }
    getPaintProperty(id, key) { return this.layers[id]?.paint?.[key]; }
    setPaintProperty(id, key, value) { (this.layers[id].paint ||= {})[key] = value; }
    setFilter(id, filter) { this.layers[id].filter = filter; }
    getCanvas() { return this.canvas; }
    getCanvasContainer() { return el('canvas-container'); }
    getContainer() { return el('map'); }
    getCenter() { return { toArray: () => [125, 34] }; }
    getZoom() { return 4; } getBearing() { return 0; }
    getPadding() { return this.lastJump?.padding || { top: 0, bottom: 0, left: 0, right: 0 }; }
    isMoving() { return false; }
    project(coords) { return { x: coords.lng, y: coords.lat }; }
    resize() {} triggerRepaint() {} addControl() {} addImage() {} flyTo() {}
    setProjection(projection) { this.projection = projection.type; }
    fitBounds(bounds) { this.lastBounds = bounds; }
    easeTo(options) { this.lastEase = options; }
    jumpTo(options) { this.lastJump = options; }
    queryRenderedFeatures(point, options) {
      this.queries.push({ point, options });
      return this.hits.filter(hit => options.layers.includes(hit.layer.id) && this.getLayoutProperty(hit.layer.id, 'visibility') !== 'none');
    }
    remove() { this.removeAllListeners(); this.removed = true; }
  }
  class Popup extends EventEmitter {
    constructor(options = {}) { super(); this.options = options; popups.push(this); }
    setLngLat(coords) { this.coords = coords; return this; }
    setDOMContent(content) { this.content = content; return this; }
    addTo(map) { this.map = map; this.shown = true; return this; }
    isOpen() { return Boolean(this.shown); }
    getElement() { return this.content; }
    remove() { const wasShown = this.shown; this.shown = false; if (wasShown) this.emit('close'); return this; }
  }
  class Marker {
    constructor(options = {}) { this.element = options.element; markers.push(this); }
    setLngLat(coords) { this.coords = coords; return this; }
    addTo() { return this; } getElement() { return this.element; } remove() { this.removed = true; }
  }
  class Option extends Element {
    constructor(label, value) { super('option'); this.textContent = label; this.value = value; }
  }
  const parent = { postMessage(message) { if (message.type === 'streamlit:setComponentValue') messages.push(message.value); } };
  const sandbox = {
    console, URL, Blob, Response, DecompressionStream, atob, performance, Option, Path2D: class {},
    VisProtocol: P, VisFrameTransition: T,
    GlobeRotation: { create: (map, options) => GlobeRotation.create(map, {
      ...options, requestFrame: () => 1, cancelFrame() {},
    }) },
    maplibregl: { Map: FakeMap, Popup, Marker, NavigationControl: class {}, ScaleControl: class {} },
    ResizeObserver: class { observe() {} disconnect() {} },
    sessionStorage: { getItem() { return null; }, setItem() {} },
    setTimeout(fn) { sandbox.scheduled = fn; return 1; }, clearTimeout() { sandbox.scheduled = null; },
    document: {
      body: new Element('body'), getElementById: el,
      querySelector(selector) {
        if (selector === '[data-layers*="event-fill"]') return checks.find(input => input.dataset.layers.startsWith('event-fill'));
        return checks.find(input => selector.includes(input.dataset.layers));
      },
      querySelectorAll() { return checks; },
      createElement: tag => new Element(tag), createElementNS: (_, tag) => new Element(tag),
      createTextNode(text) { const node = new Element('#text'); node.textContent = text; return node; },
      addEventListener(name, fn) { events['document:' + name] = fn; },
    },
    window: { parent, location: { href: 'http://127.0.0.1/assets/map/index.html' }, addEventListener(name, fn) { events[name] = fn; } },
  };
  vm.createContext(sandbox);
  vm.runInContext(windLandMask, sandbox);
  const html = fs.readFileSync(path.join(__dirname, '../assets/map/index.html'), 'utf8');
  vm.runInContext(html.slice(html.lastIndexOf('<script>') + 8, html.lastIndexOf('</script>')), sandbox);
  return {
    el, checks, popups, markers, messages, sandbox,
    get map() { return vm.runInContext('activeMap', sandbox); },
    async render(payload) { await events.message({ source: parent, data: { type: 'streamlit:render', args: { payload } } }); },
    commit() { this.map.emit('render'); },
    visiblePopups() { return popups.filter(popup => popup.shown); },
    dispose() { events.pagehide(); },
  };
}

const empty = () => ({ type: 'FeatureCollection', features: [] });
const grid = { latitude: [34, 33.5], longitude: [125, 125.5], bounds: [124.75, 33.25, 125.75, 34.25] };
const times = ['2026-11-22T00:00:00Z', '2026-11-22T03:00:00Z'];
const shape = id => ({ type: 'Feature', properties: { event_id: id, centroid: [125.25, 33.75] }, geometry: { type: 'Polygon',
  coordinates: [[[125, 33.5], [125.5, 33.5], [125.5, 34], [125, 34], [125, 33.5]]] } });
const hit = (id, layer = 'event-fill') => ({ ...shape(id), layer: { id: layer } });
function payload(index = 0, event = null) {
  const peaks = { wind_peak: { value: 21, unit: 'm/s', occurrences: [] }, wave_peak: { value: 6, unit: 'm', occurrences: [] } };
  const eventRows = times.map((valid_time_utc, frame_index) => ({ frame_index, valid_time_utc, event_status: 'active', area_km2: 100, wind_peak_ms: 21, wave_peak_m: 6 }));
  const row = { formal_event_union_area_km2: 100, joint_exceedance_area_km2: 100, joint_exceedance_fraction: .2, active_event_family_count: 2 };
  const catalog = Object.fromEntries(['e1', 'e2'].map((id, i) => [id, {
    id, number: i + 1, short_label: '风浪事件 ' + (i + 1), time_label: '11-22 00:00 → 11-22 03:00 UTC · 跨度 3 h',
    start_utc: times[0], end_utc: times[1], wind_peak_ms: 21 + i, wave_peak_m: 6 + i,
  }]));
  return {
    mode: 'forecast', dataset_version: 'v1', manifest_sha256: 'hash1', context_id: 'forecast-c1', cycle_id: 'c1',
    case: 'c1', case_label: '预报 c1', event, time: times[index], subtitle: times[index] + ' · 预报', field: '风速',
    unit: 'm/s', zmax: 30, palette, bounds: grid.bounds, grid,
    ...Object.fromEntries(['cells', 'study', 'track', 'current', 'peaks', 'centers', 'targets', 'wind_vectors'].map(key => [key, empty()])),
    footprint: { type: 'FeatureCollection', features: event ? [shape(event)] : [shape('e1'), shape('e2')] },
    interaction: { session_id: 'session1', dataset_version: 'v1', manifest_sha256: 'hash1', case_id: 'c1', cycle_id: 'c1', frame_index: index, valid_time: times[index], request_sequence: 0 },
    event_catalog: catalog, event_navigation_enabled: true, payload_identity: 'v1:' + index + ':风速:' + event,
    toolbar: { title: '预报 c1', dataset: 'c1', datasets: [{ id: 'c1', label: '预报 c1', group: '预报' }],
      event: event || '', events: [{ id: '', label: '全部当前事件' }, ...Object.values(catalog).map(info => ({ ...info, label: info.short_label + ' · ' + info.time_label }))], status: '预报事件', association_modes: {} },
    replay: { times, wind: [[20, 21, 22, 23], [21, 22, 23, 24]], wave: [[5, 6, 7, 8], [6, 7, 8, 9]],
      analysis: [[1, 1, 1, 1], [1, 1, 1, 1]], to: [[0, 0, 0, 0], [0, 0, 0, 0]], from: [[180, 180, 180, 180], [180, 180, 180, 180]],
      wind_peak: [23, 24], wave_peak: [8, 9], objects: Object.fromEntries(times.map(time => [time, event ? [shape(event)] : [shape('e1'), shape('e2')]])), tracks: {},
      process: { domain: peaks, rows: times.map(() => ({ ...row })), ...(event ? { event: peaks, event_series: { rows: eventRows } } : {}) },
    },
  };
}

async function checkChartHover() {
  const h = createHarness();
  h.sandbox.DOMPoint = class {
    constructor(x, y) { this.x = x; this.y = y; }
    matrixTransform() { return this; }
  };
  Object.assign(h.sandbox.window, { innerWidth: 1000, innerHeight: 800 });
  const hover = (svg, x) => {
    svg.getScreenCTM = () => ({ inverse() { return this; } });
    svg.onpointermove({ pointerType: 'mouse', clientX: x, clientY: 35 });
  };
  const frame = payload();
  frame.replay.wave_peak[1] = null;
  await h.render(frame); h.map.emit('load'); h.commit();
  const replay = h.el('replay-chart'), tooltip = h.el('chart-tooltip');
  hover(replay, 320);
  assert.equal(h.el('replay-hover-cursor').getAttribute('x1'), '400');
  assert.equal(h.el('chart-tooltip-time').textContent, '2026-11-22 03:00:00 UTC');
  assert.deepEqual(h.el('chart-tooltip-values').children.map(row => row.children.map(cell => cell.textContent)),
    [['区域最大风速', '24.00 m/s'], ['区域最大有效波高', '缺测']]);
  assert.equal(tooltip.hidden, false);
  assert.equal(h.el('map').dataset.frameIndex, '0');
  assert.equal(h.messages.length, 0);
  replay.onpointerleave();
  assert.equal(tooltip.hidden, true);
  assert.equal(h.el('replay-hover-cursor').getAttribute('visibility'), 'hidden');

  const staticFrame = payload();
  staticFrame.diagnostic_process = staticFrame.replay;
  delete staticFrame.replay;
  staticFrame.payload_identity += ':static';
  await h.render(staticFrame); h.commit();
  const chart = descendants(h.el('region-charts'), node => node.getAttribute('aria-label') === '共同超阈面积占共同可分析面积（%）')[0];
  hover(chart, 480);
  assert.equal(chart.onclick, undefined);
  assert.equal(h.el('chart-tooltip-time').textContent, '2026-11-22 03:00:00 UTC');
  assert.equal(h.el('chart-tooltip-values').children[0].lastChild.textContent, '20.00 %');
  chart.onpointerleave();
  h.dispose();
}

async function checkLandWind() {
  const h = createHarness();
  const inland = { lng: 121.5, lat: 24.5 };
  const offshore = { lng: 122, lat: 24.5 };
  const coordinates = point => [point.lng, point.lat];
  const arrow = (point, speed) => ({
    type: 'Feature', geometry: { type: 'Point', coordinates: coordinates(point) },
    properties: { speed, spacing: 4, to_deg: 0 },
  });
  const render = async frame => { await h.render(frame); h.commit(); };
  const frame = payload();
  frame.bounds = [121.25, 23.75, 122.25, 24.75];
  frame.grid = { latitude: [24.5, 24], longitude: [121.5, 122], bounds: frame.bounds };
  frame.wind_vectors.features.push(arrow(inland, 20), arrow(offshore, 21));
  await h.render(frame); h.map.emit('load'); h.commit();
  const arrows = () => Array.from(h.map.getSource('wind_vectors').data.features, feature => feature.properties.speed);
  const tint = () => h.map.getPaintProperty('land-overview-tint', 'fill-opacity');
  const click = (coords, hits) => {
    h.map.hits = hits;
    h.map.emit('click', { lngLat: coords, point: h.map.project(coords) });
  };
  const land = { layer: { id: 'land-overview-tint' } };
  const popup = className => h.visiblePopups().find(item => item.content.className === className);
  const notice = text => h.visiblePopups().find(item => item.content.textContent.includes(text));
  const button = (item, text) => descendants(item.content, node => node.tagName === 'BUTTON' && node.textContent === text)[0];
  const landToggle = h.el('show-land-wind');

  assert.equal(landToggle.checked, false);
  assert.equal(tint(), 1);
  assert.deepEqual(arrows(), [21]);
  assert.equal(frame.wind_vectors.features.length, 2, 'display filtering preserves both original vectors');

  h.map.loading.add('world-land');
  click(offshore, []);
  assert(notice('海岸线正在加载'));
  assert.equal(h.messages.length, 0);
  h.map.loading.delete('world-land');
  click(inland, [land]);
  assert(notice('开启「显示陆地风」'));
  assert.equal(h.messages.length, 0);
  click({ lng: 121.55, lat: 24.45 }, []);
  assert(notice('此处对应的原始格点位于陆地'), 'a coastal click is guarded when its original sample is on land');
  assert.equal(h.messages.length, 0);

  click(inland, [land, hit('e1')]);
  const eventCard = popup('event-candidates');
  assert(button(eventCard, '查看事件详情'), 'the event action remains available inside its outline');
  button(eventCard, '查看此处格点').onclick();
  assert.equal(h.messages.length, 0, 'the event action uses the same point guard');
  button(notice('开启「显示陆地风」'), '显示陆地风').onclick();
  assert.equal(landToggle.checked, true);
  assert.equal(tint(), .68);
  assert.deepEqual(arrows(), [20, 21]);
  assert.equal(h.messages.length, 0, 'the toggle does not query or change time by itself');

  click(inland, [land]);
  const request = h.messages.at(-1);
  assert.equal(request.action, 'select_point');
  assert.deepEqual([request.grid_latitude_index, request.grid_longitude_index], [0, 0]);
  assert.equal(request.valid_time, frame.time);
  await render({
    ...frame, payload_identity: 'land-ack',
    interaction: { ...frame.interaction, request_sequence: Number(request.request_id.split(':').at(-1)) },
    selection_response: { ...request, status: 'selected', sample_coordinates: { latitude: inland.lat, longitude: inland.lng } },
  });

  const wave = { ...frame, field: '有效波高', unit: 'm', zmax: 10, payload_identity: 'land-wave' };
  await render(wave);
  assert.equal(landToggle.checked, true, 'variable changes keep the land-wind preference');
  assert.equal(tint(), 1, 'land-wind preference does not change wave rendering');
  landToggle.checked = false; landToggle.onchange();
  assert.deepEqual(arrows(), [21], 'wave layer arrows use the same wind preference');
  h.el('replay-next').onclick(); h.commit();
  assert.equal(h.el('map').dataset.frameIndex, '1');
  assert.deepEqual(arrows(), [22, 24], 'replayed vector data retains the land mask');
  assert.deepEqual(h.map.getSource('footprint').data.features, frame.footprint.features, 'wind masking preserves event geometry');
  click(inland, [land]);
  assert.equal(h.messages.at(-1).action, 'select_point', 'wave point queries follow their existing route');
  await render({ ...frame, payload_identity: 'land-wind-again' });
  assert.equal(landToggle.checked, false);
  click(offshore, []);
  assert.equal(h.messages.at(-1).action, 'select_point');
  assert.deepEqual([h.messages.at(-1).grid_latitude_index, h.messages.at(-1).grid_longitude_index], [0, 1]);
  h.dispose();

  const legacy = createHarness();
  const staticFrame = { ...frame, interaction: undefined, grid: undefined, replay: undefined, toolbar: undefined };
  await legacy.render(staticFrame); legacy.map.emit('load'); legacy.commit();
  const nativeClick = () => legacy.map.emit('click', { lngLat: inland, point: legacy.map.project(inland) });
  legacy.map.hits = [land, { layer: { id: 'field' }, properties: { ...inland, value: 20, lon: inland.lng } }];
  assert.equal(legacy.map.getPaintProperty('land-overview-tint', 'fill-opacity'), 1, 'satellite mode also hides land wind');
  nativeClick();
  assert(legacy.visiblePopups().some(item => item.content.textContent.includes('开启「显示陆地风」')));
  legacy.el('show-land-wind').checked = true; legacy.el('show-land-wind').onchange();
  nativeClick();
  assert(legacy.visiblePopups().some(item => item.content.textContent.includes('20.00 m/s')), 'legacy popup uses the original wind value');
  assert.equal(legacy.messages.length, 0, 'legacy popup stays local');
  legacy.dispose();
}

async function checkEventReport() {
  const h = createHarness();
  const overview = payload();
  await h.render(overview); h.map.emit('load'); h.commit();
  const report = h.el('event-report');
  assert.equal(report.hidden, true, 'the report action requires a selected event');

  const event = payload(0, 'e2');
  event.toolbar.event_report = true;
  await h.render(event); h.commit();
  h.el('map-chart').onchange({ target: { value: 'event-process' } });
  assert.equal(h.el('event-process').hidden, false);
  assert.equal(report.hidden, false);

  const next = payload(1, 'e2');
  next.toolbar.event_report = true;
  h.map.loading.add('cells');
  await h.render(next);
  report.onclick();
  assert.equal(h.messages.length, 0, 'a pending frame cannot open a report');
  h.map.loading.clear(); h.commit();
  report.onclick();
  report.onclick();
  assert.equal(h.messages.length, 1, 'a pending report request cannot be submitted twice');
  const request = h.messages[0];
  assert.equal(request.action, 'map_control');
  assert.equal(request.control, 'event-report');
  assert.equal(request.value, 'e2');
  assert.equal(request.event, 'e2');
  assert.equal(request.valid_time, times[1]);
  assert.equal(request.manifest_sha256, next.manifest_sha256);

  next.toolbar.event_report = false;
  next.interaction.request_sequence = request.sequence;
  await h.render(next); h.commit();
  assert.equal(report.hidden, true, 'a selected event must have report support');
  report.onclick();
  assert.equal(h.messages.length, 1);
  h.dispose();

  const catalog = createHarness();
  const linked = payload(0, 'e2');
  linked.toolbar.event_report = true;
  linked.toolbar.open_event_details = true;
  await catalog.render(linked); catalog.map.emit('load'); catalog.commit();
  assert.equal(catalog.el('map-chart').value, 'event-process', 'catalog links open the selected event details');
  assert.equal(catalog.el('event-report').hidden, false);
  catalog.el('map-chart').onchange({ target: { value: '' } });
  catalog.el('replay-next').onclick(); catalog.commit();
  assert.equal(catalog.el('map').dataset.frameIndex, '1');
  assert.equal(catalog.el('map-chart').value, '', 'later frames preserve the chosen chart panel');
  catalog.dispose();
}

async function checkComparisonPoint() {
  const h = createHarness();
  const comparison = (index, viewId, target, requestId = null) => {
    const frame = payload(index);
    delete frame.toolbar;
    delete frame.replay;
    delete frame.interaction;
    return { ...frame, comparison_mode: true, old_cycle_id: 'c0', new_cycle_id: 'c1',
      comparison_selection: { view_id: viewId, request_id: requestId },
      targets: { type: 'FeatureCollection', features: [{
        type: 'Feature', properties: { label: '对比位置' }, geometry: { type: 'Point', coordinates: target },
      }] },
    };
  };
  const click = (lng, lat) => h.map.emit('click', { point: { x: 500, y: 250 }, lngLat: { lng, lat } });
  const target = () => h.map.getSource('targets').data.features[0].geometry.coordinates;

  const first = comparison(0, 'view-1', [125, 34]);
  await h.render(first); h.map.emit('load'); h.commit();
  assert.deepEqual(target(), [125, 34]);
  assert.equal(h.el('map-click-hint').textContent, '点击地图选择对比位置');
  assert.equal(h.el('map-time-hint').hidden, true);
  h.map.hits = [hit('e1')];
  h.map.emit('mousemove', { point: { x: 500, y: 250 }, lngLat: { lng: 125, lat: 34 } });
  assert.equal(h.map.getCanvas().style.cursor, 'crosshair');
  click(NaN, 34);
  click(125, 91);
  assert.equal(h.messages.length, 0);
  click(485.375, 33.75);
  const firstRequest = h.messages.at(-1);
  assert.equal(firstRequest.action, 'select_comparison_point');
  assert.equal(firstRequest.view_id, 'view-1');
  assert.equal(firstRequest.longitude, 125.375, 'a wrapped world copy sends its physical longitude');
  assert.equal(firstRequest.latitude, 33.75);
  assert.deepEqual(target(), [125, 34], 'unresolved clicks do not move the marker');
  assert.equal(h.visiblePopups().length, 0, 'event outlines do not intercept comparison clicks');

  click(125.4, 33.6);
  const nextRequest = h.messages.at(-1);
  assert.notEqual(nextRequest.request_id, firstRequest.request_id);
  await h.render(comparison(0, 'view-1', [125.5, 33.5], nextRequest.request_id)); h.commit();
  assert.deepEqual(target(), [125.5, 33.5], 'only the server-provided grid location moves the marker');
  assert.equal(h.el('map').dataset.frameState, 'ready', 'a point update does not reload field layers');

  h.map.loading.add('cells');
  await h.render(comparison(0, 'view-2', [125.5, 33.5]));
  click(125, 34);
  assert.equal(h.messages.length, 2, 'clicks wait for a committed frame when the comparison view changes');
  h.map.loading.clear(); h.commit();
  click(-234.5, 33.5);
  const later = h.messages.at(-1);
  assert.equal(later.view_id, 'view-2');
  assert.equal(later.longitude, 125.5);
  h.dispose();
}

async function run() {
  const atlas = NativeGridOverview.worldAtlas(new Uint16Array([11, 12, 13, 65535, 15, 16]),
    { latitude: [-.5, 0], longitude: [359.5, 360, 360.5] });
  assert.deepEqual([atlas[181 * 720 + 719], atlas[181 * 720], atlas[181 * 720 + 1]], [11, 12, 13]);
  assert.deepEqual([atlas[180 * 720 + 719], atlas[180 * 720], atlas[180 * 720 + 1]], [65535, 15, 16]);
  assert.equal(atlas[180 * 720 + 2], 65534, 'outside the published grid stays transparent');
  const h = createHarness();
  let frame = payload(); await h.render(frame); h.map.emit('load'); h.commit();
  const coords = { lng: 125.2, lat: 33.7 }, position = { x: 500, y: 250 };
  const move = () => h.map.emit('mousemove', { point: position, lngLat: coords });
  const click = () => h.map.emit('click', { point: position, lngLat: coords });
  const cardPopup = () => h.visiblePopups().find(popup => popup.content.className === 'event-candidates');
  const button = (popup, label, occurrence = 0) => descendants(popup.content, node => node.tagName === 'BUTTON' && node.textContent === label)[occurrence];
  const hoverPopup = () => h.visiblePopups().find(popup => popup.options.className === 'event-hover-popup');
  const selectedLabel = () => h.markers.find(marker => !marker.removed && marker.element?.className === 'selected-event-label');
  assert.equal(selectedLabel(), undefined, 'overview must leave unselected event labels hidden');

  // A peak marker remains an explicit target even when it lies inside an event.
  h.map.hits = [hit('e1'), { layer: { id: 'peaks' }, geometry: { type: 'Point', coordinates: [coords.lng, coords.lat] },
    properties: { peak_key: 'wind_peak', label: '全事件风峰', time_utc: times[0], value: 21, unit: 'm/s' } }];
  click();
  assert.equal(cardPopup(), undefined, 'event polygons must not steal the existing peak-marker action');
  assert(h.visiblePopups().some(popup => popup.content.textContent.includes('全事件风峰')));

  h.map.hits = [hit('e1'), hit('e1', 'event-line'), hit('e2')]; move();
  assert.equal(h.map.getCanvas().style.cursor, 'pointer');
  assert.equal(descendants(hoverPopup().content, node => node.className === 'event-card').length, 2, 'rendered fill/line/world copies must be deduplicated by event identity');
  assert.match(hoverPopup().content.textContent, /风浪事件 1/); assert.match(hoverPopup().content.textContent, /风浪事件 2/);
  assert.match(hoverPopup().content.textContent, /当前有效时刻（UTC）/); assert.match(hoverPopup().content.textContent, /本版事件风峰/);
  assert.match(JSON.stringify(h.map.layers['event-hover-line'].filter), /e1/);
  assert.equal(h.messages.length, 0, 'hover is local and must not select an event or point');
  const previousHover = hoverPopup(); h.map.hits = []; move();
  assert.equal(previousHover.shown, false); assert.equal(h.map.getCanvas().style.cursor, '');
  assert.equal(JSON.stringify(h.map.layers['event-hover-line'].filter).includes('e1'), false);

  h.map.hits = [hit('e1'), hit('e1', 'event-line'), hit('e2')]; click();
  let card = cardPopup(); assert(card, 'clicking a rendered event must open its action card');
  assert.equal(descendants(card.content, node => node.className === 'event-card').length, 2);
  assert.match(card.content.textContent, /多个事件/); assert(button(card, '查看事件详情')); assert(button(card, '查看此处格点'));
  const messagesBeforePoint = h.messages.length; button(card, '查看此处格点').onclick();
  assert.equal(h.messages.length, messagesBeforePoint + 1);
  const point = h.messages.at(-1);
  assert.equal(point.action, 'select_point'); assert.equal(point.valid_time, times[0]);
  assert.equal(point.click_longitude, coords.lng); assert.equal(point.click_latitude, coords.lat);
  assert.equal(point.grid_latitude_index, 1); assert.equal(point.grid_longitude_index, 0);
  assert.equal(card.shown, false);
  frame = { ...payload(), interaction: { ...frame.interaction, request_sequence: 1 }, selection_response: { ...point, status: 'out_of_domain' } };
  await h.render(frame); h.commit();

  h.map.hits = [hit('e2')]; click(); card = cardPopup(); button(card, '查看事件详情').onclick();
  const detail = h.messages.at(-1);
  assert.equal(detail.action, 'map_control'); assert.equal(detail.control, 'event'); assert.equal(detail.value, 'e2');
  assert.equal(detail.valid_time, times[0]); assert.equal(detail.frame_index, 0, 'opening details must retain the frame that was clicked');
  frame = payload(0, 'e2'); frame.interaction.request_sequence = detail.sequence;
  await h.render(frame); h.commit();
  assert.equal(h.el('map-event').value, 'e2'); assert.equal(h.el('map-chart').value, 'event-process');
  assert.equal(h.el('event-process').hidden, false); assert(h.el('event-process').scroll, 'details should be brought into view');
  assert.match(h.el('event-details-title').textContent, /风浪事件 2/);
  assert.match(selectedLabel().element.textContent, /风浪事件 2/);
  assert.deepEqual(selectedLabel().coords, [125.25, 33.75]);
  assert.equal(h.el('map').dataset.validTime, times[0]);

  // Reopening an already selected event is local; it must not send a second selection request.
  h.map.hits = [hit('e2')]; click(); card = cardPopup(); const beforeReopen = h.messages.length;
  button(card, '查看事件详情').onclick(); assert.equal(h.messages.length, beforeReopen);
  assert.equal(h.el('map-chart').value, 'event-process');

  // Both tooltip and click actions are bound to the committed frame, never partial new source data.
  move(); const oldHover = hoverPopup(); click(); const staleCard = cardPopup();
  const stalePointButton = button(staleCard, '查看此处格点');
  const staleDetailButton = button(staleCard, '查看事件详情');
  h.map.loading.add('cells'); frame = payload(1, 'e2'); frame.interaction.request_sequence = detail.sequence;
  await h.render(frame);
  assert.equal(oldHover.shown, false); assert.equal(staleCard.shown, false);
  assert.equal(h.el('map').dataset.validTime, times[0]);
  h.map.hits = [hit('e1')]; move(); assert.equal(hoverPopup(), undefined, 'loading geometry must not produce event hints');
  const beforeStale = h.messages.length; stalePointButton.onclick(); staleDetailButton.onclick();
  assert.equal(h.messages.length, beforeStale, 'closed cards from an old frame must not dispatch actions');
  h.map.loading.clear(); h.commit(); assert.equal(h.el('map').dataset.validTime, times[1]);

  // Hidden event outlines do not intercept the existing ordinary point-query path.
  const outlineToggle = h.checks.find(input => input.dataset.layers.startsWith('event-fill'));
  outlineToggle.checked = false; outlineToggle.onchange(); move(); assert.equal(hoverPopup(), undefined);
  assert.equal(selectedLabel(), undefined, 'hiding the event outline must hide its label');
  const beforePlainPoint = h.messages.length; click();
  assert.equal(h.messages.length, beforePlainPoint + 1); assert.equal(h.messages.at(-1).action, 'select_point');
  assert.equal(h.messages.at(-1).valid_time, times[1]);
  outlineToggle.checked = true; outlineToggle.onchange();

  // Dataset changes invalidate an otherwise identical event number and old UI actions.
  h.el('map-projection').onclick();
  assert.equal(h.map.projection, 'mercator');
  frame = payload(); frame.dataset_version = 'v2'; frame.manifest_sha256 = 'hash2'; frame.context_id = 'forecast-c2';
  frame.cycle_id = frame.case = 'c2'; frame.interaction = { ...frame.interaction, session_id: 'session2', dataset_version: 'v2', manifest_sha256: 'hash2', case_id: 'c2', cycle_id: 'c2', request_sequence: 50 };
  frame.payload_identity = 'v2:0:风速:null'; frame.toolbar.dataset = 'c2'; frame.toolbar.datasets = [{ id: 'c2', label: '预报 c2', group: '预报' }];
  await h.render(frame); h.commit();
  assert.equal(h.map.projection, 'globe');
  assert.equal(h.el('map').dataset.rotation, 'running');
  const beforeVersionStale = h.messages.length; stalePointButton.onclick(); staleDetailButton.onclick();
  assert.equal(h.messages.length, beforeVersionStale);
  h.dispose(); assert.equal(h.map, null); assert(h.popups.every(popup => !popup.shown));

  // Forecast pages with a native Streamlit selector share the action protocol without a map toolbar.
  const native = createHarness(); let nativeFrame = payload(); delete nativeFrame.toolbar;
  await native.render(nativeFrame); native.map.emit('load'); native.commit();
  native.map.hits = [hit('e1')]; native.map.emit('click', { point: position, lngLat: coords });
  const nativeCard = native.visiblePopups().find(popup => popup.content.className === 'event-candidates');
  button(nativeCard, '查看事件详情').onclick();
  const nativeRequest = native.messages.at(-1);
  assert.equal(nativeRequest.control, 'event'); assert.equal(nativeRequest.value, 'e1');
  nativeFrame = payload(0, 'e1'); delete nativeFrame.toolbar;
  nativeFrame.interaction.request_sequence = nativeRequest.sequence;
  await native.render(nativeFrame); native.commit();
  assert.equal(native.el('map-chart').value, 'event-process');
  assert.match(native.el('event-details-title').textContent, /风浪事件 1/);
  native.dispose();
  await checkLandWind();
  await checkEventReport();
  await checkComparisonPoint();
  await checkOpeningGlobe();
  await checkHomeDisclosures();
  await checkFullscreenFixedRotation();
  await checkChartHover();
  console.log(JSON.stringify({ status: 'passed', checks: [
    'label_only_selected_event', 'peak_marker_priority', 'hover_number_and_whole_event_peaks', 'hover_highlight_and_leave_cleanup', 'multiple_event_deduplication',
    'two_explicit_click_actions', 'point_coordinates_and_frame_preserved', 'detail_event_and_chart_sync',
    'selected_event_reopen_without_request', 'loading_no_event_hits', 'stale_frame_and_version_actions_rejected',
    'hidden_outlines_keep_point_query', 'native_forecast_selector_action', 'popup_disposal',
    'land_wind_default_toggle_and_replay', 'wind_point_guard_preserves_event_wave_and_legacy_actions',
    'selected_event_report_committed_identity_and_request_lock', 'catalog_event_details_on_initial_frame',
    'comparison_click_uses_committed_view_and_server_marker', 'all_maps_open_with_responsive_globe_and_rotation',
    'compact_home_disclosures_and_event_count', 'fullscreen_rotation_keeps_committed_frame',
    'chart_hover_groups_samples_without_seeking', 'static_chart_hover',
  ] }));
}

async function checkOpeningGlobe() {
  for (const [width, enlarged] of [[1080, true], [880, false]]) {
    const h = createHarness();
    h.el('map').clientWidth = width;
    h.sandbox.window.matchMedia = () => ({ matches: true, addEventListener() {}, removeEventListener() {} });
    const frame = payload();
    await h.render(frame);
    h.map.emit('load');
    h.commit();
    assert.equal(h.map.lastJump.zoom, enlarged ? 1.72 : 1.25);
    assert.equal(h.map.lastJump.padding.top, enlarged ? 36 : 0);
    assert.equal(h.el('map').dataset.rotation, 'paused', 'reduced motion disables autoplay');
    h.el('map-reset').onclick();
    assert(h.map.lastBounds, 'reset still fits the data coverage');
    h.dispose();
  }
  const short = createHarness();
  short.sandbox.window.parent.innerHeight = 768;
  short.sandbox.window.frameElement = { getBoundingClientRect: () => ({ top: 68 }) };
  short.sandbox.window.matchMedia = () => ({ matches: true, addEventListener() {}, removeEventListener() {} });
  short.el('map-toolbar').offsetHeight = 111;
  short.el('map').clientWidth = 1080;
  short.el('map').clientHeight = 521;
  const frame = payload();
  await short.render(frame);
  short.map.emit('load');
  short.commit();
  assert.equal(short.el('map').style.height, '521px');
  assert.equal(short.map.lastJump.zoom, 1.72 + Math.log2(521 / 580));
  short.dispose();

  const wide = createHarness();
  wide.sandbox.window.parent.innerHeight = 950;
  wide.sandbox.window.matchMedia = short.sandbox.window.matchMedia;
  wide.el('map').clientWidth = 1230;
  wide.el('map').clientHeight = 715;
  await wide.render(frame);
  wide.map.emit('load');
  wide.commit();
  assert.equal(wide.el('map').style.height, '715px');
  const pose = wide.map.lastJump;
  assert(Math.abs(pose.zoom - (1.97 + Math.log2(715 / 580))) < 1e-10);
  assert.equal(pose.padding.top, 56);
  wide.map.getZoom = () => pose.zoom;
  wide.el('map-rotation').onclick();
  assert.equal(wide.el('map').dataset.rotation, 'running');
  assert.equal(wide.map.lastJump, pose, 'resuming the opening globe preserves its larger camera');
  for (const zoom of [pose.zoom - 1, pose.zoom + 1]) {
    wide.el('map-rotation').onclick();
    wide.map.getZoom = () => zoom;
    const before = wide.map.lastJump;
    wide.el('map-rotation').onclick();
    assert.notEqual(wide.map.lastJump, before, 'starting from a zoomed view restores the overview');
    assert.equal(wide.map.lastJump.zoom, pose.zoom);
    assert.equal(wide.map.lastJump.padding.top, pose.padding.top);
    assert.equal(wide.el('map').dataset.rotation, 'running');
  }
  wide.el('map-projection').onclick();
  assert.equal(wide.el('map-projection').textContent, '切换三维');
  wide.map.getZoom = () => pose.zoom;
  const before2D = wide.map.lastJump;
  wide.el('map-projection').onclick();
  assert.notEqual(wide.map.lastJump, before2D, 'a 2D view returns to the enlarged globe');
  assert.equal(wide.map.lastJump.zoom, pose.zoom);
  assert.equal(wide.el('map-projection').textContent, '切换二维');
  assert.equal(wide.el('map').dataset.rotation, 'paused');
  wide.el('map-rotation').onclick();
  assert.equal(wide.el('map').dataset.rotation, 'running');
  wide.dispose();

  for (const comparison of [false, true]) {
    const h = createHarness();
    h.el('map').clientWidth = 1230;
    h.el('map').clientHeight = 715;
    h.sandbox.sessionStorage.getItem = () => JSON.stringify({ globe: false, zoom: 6, offline: true });
    const frame = payload(0, 'e1');
    delete frame.toolbar;
    frame.comparison_mode = comparison;
    await h.render(frame);
    h.map.emit('load');
    h.commit();
    assert.equal(h.map.projection, 'globe', 'an old camera must not override the opening view');
    assert.equal(h.map.lastJump.zoom, pose.zoom);
    assert.equal(h.el('map').dataset.rotation, 'running');
    h.el('panel-rotation').onclick();
    assert.equal(h.el('map').dataset.rotation, 'paused');
    h.dispose();
  }
}

async function checkHomeDisclosures() {
  const h = createHarness();
  const frame = payload();
  frame.toolbar.status = '本轮全过程 146 个事件';
  frame.toolbar.association_note = '区域事件的台风资料不足';
  frame.toolbar.coverage = {
    window: { start_utc: times[0], end_utc: times[1] },
    bounds: frame.bounds,
    thresholds: [],
    details: '目录包含整个资料窗',
    version: 'v1',
  };
  await h.render(frame);
  h.map.emit('load');
  h.commit();
  assert.equal(h.el('toolbar-status').textContent, '本轮全过程 146 个事件');
  assert.match(h.el('map-coverage-text').textContent, /目录包含整个资料窗.*区域事件的台风资料不足/);
  assert(h.el('toolbar-notice').hidden);
  assert(!h.el('map-coverage').open);
  assert.equal(h.el('legend-details').open, false);
  assert.equal(h.el('wind-controls').open, false);
  h.el('legend-details').open = h.el('wind-controls').open = true;
  const carry = { ...frame, payload_identity: frame.payload_identity + ':carry', carry_note: '上一个选点超出当前资料覆盖范围。' };
  await h.render(carry);
  h.commit();
  assert.equal(h.el('legend-details').open, true);
  assert.equal(h.el('wind-controls').open, true);
  assert.equal(h.el('toolbar-status').textContent, '本轮全过程 146 个事件');
  assert.equal(h.el('toolbar-notice').textContent, carry.carry_note);
  h.dispose();

  const history = createHarness();
  const historyFrame = { ...payload(0, 'e1'), mode: 'history', compact_disclosures: true, status_note: '历史路径证据' };
  delete historyFrame.toolbar;
  await history.render(historyFrame);
  history.map.emit('load');
  history.commit();
  const panels = ['map-layer-panel', 'legend-details', 'wind-controls'];
  for (const id of panels) assert.equal(history.el(id).open, false);
  assert.match(history.sandbox.document.body.className, /\bmap-disclosures\b/);
  assert.doesNotMatch(history.sandbox.document.body.className, /\bmap-home\b/);
  assert.equal(history.el('status').parentElement, history.el('map-status-line'));
  assert.equal(history.el('map-status-line').hidden, false);
  assert.equal(history.el('status').textContent, '历史路径证据');

  history.el('legend-details').open = true;
  await history.render({ ...historyFrame, payload_identity: historyFrame.payload_identity + ':updated' });
  history.commit();
  assert.equal(history.el('legend-details').open, true);
  history.dispose();
}

async function checkFullscreenFixedRotation() {
  const h = createHarness();
  const document = h.sandbox.document;
  const presentation = h.el('map-presentation');
  const rotate = h.el('map-demo-rotate');
  presentation.clientHeight = 760;
  h.el('replay-controls').offsetLeft = 14;
  h.el('replay-controls').offsetWidth = 240;
  h.el('map-demo').focus = h.el('map-demo-exit').focus = () => {};
  presentation.requestFullscreen = async () => { document.fullscreenElement = presentation; };
  document.exitFullscreen = async () => {
    document.fullscreenElement = null;
    presentation.onfullscreenchange();
  };
  await h.render(payload());
  h.map.getPitch = () => 0;
  h.map.getVerticalFieldOfView = () => 37;
  h.map.emit('load');
  h.commit();
  h.el('replay-next').onclick();
  h.commit();
  const previousSeek = h.messages.at(-1);
  assert.equal(previousSeek.action, 'replay_seek');
  await h.el('map-demo').onclick();
  h.commit();
  assert.equal(h.el('replay-play').textContent, '暂停');
  assert.equal(rotate.textContent, '定帧旋转');

  h.sandbox.scheduled();
  assert.equal(h.el('map').dataset.pendingFrameIndex, '1');
  rotate.onclick();
  assert.equal(h.el('replay-play').textContent, '播放');
  h.commit();
  assert.equal(h.el('map').dataset.frameIndex, '0', 'the pending playback step is discarded');
  assert.equal(h.el('map').dataset.rotation, 'running');
  assert.equal(h.sandbox.scheduled, null);
  assert.equal(rotate.textContent, '暂停旋转');
  assert.equal(rotate.getAttribute('aria-pressed'), 'true');
  const lateFrame = payload(1);
  lateFrame.interaction.request_sequence = previousSeek.sequence;
  await h.render(lateFrame);
  h.commit();
  assert.equal(h.el('map').dataset.frameIndex, '0', 'an earlier seek acknowledgement cannot replace the fixed frame');
  assert.equal(h.el('map').dataset.rotation, 'running');

  rotate.onclick();
  assert.equal(h.el('map').dataset.rotation, 'paused');
  assert.equal(rotate.getAttribute('aria-pressed'), 'false');
  h.el('replay-next').onclick();
  h.commit();
  rotate.onclick();
  assert.equal(h.el('map').dataset.frameIndex, '1');
  assert.equal(h.el('map').dataset.rotation, 'running', 'rotation also works at the last frame');
  assert.equal(h.sandbox.scheduled, null);
  await h.el('map-demo-exit').onclick();
  assert.equal(h.el('map').dataset.frameIndex, '1');
  assert.equal(h.el('map').dataset.rotation, 'paused');
  h.dispose();
}

if (require.main === module) run().catch(error => { console.error(error); process.exitCode = 1; });
module.exports = { createHarness, payload, hit, descendants };
