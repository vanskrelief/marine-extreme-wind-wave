/* Exercise the expanded VIS replay in a real local Chrome browser. */
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');

const site = process.argv[2] || 'http://127.0.0.1:8511';
const integrated = process.argv.includes('--integrated');
const preview = path.resolve('outputs/member_C_expanded_vis_preview_v1');
const output = path.resolve(process.env.VIS_BROWSER_OUTPUT || preview);
const stepTwo = process.argv.includes('--step-two');
const stepFive = process.argv.includes('--step-five');
const benchmark = process.argv.includes('--benchmark-map');
const checkVectors = process.argv.includes('--check-vectors');
const stepSeven = process.argv.includes('--step-seven');
const northPacific = process.argv.includes('--north-pacific');
const southIndian = process.argv.includes('--south-indian');
const rectanglePacific = process.argv.includes('--pacific-rectangle') || southIndian;
const northeastPacific = process.argv.includes('--northeast-pacific') || rectanglePacific;
const southwestPacific = process.argv.includes('--southwest-pacific');
const historyOnly = process.argv.includes('--history-only');
const stepFour = process.argv.includes('--step-four');
const stepThree = stepFour || process.argv.includes('--step-three');
const stepOne = stepTwo || process.argv.includes('--step-one');
const baseline = stepOne || process.argv.includes('--step-zero');
const artifact = name => path.join(output, (integrated ? 'integrated_' : '') + name);
const chromePath = process.env.VIS_BROWSER_EXECUTABLE ||
    'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function until(label, action, timeout = 180000) {
    const end = performance.now() + timeout;
    let lastError;
    while (performance.now() < end) {
        try {
            const value = await action();
            if (value) return value;
        } catch (error) {
            lastError = error.message;
        }
        await sleep(150);
    }
    throw new Error(`Timed out waiting for ${label}${lastError ? ': ' + lastError : ''}`);
}

async function connect(url) {
    const ws = new WebSocket(url);
    await new Promise((resolve, reject) => {
        ws.addEventListener('open', resolve, { once: true });
        ws.addEventListener('error', reject, { once: true });
    });
    const pending = new Map();
    const exceptions = [];
    let id = 0;
    ws.addEventListener('message', event => {
        const message = JSON.parse(event.data);
        if (message.method === 'Runtime.exceptionThrown') {
            const detail = message.params.exceptionDetails;
            exceptions.push(detail.exception?.description || detail.text);
        }
        if (!pending.has(message.id)) return;
        const waiter = pending.get(message.id);
        pending.delete(message.id);
        clearTimeout(waiter.timer);
        if (message.error) waiter.reject(new Error(message.error.message));
        else waiter.resolve(message.result);
    });
    const call = (method, params = {}) => new Promise((resolve, reject) => {
        const current = ++id;
        const timer = setTimeout(() => {
            pending.delete(current);
            reject(new Error(`Chrome command timed out: ${method}`));
        }, 30000);
        pending.set(current, { resolve, reject, timer });
        ws.send(JSON.stringify({ id: current, method, params }));
    });
    return { call, exceptions, close: () => ws.close() };
}

async function main() {
    assert(!(baseline || stepThree) || integrated, 'Step-specific regression requires --integrated');
    assert(!(stepOne || stepThree) || output !== preview, 'Step regression requires a separate VIS_BROWSER_OUTPUT');
    await fs.mkdir(output, {recursive: true});
    const entry = JSON.parse(await fs.readFile(path.join(preview, 'preview_entry.json'), 'utf8'));
    assert(['physical_only', 'expanded_p95_event_analysis'].includes(entry.scope));
    const eventMode = entry.scope === 'expanded_p95_event_analysis';
    const profile = await fs.mkdtemp(path.join(os.tmpdir(), 'expanded-vis-chrome-'));
    const browser = spawn(chromePath, [
        '--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
        '--window-size=1440,1100', '--use-angle=swiftshader', '--enable-unsafe-swiftshader',
        '--disable-background-networking', '--no-first-run', '--no-default-browser-check', 'about:blank',
    ], { windowsHide: true, stdio: 'ignore' });
    let cdp;
    try {
        const port = await until('Chrome debugger', async () =>
            Number((await fs.readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0]));
        const target = await until('Chrome page', async () => {
            const targets = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
            return targets.find(row => row.type === 'page');
        });
        cdp = await connect(target.webSocketDebuggerUrl);
        const { call } = cdp;
        await call('Runtime.enable');
        if(process.argv.includes('--offline-tiles')){
            await call('Network.enable');
            await call('Network.setBlockedURLs',{urls:['https://*','http://server.arcgisonline.com/*']});
        }
        const version = await call('Browser.getVersion');
        const evaluate = async expression => {
            const result = await call('Runtime.evaluate', { expression, awaitPromise: true, returnByValue: true });
            if (result.exceptionDetails) throw new Error(result.exceptionDetails.exception?.description || result.exceptionDetails.text);
            return result.result.value;
        };
        const frame = source => evaluate(`document.querySelector('iframe')?.contentWindow.eval(${JSON.stringify(source)})`);
        const text = id => frame(`document.getElementById(${JSON.stringify(id)}).textContent`);
        const frameState = () => frame(`(() => {
            const map = document.getElementById('map');
            return {index: Number(map.dataset.frameIndex), instance: map.dataset.instanceId,
                millis: Number(map.dataset.frameMs), visible: map.querySelector('canvas')?.style.visibility !== 'hidden',
                time: document.getElementById('replay-time').textContent};
        })()`);
        const waitFrame = async index => {
            try {
                return await until(`frame ${index}`, async () => {
                    const state = await frameState();
                    return state?.visible && state.index === index && state.time ? state : null;
                });
            } catch (error) {
                console.error('Current map state', await frameState(), 'Status', await text('status'), cdp.exceptions);
                throw error;
            }
        };
        const button = id => frame(`document.getElementById(${JSON.stringify(id)}).click()`);
        const playbackReady = () => until('playback data ready',()=>frame(`document.getElementById('map').dataset.replayReady==='true'`));
        const seek = async index => {
            await playbackReady();
            return frame(`(() => {
            const input = document.getElementById('replay-range');
            input.value = ${index};
            input.dispatchEvent(new Event('change', {bubbles:true}));
            })()`);
        };
        const clickMap = async (longitude, latitude, center) => {
            await evaluate(`document.querySelector('iframe').scrollIntoView({block:'start'})`);
            await frame(`activeMap.setProjection({type:'mercator'});activeMap.jumpTo({center:${JSON.stringify(center)},zoom:5,padding:{top:0,bottom:0,left:0,right:0}});void 0;`);
            const [x, y] = await evaluate(`(() => {
                const panel = document.querySelector('iframe');
                const {x,y} = panel.contentWindow.eval('activeMap.project([${longitude},${latitude}])');
                const bounds = panel.getBoundingClientRect();
                const canvas = panel.contentDocument.getElementById('map').getBoundingClientRect();
                return [x+bounds.left+canvas.left,y+bounds.top+canvas.top];
            })()`);
            for (const type of ['mousePressed', 'mouseReleased']) {
                await call('Input.dispatchMouseEvent', { type, x, y, button: 'left', clickCount: 1 });
            }
        };

        await call('Page.navigate', { url: site });
        const land = async () => frame(`(() => {
            if (!activeMap?.getLayer('world-land')) return null;
            return activeMap.getSource('world-land').getData().then(data => data.features.length);
        })()`);
        const clickLabel = label => until(label, () => evaluate(`(() => {
            const node = [...document.querySelectorAll('label,[role="option"]')]
                .find(el => el.textContent.trim() === ${JSON.stringify(label)});
            if (!node) return false;
            node.click();
            return true;
        })()`));
        const screenshot = async name => {
            const result = await call('Page.captureScreenshot', {format: 'png'});
            await fs.writeFile(artifact(name), Buffer.from(result.data, 'base64'));
        };
        const downloadZip = async (label, localName) => {
            const directory = await fs.mkdtemp(path.join(profile, 'download-'));
            await call('Browser.setDownloadBehavior', {behavior: 'allow', downloadPath: directory});
            let nextClick = 0;
            const name = await until(label + ' ZIP', async () => {
                const files = await fs.readdir(directory);
                if (!files.length && performance.now() >= nextClick) {
                    const clicked = await evaluate(`(() => {
                        const documentInMap = document.querySelector('iframe')?.contentDocument;
                        const candidates = [...document.querySelectorAll('button'),
                            ...documentInMap?.querySelectorAll('a[download]') || []];
                        const button = candidates.find(el => !el.closest('[hidden]') && el.textContent.includes(${JSON.stringify(label)}));
                        if (!button || button.disabled) return false;
                        button.click();
                        return true;
                    })()`);
                    if (clicked) nextClick = performance.now() + 4000;
                }
                return files.find(file => file.endsWith('.zip'));
            });
            await fs.copyFile(path.join(directory, name), artifact(localName));
            return path.basename(artifact(localName));
        };
        const choose = async (key, option, filter = '') => {
            const options = Array.isArray(option) ? option : [option];
            let filtered = false;
            await until(option, async () => {
                const state = await evaluate(`(() => {
                const items = [...document.querySelectorAll('[role="option"]')];
                const match = items.find(el => ${JSON.stringify(options)}.includes(el.textContent.trim()));
                if (match) {
                    match.click();
                    return {chosen:true};
                }
                if (items.length) return {opened:true};
                const select = document.querySelector('.st-key-${key} [role="combobox"]');
                if (!select) return null;
                select.scrollIntoView({block:'center'});
                const box = select.getBoundingClientRect();
                return box.height && box.width ? {x:box.left + box.width / 2,y:box.top + box.height / 2} : null;
                })()`);
                if (state?.chosen) return true;
                if (state?.opened && filter && !filtered) {
                    await call('Input.insertText', {text:filter});
                    filtered = true;
                } else if (state && !state.opened) {
                    const {x, y} = state;
                    for (const type of ['mousePressed', 'mouseReleased']) {
                        await call('Input.dispatchMouseEvent', {type, x, y, button:'left', clickCount:1});
                    }
                }
                return false;
            });
        };
        const historyTab = label => evaluate(
            `[...document.querySelectorAll('[role="tab"]')].find(el => el.textContent === ${JSON.stringify(label)}).click()`);
        const changeChart = name => frame(`(() => {
            const picker=document.getElementById('map-chart');
            picker.value=${JSON.stringify(name)};
            picker.dispatchEvent(new Event('change'));
        })()`);
        const selectMapOption = async (id, value) => {
            const ref = 'document.getElementById(' + JSON.stringify(id) + ')';
            const option = JSON.stringify(value);
            await until(id + ' option ' + value, () => frame(`(() => {
                const picker = ${ref};
                if (!picker || picker.disabled || ![...picker.options].some(row => row.value === ${option})) return false;
                if (picker.value !== ${option}) {
                    picker.value = ${option};
                    picker.dispatchEvent(new Event('change'));
                }
                return true;
            })()`));
            await until(id + ' selection ' + value, () => frame(`
                ${ref}?.value === ${option} && !${ref}.disabled`));
        };
        if (benchmark) {
            const stats = {};
            const measure = async (name, action) => {
                const start = performance.now();
                await action();
                (stats[name] ||= []).push(Math.round(performance.now()-start));
            };
            const ready = (title, frameIndex) => until(title, async () => {
                const map = await frameState();
                return map?.visible && map.index===frameIndex && (await text('title')).includes(title) &&
                    await frame(`!document.getElementById('map-dataset').disabled && !!activeMap?.getLayer('world-land')`);
            });
            const change = (id, value) => frame(`(() => {
                const element=document.getElementById(${JSON.stringify(id)});
                element.value=${JSON.stringify(value)};
                element.dispatchEvent(new Event('change'));
            })()`);
            const parts = () => frame(`JSON.parse(document.getElementById('map').dataset.timing || '{}')`);
            await ready('扩域预报',0);
            await measure('first_map',async()=>{
                await change('map-dataset','2026102906');
                await ready('2026102906',0);
            });
            await measure('playback_ready_after_map',()=>until('playback data ready',async()=>{
                const status=await text('status');
                if(status.includes('无法解码'))throw Error(status);
                return frame(`document.getElementById('map').dataset.replayReady!=='false'`);
            },15000));
            const first = await parts();
            await frame(`activeMap.jumpTo({center:[178,30],zoom:5,padding:{top:0,bottom:0,left:0,right:0}});void 0`);
            const select = async (lon,lat) => {
                await frame(`(() => {
                    const point=new maplibregl.LngLat(${lon},${lat});
                    activeMap.fire('click',{lngLat:point,point:activeMap.project(point),originalEvent:new MouseEvent('click')});
                })()`);
                await until('point accepted',async()=> (await text('point-heading')).includes(lat+'°N, '+lon+'°E'));
            };
            await measure('first_point',()=>select(180,30));
            const point = await parts();
            for (const i of [1,6,12,21,22,4,0]) await measure('frame',async()=>{await seek(i);await waitFrame(i);});
            const event = '2835325e66e2f1edaad2bbf40e5baeea1c1300efa3beb64f4a9099c0ef20b051';
            const eventParts = [];
            for (const id of [event,'',event,'']) {
                await measure('event', async()=>{
                    await change('map-event',id);
                    await until('event ready',()=>frame(`document.getElementById('map-event').value===${JSON.stringify(id)} && !document.getElementById('map-event').disabled && document.querySelector('#map canvas').style.visibility!=='hidden'`));
                });
                eventParts.push(await parts());
            }
            await measure('cached_point',()=>select(179.5,30));
            await measure('cached_point',()=>select(180,30));
            let vectors;
            if(checkVectors){
                const source=()=>frame(`activeMap.getSource('wind_vectors').getData().then(data=>data.features)`);
                await frame(`activeMap.jumpTo({center:[140,30],zoom:3,bearing:0});void 0`);
                await sleep(350);
                const overview=(await source()).length;
                await change('map-field','有效波高');
                await ready('有效波高',0);
                await frame(`activeMap.jumpTo({center:[151,16],zoom:6.7,bearing:-25});void 0`);
                const local=await until('native grid arrows',async()=>{
                    const features=await source();
                    return features.some(item=>item.geometry.coordinates.some(value=>Math.abs(value%1)===.5))?features:null;
                });
                assert(local.length>overview);
                assert(local.every(item=>item.properties.speed>0&&Number.isFinite(item.properties.to_deg)));
                const details=await frame(`({bearing:activeMap.getBearing(),rotation:activeMap.getLayoutProperty('wind-arrows','icon-rotation-alignment'),
                    overlap:activeMap.getLayoutProperty('wind-arrows','icon-allow-overlap'),length:activeMap.getLayoutProperty('wind-arrows','icon-size')})`);
                assert.equal(details.bearing,-25);
                assert.equal(details.rotation,'map');
                assert.equal(details.overlap,false);
                assert.equal(details.length.at(-2),30);
                assert.match(await text('wind-legend'),/10 m 风的去向/);
                await evaluate(`document.querySelector('iframe').contentDocument.getElementById('map').scrollIntoView()`);
                await sleep(550);
                await screenshot('wind_on_wave_rotated.png');
                vectors={overview,local:local.length,details};
            }
            assert.deepEqual(cdp.exceptions,[]);
            const result={browser:version.product,stats,first,point,eventParts,vectors};
            console.log(JSON.stringify(result));
            return;
        }
        if (northPacific || northeastPacific) {
            assert(integrated);
            const dataset = async (search, id) => {
                await until('map catalog', () => frame(`(() => {
                    const picker=document.getElementById('map-dataset');
                    const map=document.getElementById('map');
                    document.getElementById('map-dataset-search').value='';
                    document.getElementById('map-dataset-search').dispatchEvent(new Event('input'));
                    return Array.from(picker.options).some(o=>o.value===${JSON.stringify(id)}) &&
                        !picker.disabled && map.dataset.replayReady==='true' && Boolean(map.dataset.validTime);
                })()`));
                await frame(`(() => {
                    const search = document.getElementById('map-dataset-search');
                    search.value=${JSON.stringify(search)};
                    search.dispatchEvent(new Event('input'));
                    const select = document.getElementById('map-dataset');
                    select.value=${JSON.stringify(id)};
                    select.dispatchEvent(new Event('change'));
                })()`);
                await until(id, () => frame(`(() => {
                    const map=document.getElementById('map'), picker=document.getElementById('map-dataset');
                    return picker.value===${JSON.stringify(id)} && !picker.disabled &&
                        map.dataset.replayReady==='true' && map.querySelector('canvas')?.style.visibility!=='hidden';
                })()`), 90000).catch(async error => {
                    console.error(await frameState(), await text('toolbar-status'), cdp.exceptions,
                        await evaluate(`document.querySelector('[data-testid="stException"]')?.textContent`));
                    throw error;
                });
            };
            const point = async (longitude, latitude = 17) => {
                await frame(`(() => {
                    const clicked = new maplibregl.LngLat(${longitude}, ${latitude});
                    activeMap.fire('click',{lngLat:clicked,point:activeMap.project(clicked),originalEvent:new MouseEvent('click')});
                })()`);
                const normalized = (longitude + 360) % 360;
                return until('point '+longitude, async () => {
                    const heading = await text('point-heading');
                    return heading?.includes(`${normalized}°E`) && (await text('point-now')).includes('Hs ')?heading:null;
                });
            };
            if (northeastPacific) {
                await dataset('Olaf', 'OLAF2015');
            } else {
                await dataset('Huko', 'HUKO200224');
            }
            const historyBounds = await text('map-coverage-text');
            assert(historyBounds.includes(northeastPacific ? '280' : '220') && historyBounds.includes('10 月 P95'));
            const historyFrame = northeastPacific ? 50 : 64;
            await seek(historyFrame);
            assert((await waitFrame(historyFrame)).time.startsWith(northeastPacific ? '2015-10-20T06:00:00Z' : '2002-11-01T00:00:00Z'));
            const track = await frame(`activeMap.getSource('track').getData().then(data=>data.features)`);
            if (northeastPacific) {
                const lineLongitudes = track.filter(f=>f.geometry.type==='LineString')
                    .flatMap(f=>f.geometry.coordinates.map(([lon])=>lon));
                assert(lineLongitudes.some(lon=>lon < -140) && lineLongitudes.some(lon=>lon > -140));
            } else {
                assert(track.some(f=>f.geometry.type==='MultiLineString'));
                assert(historyBounds.includes('11 月 P95'));
            }
            const historyPoints = northeastPacific
                ? [await point(-140.5, 10), await point(-139.5, 10)]
                : [await point(179.5), await point(-170)];
            const historyExport = await downloadZip('下载所选点资料包', northeastPacific ? 'olaf_east_point.zip' : 'huko_east_point.zip');
            if (historyOnly) {
                assert.deepEqual(cdp.exceptions, []);
                console.log(JSON.stringify({status:'passed', browser:version.product, historyBounds, historyPoints, historyExport}));
                return;
            }
            await dataset('2026102906', '2026102906@automatic');
            const forecastBounds = await text('map-coverage-text');
            assert(northeastPacific ? forecastBounds.includes('280') : /220|280/.test(forecastBounds));
            await seek(22);
            assert((await waitFrame(22)).time.includes('有效 2026-11-01T00:00:00Z'));
            const forecastPoint = northeastPacific ? await point(-120) : await point(-170);
            const forecastExport = await downloadZip('下载所选点资料包', 'forecast_east_point.zip');
            let southPoint, southExport, uncoveredStatus;
            if (rectanglePacific) {
                assert(forecastBounds.includes('60°S'));
                const middle = await point(southIndian ? 99.5 : 190, -30);
                assert(middle.includes('30°S'));
                southPoint = await point(southIndian ? 60 : 250, -30);
                assert(southPoint.includes('30°S'));
                southExport = await downloadZip('下载所选点资料包', southIndian ? 'forecast_indian_point.zip' : 'forecast_rectangle_south_point.zip');
                await point(southIndian ? 100 : 280, -30);
                await frame(`(() => {
                    const clicked=new maplibregl.LngLat(${southIndian ? 60 : -79},${southIndian ? 30 : -30});
                    activeMap.fire('click',{lngLat:clicked,point:activeMap.project(clicked),originalEvent:new MouseEvent('click')});
                })()`);
                uncoveredStatus = await until('rectangle outside selection rejected', async()=>{
                    const status=await text('status');return status.includes('超出资料覆盖范围')?status:null;
                });
                assert((await text('point-heading')).includes(southIndian ? '100°E' : '280°E'));
            }
            if (southwestPacific) {
                assert(forecastBounds.includes('60°S') && forecastBounds.includes('西南太平洋'));
                southPoint = await point(170, -15);
                assert(southPoint.includes('15°S'));
                southExport = await downloadZip('下载所选点资料包', 'forecast_south_point.zip');
                await frame(`(() => {
                    const clicked=new maplibregl.LngLat(220,-15);
                    activeMap.fire('click',{lngLat:clicked,point:activeMap.project(clicked),originalEvent:new MouseEvent('click')});
                })()`);
                uncoveredStatus = await until('uncovered selection rejected', async()=>{
                    const status=await text('status');return status.includes('超出资料覆盖范围')?status:null;
                });
                assert((await text('point-heading')).includes('15°S'));
            }
            if (southIndian) {
                await dataset('Anais', 'ANAIS2012');
                await seek(32); await waitFrame(32);
                await point(60,-12);
                await downloadZip('下载所选点资料包','anais_point.zip');
            }
            assert.deepEqual(cdp.exceptions, []);
            const result = {status:'passed', browser:version.product, historyBounds, forecastBounds,
                historyPoints, forecastPoint, historyExport, forecastExport, southPoint, southExport, uncoveredStatus};
            const validationName = southIndian ? 'south_indian_validation.json' : rectanglePacific ? 'pacific_rectangle_validation.json' : southwestPacific ? 'southwest_pacific_validation.json' : northeastPacific ? 'northeast_pacific_validation.json' : 'north_pacific_validation.json';
            await fs.writeFile(artifact(validationName), JSON.stringify(result, null, 2)+'\n');
            console.log(JSON.stringify(result));
            return;
        }
        if (stepSeven) {
            const control = (id, value) => frame(`(() => {
                const widget=document.getElementById(${JSON.stringify(id)});
                widget.value=${JSON.stringify(value)};
                widget.dispatchEvent(new Event(widget.type==='search'?'input':'change'));
            })()`);
            const ready = id => until(id,()=>frame(`(() => {
                const map=document.getElementById('map'), picker=document.getElementById('map-dataset');
                return picker.value===${JSON.stringify(id)}&&!picker.disabled&&map.dataset.replayReady==='true' &&
                    map.querySelector('canvas')?.style.visibility!=='hidden';
            })()`));
            await until('history group',()=>frame(`document.querySelector('optgroup[label="历史台风案例"]')?.children.length===10`));
            const history = await frame(`Array.from(document.querySelector('optgroup[label="历史台风案例"]').children,
                option=>({id:option.value,name:option.textContent.split('（')[0]}))`);
            const rows=[];
            for(const item of history){
                await control('map-dataset-search',item.name);
                await until('search '+item.name,()=>frame(`Array.from(document.getElementById('map-dataset').options).some(o=>o.value===${JSON.stringify(item.id)})`));
                await control('map-dataset',item.id);
                await ready(item.id);
                const metadata=await text('map-coverage-text');
                assert(metadata.includes('P95')&&metadata.includes('20–34°N')&&metadata.includes('路径'),metadata);
                await button('replay-play');
                await until('history playback advances',async()=>{
                    const map=await frameState();
                    return map.visible&&map.index>0;
                });
                await button('replay-play');
                await frame(`(() => {
                    const point=new maplibregl.LngLat(125,27);
                    activeMap.fire('click',{lngLat:point,point:activeMap.project(point),originalEvent:new MouseEvent('click')});
                })()`);
                const point=await until('point '+item.name,async()=> (await text('point-now')).includes('Hs ')?await text('point-now'):null);
                rows.push({...item,metadata,point});
                console.log('Historical window passed',item.id);
            }
            await control('map-dataset-search','GONI');
            await control('map-dataset','GONI202019');
            await ready('GONI202019');
            const expanded=await text('map-coverage-text');
            assert(expanded.includes('0–60°N')&&expanded.includes('10 月 P95')&&expanded.includes('11 月 P95'));
            await seek(32);await waitFrame(32);
            assert((await text('replay-time')).startsWith('2020-11-01T00:00:00Z'));
            const entry = JSON.parse(await fs.readFile(path.resolve('outputs/expanded_map_step7/latest.json'),'utf8'));
            const evidence = JSON.parse(await fs.readFile(path.join(path.dirname(entry.history.manifest_path),'contexts',entry.history.context_id,'validation.json'),'utf8'));
            await control('map-storm-search','天鹅');
            assert.equal(await frame(`document.getElementById('map-event').options.length`), evidence.goni_supported_events.length+1);
            await control('map-event',evidence.goni_supported_events[0]);
            await until('historical association result',async()=> (await text('map-coverage-text')).includes('支持一个已提供的候选台风：202019'));
            await evaluate(`document.querySelector('[data-testid="stMain"]').scrollTo(0,0)`);
            await screenshot('goni_association.png');
            await control('map-dataset-search','2026102906');
            await control('map-dataset','2026102906');
            await ready('2026102906');
            const strict = await text('map-coverage-text');
            assert(strict.includes('严格业务模式')&&strict.includes('关联未知'));
            assert(await frame(`document.getElementById('map-storm-filter').hidden`));
            await control('map-association-mode','retrospective_issued_as_of');
            const retrospective = await until('retrospective mode',async()=>{
                const status=await text('map-coverage-text');
                return status.includes('事后按发布时间回看')&&status.includes('IN-FA 202631')?status:null;
            });
            await control('map-event','2835325e66e2f1edaad2bbf40e5baeea1c1300efa3beb64f4a9099c0ef20b051');
            const unknown=await until('candidate still unknown with short coverage',async()=>{
                const status=await text('map-coverage-text');
                return status.includes('IN-FA 202631')&&status.includes('关联未知')?status:null;
            });
            const track=await frame(`activeMap.getSource('track').getData().then(data=>data.features.filter(f=>f.geometry.type==='Point'))`);
            assert.equal(track.length,4);
            assert(track.every(f=>f.properties.storm_id==='202631'));
            assert.deepEqual(cdp.exceptions,[]);
            const result={status:'passed',browser:version.product,site,publication:entry,history:rows,expanded,strict,retrospective,unknown,
                operational_fixes:track.map(f=>f.properties.valid_time_utc)};
            await fs.writeFile(artifact('typhoon_validation.json'),JSON.stringify(result,null,2)+'\n');
            return;
        }
        if (stepFive) {
            assert(integrated, 'Step 5 checks the formal application');
            const peakMarker = () => frame(`(() => {
                const marker=document.querySelector('.peak-pin');
                const map=document.getElementById('map');
                if(!marker?.title.endsWith(map.dataset.validTime))return null;
                return {title:marker.title,utc:map.dataset.validTime,index:Number(map.dataset.frameIndex),
                    marker:[Number(marker.dataset.longitude),Number(marker.dataset.latitude)]};
            })()`);
            const scrollTo = id => evaluate(`document.querySelector('iframe').contentDocument.getElementById(${JSON.stringify(id)}).scrollIntoView()`);
            const jumpPeak = async (container, variable, prefix) => {
                const selector=`#${container} button[aria-label*="${variable}"]`;
                await frame(`document.querySelector(${JSON.stringify(selector)}).click()`);
                return until(prefix+' '+variable,async()=>{
                    const marker=await peakMarker();
                    return marker?.title.startsWith(prefix)&&(await frameState()).visible?marker:null;
                });
            };
            const clickChart = async (id, index, total) => {
                await scrollTo(id);
                const [x,y] = await evaluate(`(() => {
                    const iframe=document.querySelector('iframe');
                    const svg=iframe.contentDocument.getElementById(${JSON.stringify(id)});
                    const bounds=iframe.getBoundingClientRect();
                    const point=new iframe.contentWindow.DOMPoint(${34+592*(index+.5)/total},45).matrixTransform(svg.getScreenCTM());
                    return [point.x+bounds.left,point.y+bounds.top];
                })()`);
                for(const type of ['mousePressed','mouseReleased'])await call('Input.dispatchMouseEvent',{type,x,y,button:'left',clickCount:1});
            };
            const pointPath = async (name, lon, lat, caseText) => {
                await until('ready '+caseText, async () => (await text('title')).includes(caseText) &&
                    await frame(`document.getElementById('map').dataset.replayReady!=='false'`) && await frameState());
                await waitFrame(0);
                console.log('Step 5 start:',name);
                await button('replay-play');
                const played = await until('playback advances', async () => {
                    const state=await frameState();
                    return state.visible&&state.index>0?state:null;
                });
                await button('replay-play');
                await waitFrame(played.index);
                await clickMap(lon,lat,[lon,lat]);
                const picked = await until('point and exact readout',async()=>{
                    const value=await text('point-now');
                    return /风速 \d/.test(value)&&/Hs \d/.test(value)?value:null;
                });
                assert.equal((await frameState()).index,played.index);
                const coordinates=await text('point-coordinates');
                assert(coordinates.includes('点击坐标')&&coordinates.includes('实际取值格点'),coordinates);
                const chartInfo=await frame(`(() => ({
                    panel: !document.getElementById('point-panel').hidden,
                    p95: ['point-wind','point-wave'].map(id=>document.getElementById(id).querySelector('path[stroke-dasharray]').getAttribute('d')),
                    total: document.querySelectorAll('#point-states rect').length,
                    dual: getComputedStyle(document.getElementById('point-curves')).gridTemplateColumns.split(' ').length
                }))()`);
                assert(chartInfo.panel&&chartInfo.dual===2&&chartInfo.p95.every(Boolean));
                await frame(`(() => {
                    const select=document.getElementById('point-view');
                    select.value='wave';select.dispatchEvent(new Event('change'));
                })()`);
                assert(await frame(`document.getElementById('point-wind-curve').hidden&&!document.getElementById('point-wave-curve').hidden`));
                await clickChart('point-wave',4,chartInfo.total);
                await waitFrame(4);
                await frame(`(() => {
                    const select=document.getElementById('point-view');
                    select.value='both';select.dispatchEvent(new Event('change'));
                })()`);
                await button('replay-play');
                await until('point cursor follows replay',async()=>{
                    const state=await frameState();
                    return state.visible&&state.index>4&&(await text('point-now')).startsWith(await frame(`document.getElementById('map').dataset.validTime`));
                });
                await frame(`document.querySelector('#point-peaks button[aria-label*="有效波高"]').click()`);
                const peak=await until('wave peak pin and matching UTC',async()=>{
                    const value=await frame(`(() => {
                        const marker=document.querySelector('.peak-pin');
                        const utc=document.getElementById('map').dataset.validTime;
                        const cursor=['point-wind','point-wave','point-states'].map(id=>document.getElementById(id).lastElementChild.getAttribute('x1'));
                        if(!marker?.title.endsWith(utc)||!document.getElementById('point-now').textContent.startsWith(utc)||!cursor.every(x=>x===cursor[0]))return null;
                        return {title:marker.title,utc,index:Number(document.getElementById('map').dataset.frameIndex),
                            reading:document.getElementById('point-now').textContent,
                            marker:[Number(marker.dataset.longitude),Number(marker.dataset.latitude)]};
                    })()`);
                    return value;
                });
                assert.equal(await text('replay-play'),'播放');
                assert.equal(await text('point-coordinates'),coordinates);
                await scrollTo('point-panel');
                await screenshot(name+'_point.png');
                const download=await downloadZip('下载所选点资料包',name+'_point.zip');
                await changeChart('');
                assert(await frame(`document.getElementById('point-download').closest('[hidden]')!==null`));
                const region=await downloadZip('下载资料覆盖区过程',name+'_region.zip');
                return {picked,coordinates,peak,download,region,chart_samples:chartInfo.total};
            };
            await clickLabel('风浪事件地图');
            const live=await pointPath('normal',152,16,'风速空间回放');
            await selectMapOption('map-dataset','2026102906');
            const fixed=await pointPath('fixed',152,16,'2026102906');
            const eventId='2835325e66e2f1edaad2bbf40e5baeea1c1300efa3beb64f4a9099c0ef20b051';
            await selectMapOption('map-event',eventId);
            await until('event chart availability',()=>frame(`!document.getElementById('map-chart').options[1].disabled`));
            await changeChart('event-process');
            const caseFolder = path.join(path.dirname(entry.manifest_path),'contexts','expanded-forecast-2026102906');
            const series = JSON.parse(await fs.readFile(path.join(caseFolder,'event_series.json'),'utf8'));
            const largest=series[eventId].filter(row=>row.area_km2!==null).reduce((a,b)=>a.area_km2>=b.area_km2?a:b);
            await frame(`Array.from(document.querySelectorAll('#event-peaks button')).find(b=>b.textContent===${JSON.stringify(largest.valid_time_utc)}).click()`);
            await waitFrame(largest.frame_index);
            assert((await text('event-now')).includes(largest.area_km2.toFixed(2)+' km²'));
            fixed.areaPeak=largest;
            await frame(`document.querySelector('#event-peaks button[aria-label*="有效波高"]').click()`);
            fixed.eventPeak=await until('selected event peak location',async()=>{
                const marker=await peakMarker();
                return marker?.title.startsWith('所选事件峰值')?marker:null;
            });
            fixed.event=await downloadZip('下载所选事件与区域过程','fixed_event.zip');
            fixed.eventWindPeak=await jumpPeak('event-peaks','风速','所选事件峰值');
            await changeChart('');
            fixed.regionPeak=await jumpPeak('region-peaks','有效波高','资料覆盖区峰值');
            fixed.regionWindPeak=await jumpPeak('region-peaks','风速','资料覆盖区峰值');
            await changeChart('point-panel');
            fixed.pointWindPeak=await jumpPeak('point-peaks','风速','该点峰值');
            await clickLabel('风浪事件地图');
            await until('map toolbar',()=>frame(`!document.getElementById('map-toolbar').hidden &&
                !!activeMap?.getLayer('world-land') && !document.getElementById('map-dataset').disabled &&
                document.getElementById('map').dataset.replayReady==='true'`));
            await frame(`(() => {
                const picker=document.getElementById('map-dataset');
                picker.value='MUIFA202212';picker.dispatchEvent(new Event('change'));
            })()`);
            const history=await pointPath('muifa',125,27,'梅花（2022）');
            await frame(`document.querySelector('#region-peaks button[aria-label*="有效波高"]').click()`);
            history.regionPeak=await until('coverage region peak location',async()=>{
                const marker=await peakMarker();
                return marker?.title.startsWith('资料覆盖区峰值')?marker:null;
            });
            await clickMap(118,34,[118,34]);
            history.coast=await until('history coastal wind without wave',async()=>{
                const row=await text('point-now');
                return /风速 \d/.test(row)&&row.includes('Hs 缺测')?row:null;
            });
            const coast=await text('point-coordinates');
            await clickMap(134,27,[134,27]);
            await until('historical coverage rejection',async()=> (await text('status')).includes('超出资料覆盖范围'));
            assert.equal(await text('point-coordinates'),coast);
            assert.deepEqual(cdp.exceptions,[]);
            const report={status:'passed',site,browser:version.product,live,fixed,history};
            await fs.writeFile(artifact('map_linkage_validation.json'),JSON.stringify(report,null,2)+'\n');
            console.log(JSON.stringify(report,null,2));
            return;
        }
        if (stepThree) {
            const styleEvidence = {};
            const paint = () => frame(`activeMap.getPaintProperty('field','fill-color')`);
            const saturation = stepFour ? JSON.parse(await fs.readFile(path.join(output,'saturation.json'),'utf8')) : null;
            const assertPalette = async field => {
                const scale = saturation.palette[field];
                assert.deepEqual(await paint(), scale.mode === 'step' ?
                    ['step',['get','value'],scale.stops[0][1],...scale.stops.slice(1,-1).flat()] :
                    ['interpolate',['linear'],['get','value'],...scale.stops.flat()]);
                assert((await text('legend-title')).endsWith(' · '+scale.unit));
                assert.match(await text('scale-limit'), new RegExp('超过 '+scale.stops.at(-1)[0]));
                assert.notEqual(await frame(`getComputedStyle(document.getElementById('gradient')).backgroundImage`),'none');
                const ticks = await frame(`[...document.querySelectorAll('#scale-ticks span')].map(mark => mark.textContent)`);
                assert.deepEqual(ticks, scale.ticks.map((value, index) =>
                    String(value) + (scale.markOverflow && index === scale.ticks.length - 1 ? '+' : '')));
            };
            const control = (id, value) => frame(`(() => {
                const element = document.getElementById(${JSON.stringify(id)});
                if (element.disabled) throw new Error('Map control is still loading');
                element.value = ${JSON.stringify(value)};
                element.dispatchEvent(new Event('change', {bubbles:true}));
            })()`);
            const selectDataset = query => frame(`(() => {
                const search = document.getElementById('map-dataset-search');
                search.value = ${JSON.stringify(query)};
                search.dispatchEvent(new Event('input',{bubbles:true}));
                const result = [...document.getElementById('map-dataset').options].filter(item => item.value);
                if (result.length !== 1) throw new Error('Expected one result for ' + search.value);
                search.dispatchEvent(new KeyboardEvent('keydown', {key:'Enter',bubbles:true,cancelable:true}));
                return [result[0].value,document.getElementById('replay-play').textContent];
            })()`);
            const ready = name => until(name, async () => {
                const state = await frameState();
                const title = await text('title');
                const available = await frame(`!document.getElementById('map-dataset').disabled && document.getElementById('map').dataset.replayReady==='true' &&
                    !document.getElementById('map-toolbar').hidden && !!activeMap?.getLayer('world-land')`);
                return available && state?.visible && state.time && title.includes(name) ? state : null;
            });
            const cold = await ready('扩域预报');
            const defaultChoice = await frame(`document.getElementById('map-dataset').value`);
            assert.match(defaultChoice, /^\d{10}@automatic$/);
            assert.match(cold.time, /起报 .*有效 .*\+0 h/);
            assert.equal(await text('replay-play'), '播放');
            assert.equal(await frame(`document.getElementById('map').dataset.basemap`), 'local');
            if(process.argv.includes('--offline-tiles')){
                await button('basemap');
                await until('blocked satellite falls back to local coastline',()=>frame(`document.getElementById('map').dataset.basemap==='local'`));
                assert(await land()>100);
            }
            if(stepFour) await assertPalette('风速');
            await evaluate(`[...document.querySelectorAll('button')].find(el => el.textContent.trim() === "Don't show again")?.click()`);
            await screenshot('map_home.png');
            await clickMap(179.94, 30, [178, 30]);
            try {
                await until('initial east point', async () => (await text('point-heading')).includes('30°N, 180°E'), 20000);
            } catch (error) {
                console.error('Point selection', await text('status'), await frame('activeProtocol.latest'),
                    await evaluate(`document.body.innerText.slice(-800)`));
                throw error;
            }
            assert.deepEqual(await selectDataset('梅花'), ['MUIFA202212','播放']);
            const muifa = await ready('梅花');
            assert.notEqual(muifa.instance, cold.instance);
            assert.match(muifa.time, /2022-09-09T00:00:00Z/);
            assert.match(await text('toolbar-notice'), /上一个选点超出当前资料覆盖范围/);
            assert(await frame(`document.getElementById('point-panel').hidden`));
            await button('replay-play');
            const played = await until('Muifa plays', async () => {
                const state = await frameState();
                return state?.visible && state.index >= 2 ? state : null;
            });
            await button('replay-play');
            const paused = await frameState();
            await sleep(1350);
            assert.equal((await frameState()).index, paused.index);
            await clickMap(125, 27, [125, 27]);
            const point = await until('Muifa point selected', async () => {
                const heading = await text('point-heading');
                return heading.includes('27°N, 125°E') ? heading : null;
            });
            const camera = () => frame(`[...activeMap.getCenter().toArray(),activeMap.getZoom(),activeMap.getBearing()]`);
            const view = await camera();
            await control('map-field','有效波高');
            const wave = await ready('梅花（2022） · 有效波高');
            assert.equal(wave.instance, muifa.instance);
            assert.equal(wave.index, paused.index);
            assert.deepEqual(await camera(), view);
            assert.equal(await text('point-heading'), point);
            await control('map-chart','point-panel');
            assert.equal((await frameState()).instance, muifa.instance);
            assert.deepEqual(await camera(), view);
            await control('map-chart','');
            await seek(28);
            await waitFrame(28);
            const muifaEvent = 'WWF-2022-3f5471122408f673';
            await control('map-event',muifaEvent);
            await until('Muifa selected event curve', async () => (await text('event-peaks')).includes(muifaEvent) &&
                (await text('event-now')).includes('2022-09-12T12:00:00Z · 本时刻有该事件成员'));
            assert.equal((await frameState()).instance, muifa.instance);
            assert.equal((await frameState()).index, 28);
            assert.equal(await text('point-heading'), point);
            await button('map-locate-event');
            if(stepFour){
                await assertPalette('有效波高');
                await frame(`(() => {
                    const box=document.getElementById('cumulative-toggle');
                    box.checked=true; box.dispatchEvent(new Event('change'));
                })()`);
                const symbols=await text('legend-symbols');
                for(const word of ['所选事件','累计覆盖','物理量缺测','所选格点','风速峰值','Hs 峰值','当前台风中心']){
                    assert(symbols.includes(word), symbols);
                }
                const layers=await frame(`(() => {
                    const layer=id=>activeMap.getLayer(id);
                    return {
                        wind:layer('wind-arrows').type,
                        current:layer('current').type,
                        peaks:layer('peaks').type,
                        selected:layer('selected-grid').type,
                        emphasized:activeMap.getPaintProperty('event-line','line-width'),
                        cumulative:activeMap.getLayoutProperty('cumulative-line','visibility'),
                        threshold:activeMap.getPaintProperty('unavailable','line-dasharray')
                    };
                })()`);
                assert.deepEqual(layers,{wind:'symbol',current:'symbol',peaks:'symbol',selected:'circle',
                    emphasized:3.5,cumulative:'visible',threshold:[1.6,3.2]});
                assert((await text('track-time')).includes('2022-09-12T12:00:00Z'));
                await sleep(850);
                await evaluate(`document.querySelector('[data-testid="stMain"]').scrollTo(0,0)`);
                await screenshot('muifa_style_normal.png');
                for(const mode of ['deuteranopia','achromatopsia']){
                    await call('Emulation.setEmulatedVisionDeficiency',{type:mode});
                    await sleep(200);
                    await screenshot('muifa_style_'+mode+'.png');
                }
                await call('Emulation.setEmulatedVisionDeficiency',{type:'none'});
                const viewport=await evaluate(`({width:window.innerWidth,height:window.innerHeight})`);
                const scaled=await call('Page.captureScreenshot',{format:'png',captureBeyondViewport:true,
                    clip:{x:0,y:0,...viewport,scale:.75}});
                const buffer=Buffer.from(scaled.data,'base64');
                const size=[buffer.readUInt32BE(16),buffer.readUInt32BE(20)];
                assert(size[0]<viewport.width && size[1]<viewport.height);
                await fs.writeFile(artifact('muifa_style_projection.png'),buffer);
                styleEvidence.muifa={layers,symbols,track:await text('track-time'),scaled:size,
                    simulation:['deuteranopia','achromatopsia']};
            }
            await screenshot('map_muifa.png');
            const late = await frame(`activeProtocol.request(126,27,{
                latitude:Array.from({length:29},(_,i)=>34-i*.5),
                longitude:Array.from({length:29},(_,i)=>118+i*.5),bounds:[117.75,19.75,132.25,34.25]
            })`);
            await button('replay-play');
            assert.deepEqual(await selectDataset('2026102906'), ['2026102906','播放']);
            const fixed = await ready('扩域预报 2026102906');
            assert.notEqual(fixed.instance, muifa.instance);
            assert.match(fixed.time, /2026-10-29T06:00:00Z.*\+0 h.*1 \/ 25/);
            assert.equal(await text('replay-play'), '播放');
            assert.equal(await frame(`document.getElementById('map-event').options.length`), 16);
            const carried = await until('carried point sampled in forecast', async () => {
                const heading = await text('point-heading');
                const reading = await text('point-now');
                return heading === point && reading.startsWith('2026-10-29') ? reading : null;
            });
            await frame(`window.parent.postMessage({isStreamlitMessage:true,type:'streamlit:setComponentValue',
                dataType:'json',value:${JSON.stringify(late)}},'*')`);
            await sleep(900);
            assert.equal(await text('point-heading'), point);
            assert.equal((await frameState()).instance, fixed.instance);
            assert.equal(await frame(`document.getElementById('map-event').value`), '');
            const eventId = '2835325e66e2f1edaad2bbf40e5baeea1c1300efa3beb64f4a9099c0ef20b051';
            await control('map-event',eventId);
            await until('forecast event curve', async () => (await text('event-peaks')).includes(eventId) &&
                (await text('event-now')).includes('所选事件面积 594826.47 km²'));
            assert.equal((await frameState()).instance, fixed.instance);
            assert.equal(await text('point-heading'), point);
            await button('map-reset');
            await screenshot('map_fixed_forecast.png');
            await control('map-chart','event-process');
            await until('selected event report action', () => frame(`
                !document.getElementById('event-process').hidden && !document.getElementById('event-report').hidden &&
                !document.getElementById('event-report').disabled`));
            await button('event-report');
            await until('selected event report', () => evaluate(`
                document.querySelector('[data-testid="stDialog"]')?.innerText.includes('下载中文报告（HTML）')`));
            await evaluate(`document.querySelector('[data-testid="stDialog"] button[aria-label="Close"]').click()`);
            await until('selected event report dismissed', () => evaluate(`!document.querySelector('[data-testid="stDialog"]')`));
            if(stepFour){
                await assertPalette('有效波高');
                const wavePaint=await paint();
                await seek(22);
                await waitFrame(22);
                assert.deepEqual(await paint(),wavePaint);
                const availability=await text('legend-symbols');
                assert(availability.includes('物理量缺测')&&availability.includes('共同分析不足'),availability);
                await screenshot('expanded_cross_month_style.png');
                const cycle='2026102818';
                const high=saturation.windows['expanded-forecast-'+cycle].variables['风速'];
                assert.deepEqual(await selectDataset(cycle),[cycle,'播放']);
                await ready('扩域预报 '+cycle);
                await control('map-field','风速');
                await ready('扩域预报 '+cycle+' · 风速');
                await seek(high.frame_index);
                await waitFrame(high.frame_index);
                await assertPalette('风速');
                assert(high.over_limit_cells_at_peak_frame > 0);
                assert.match(await text('scale-overflow'),new RegExp('本帧 '+high.over_limit_cells_at_peak_frame+' 个原格点超上限'));
                assert(!await frame(`document.getElementById('scale-overflow').hidden`));
                await clickMap(high.longitude,high.latitude,[high.longitude,high.latitude]);
                const original=await until('over-limit raw wind at the point',async()=>{
                    const reading=await text('point-now');
                    return reading.includes(high.maximum.toFixed(2)+' m/s')?reading:null;
                });
                await evaluate(`document.querySelector('[data-testid="stMain"]').scrollTo(0,0)`);
                await screenshot('expanded_high_wind_style.png');
                styleEvidence.high={cycle,original,overflow:await text('scale-overflow')};
                styleEvidence.crossMonth={wavePaint,availability};
            }
            await clickLabel('预报版本对比');
            await until('same-time comparison widget', () => evaluate(
                `!!document.querySelector('.st-key-expanded_comparison_time [role="combobox"]')`));
            if(stepFour){
                await choose('expanded_comparison_time','2026-10-29 12:00 UTC','2026-10-29 12:00');
                await until('comparison map ready',async()=> {
                    const label=await text('title');
                    return label==='扩域预报更新对比' && (await text('subtitle')).includes('2026-10-29 12:00 UTC') &&
                        await frame(`!!activeMap?.getLayer('comparison-old')`);
                });
                await assertPalette('风速');
                const symbols=await text('legend-symbols');
                assert(symbols.includes('新版 · 实线')&&symbols.includes('上版 · 长虚线'));
                const closedLegend = await frame(`(() => {
                    const legend = document.getElementById('legend-details');
                    const visible = element => element.checkVisibility({contentVisibilityAuto:true});
                    return {open: legend.open, summaryVisible: visible(legend.querySelector('summary')),
                        symbolsVisible: visible(document.getElementById('legend-symbols')),
                        scaleVisible: visible(document.getElementById('scale-ticks'))};
                })()`);
                assert.deepEqual(closedLegend, {open:false, summaryVisible:true, symbolsVisible:false, scaleVisible:true});
                await frame(`document.querySelector('#legend-details > summary').click()`);
                assert(await frame(`document.getElementById('legend-symbols').checkVisibility({contentVisibilityAuto:true})`));
                await frame(`document.querySelector('#legend-details > summary').click()`);
                assert(!await frame(`document.getElementById('legend-details').open`));
                const dash=await frame(`activeMap.getPaintProperty('comparison-old','line-dasharray')`);
                assert.deepEqual(dash,[4.5,2.2]);
                const outlines=await frame(`Promise.all(['comparison_footprint','footprint'].map(
                    name=>activeMap.getSource(name).getData().then(collection=>collection.features.length)))`);
                assert(outlines.every(count=>count>0),outlines);
                assert.equal(await frame(`document.getElementById('map').dataset.basemap`),'local');
                await frame(`document.querySelector('#map-layer-panel > summary').click()`);
                await button('event');
                await frame(`document.querySelector('#map-layer-panel > summary').click()`);
                await sleep(850);
                await evaluate(`document.querySelector('iframe').scrollIntoView({block:'center'})`);
                await screenshot('comparison_style.png');
                styleEvidence.comparison={symbols,dash,outlines,windPaint:await paint()};
            }
            await clickLabel('历史案例列表');
            await until('historical catalog table', () => evaluate(
                `document.body.innerText.includes('当前显示 36 / 36 条区域事件')`));
            assert.deepEqual(cdp.exceptions, []);
            const report = {status:'passed', site, browser:version.product, defaultChoice, cold, muifa, played, paused, wave,
                fixed, carried, muifaEvent, eventId, late_request_rejected:true, view_preserved:true,
                comparison:true, report:true, historical_catalog:true};
            if(stepFour)report.style=styleEvidence;
            await fs.writeFile(artifact(stepFour?'map_style_validation.json':'map_home_validation.json'), JSON.stringify(report,null,2)+'\n');
            console.log(JSON.stringify(report,null,2));
            return;
        }
        let history = null;
        let zeroEvent = null;
        let autoCycle = null;
        let selectedEvent = null;
        let processCheck = null;
        if (integrated) {
            await until('analysis navigation', () => evaluate(
                `document.body.innerText.includes('历史风浪事件分析') ||
                  [...document.querySelectorAll('label')].some(el => el.textContent.trim() === '历史案例列表')`));
            if (!await evaluate(`document.body.innerText.includes('历史风浪事件分析')`)) await clickLabel('历史案例列表');
            await until('history tabs', () => evaluate(`document.body.innerText.includes('历史风浪事件分析')`));
            let sharedEvent = null;
            if (baseline) {
                await evaluate(`[...document.querySelectorAll('button')].find(el => el.textContent.trim() === "Don't show again")?.click()`);
                await screenshot('home.png');
                const shownCase = stepOne ? '普拉桑（2024）' : '贝碧嘉（2024）';
                await choose('v2_case', ['普拉桑（2024）', '普拉桑（2024） · 202414']);
                await choose('v2_catalog_id', shownCase + ' · WWF-2024-b9cb510de45ae0ca');
                await until('shared history event route', () => evaluate(
                    `document.querySelector('[data-testid="stSidebar"]').innerText.includes('当前历史事件：${shownCase}') &&
                     document.querySelector('[data-testid="stSidebar"]').innerText.includes('WWF-2024-b9cb510de45ae0ca')`));
                sharedEvent = {filtered_case:'PULASAN202414', catalog_id:'WWF-2024-b9cb510de45ae0ca',
                    displayed_case:stepOne ? 'PULASAN202414' : 'BEBINCA202413'};
                if (stepOne) {
                    await historyTab('事件详情');
                    await until('Pulasan source window and association scope', () => evaluate(
                        `document.body.innerText.includes('来源事件 PULASAN202414-C001') &&
                         document.body.innerText.includes('其关联 v2 结论和历史分位只适用于该来源窗')`));
                    const state = await waitFrame(32);
                    assert.match(state.time, /2024-09-19T00:00:00Z/);
                    assert.equal(await frame(`Number(document.getElementById('replay-range').max) + 1`), 64);
                    sharedEvent.time = state.time;
                    await screenshot('pulasan_source.png');
                    await historyTab('事件目录');
                }
                await choose('v2_case', ['梅花（2022）', '梅花（2022） · 202212']);
                await choose('v2_catalog_id', '梅花（2022） · WWF-2022-3f5471122408f673');
                await until('Muifa event selected', () => evaluate(
                    `document.querySelector('[data-testid="stSidebar"]').innerText.includes('WWF-2022-3f5471122408f673')`));
            }
            await historyTab('事件详情');
            await until('history expanded view', async () => await text('region') === '扩域视图');
            await until('history global land', async () => (await land()) > 100);
            if (baseline) {
                await until('Muifa map context', async () => (await text('title')).includes('MUIFA202212'));
                await seek(28);
                const state = await waitFrame(28);
                assert.match(state.time, /2022-09-12T12:00:00Z/);
                assert.equal(await frame(`Number(document.getElementById('replay-range').max) + 1`), 64);
                const peaks = (await text('region-peaks'))+' '+(await text('event-peaks'));
                assert.match(peaks, /25\.32 m\/s/);
                assert.match(peaks, /7\.53 m/);
                const trackFeatures = await frame(`activeMap.getSource('track').getData().then(data => data.features.length)`);
                assert(trackFeatures > 0);
                assert(await evaluate(`document.body.innerText.includes('本案例风浪格点 20–34°N、118–132°E')`));
                await clickMap(125, 27, [125, 27]);
                const point = await until('Muifa point', async () => {
                    const value = await text('point-heading');
                    return /27°N, 125°E/.test(value) ? value : null;
                });
                const pointPeaks = await text('point-peaks');
                assert.match(pointPeaks, /20\.75 m\/s/);
                assert.match(pointPeaks, /5\.56 m/);
                await screenshot('muifa.png');
                await evaluate(`(() => {
                    const panel = document.querySelector('iframe');
                    const top = panel.contentDocument.getElementById('point-panel').getBoundingClientRect().top;
                    document.querySelector('[data-testid="stMain"]').scrollBy(0, panel.getBoundingClientRect().top + top - 90);
                })()`);
                await screenshot('muifa_point.png');
                await clickMap(134, 27, [134, 27]);
                await until('Muifa outside data coverage', async () => (await text('status')).includes('超出资料覆盖范围'));
                assert.equal(await text('point-heading'), point);
                history = {catalog_id:'WWF-2022-3f5471122408f673', time:state.time, trackFeatures, peaks, point,
                    pointPeaks, outside_click_preserved_selection:true, shared_event:sharedEvent};
            } else {
                await button('global');
                assert.equal(await text('projection'), '切换二维');
            }
            await clickLabel('风浪事件地图');
            if (stepOne) {
                await selectMapOption('map-dataset', '2026111200@automatic');
                autoCycle = await until('automatic forecast map source', async () => {
                    const subtitle = await text('subtitle');
                    return subtitle?.includes('2026-11-12T00:00:00Z · 自动核验发布') ? subtitle : null;
                });
            }
            await selectMapOption('map-dataset', '2026102906');
        }
        const start = performance.now();
        if (stepOne) {
            await until('fixed forecast map source', async () =>
                (await text('subtitle'))?.includes('2026-10-29T06:00:00Z · 固定演示归档'));
        }
        const initial = await waitFrame(0);
        const coldMillis = performance.now() - start;
        console.log('Map loaded in', Math.round(coldMillis), 'ms');
        if (!integrated) assert(await evaluate(`document.body.innerText.includes(${JSON.stringify('资料版本 ' + entry.run_id.slice(0, 12))})`));
        assert.match(initial.time, /2026-10-29T06:00:00Z.*\+0 h/);
        if (baseline) {
            assert(eventMode);
            assert.equal(await frame(`Number(document.getElementById('replay-range').max) + 1`), 25);
            assert.equal(await frame(`document.getElementById('map-event').options.length`), 16);
            await screenshot('expanded_replay.png');
        }
        await until('forecast global land', async () => (await land()) > 100);
        await frame(`if (document.getElementById('map').dataset.basemap !== 'local') document.getElementById('basemap').click();`);
        await button('global');
        assert.equal(await frame(`document.getElementById('map').dataset.basemap`), 'local');
        assert.equal(await frame(`activeMap.getLayoutProperty('world-land', 'visibility') || 'visible'`), 'visible');
        const initialCounts = await frame(`Promise.all(['cells','wind_vectors','unavailable'].map(async name => (await activeMap.getSource(name).getData()).features.length))`);
        if (eventMode) {
            assert(initialCounts[0] > 0 && initialCounts[1] > 0);
        } else {
            assert.deepEqual(initialCounts, [1271, 1271, 0]);
        }
        await button('replay-play');
        const played = await until('playback advances', async () => {
            const state = await frameState();
            return state.visible && state.index >= 2 ? state : null;
        });
        await button('replay-play');
        const paused = await frameState();
        await sleep(1550);
        assert.equal((await frameState()).index, paused.index);
        assert.equal(played.instance, initial.instance);
        console.log('Playback advanced to frame', played.index, 'and held on pause');

        await seek(21);
        const october = await waitFrame(21);
        console.log('October frame committed', october);
        await button('replay-next');
        const november = await waitFrame(22);
        assert.match(october.time, /2026-10-31T21:00:00Z/);
        assert.match(november.time, /2026-11-01T00:00:00Z/);
        assert.equal(november.instance, initial.instance);
        const frameMillis = [october.millis, november.millis];
        for (const index of [23, 24, 22]) {
            await seek(index);
            frameMillis.push((await waitFrame(index)).millis);
        }

        let outlineCheck = null;
        if (eventMode) {
            const folder = path.join(path.dirname(path.resolve(entry.manifest_path)), 'contexts', 'expanded-forecast-2026102906');
            const objects = JSON.parse(await fs.readFile(path.join(folder, 'objects.geojson'), 'utf8')).features;
            assert(objects.length > 0, 'Select an event-bearing cycle for the outline check');
            const time = objects[0].properties.valid_time_utc;
            const index = (Date.parse(time) - Date.parse('2026-10-29T06:00:00Z')) / 10800000;
            assert(Number.isInteger(index) && index >= 0 && index < 25);
            await seek(index);
            await waitFrame(index);
            const shown = await frame(`activeMap.getSource('footprint').getData().then(data => data.features.length)`);
            assert.equal(shown, objects.filter(row => row.properties.valid_time_utc === time).length);
            outlineCheck = {time, features: shown};
            if (stepOne) {
                const summary = JSON.parse(await fs.readFile(path.join(folder, 'summary.json'), 'utf8'));
                const id = Object.keys(summary.events)[0];
                await selectMapOption('map-event', id);
                const matching = objects.filter(row => row.properties.event_id === id && row.properties.valid_time_utc === time);
                assert(matching.length > 0);
                await until('selected event replay payload', async () => (await text('event-peaks')).includes(id));
                await seek(index);
                await waitFrame(index);
                await until('selected event footprint and identity', async () => {
                    const features = await frame(`activeMap.getSource('footprint').getData().then(data => data.features.map(f => f.properties))`);
                    return features.length === matching.length && features.every(item => item.event_id === id && item.valid_time_utc === time);
                });
                assert.match(await text('toolbar-status'), /^本轮全过程\s*\d+\s*个事件$/);
                selectedEvent = {id, time, features: matching.length};
                await screenshot('selected_expanded_event.png');
                if (stepTwo) {
                    const series = JSON.parse(await fs.readFile(path.join(folder, 'event_series.json'), 'utf8'));
                    const region = JSON.parse(await fs.readFile(path.join(folder, 'regional_series.json'), 'utf8'));
                    await changeChart('event-process');
                    const frames = [];
                    for (const i of [0, 6, 22]) {
                        const row = series[id][i];
                        assert.equal(row.event_status, 'active');
                        await seek(i);
                        await waitFrame(i);
                        const eventText = await text('event-now');
                        const regionText = await text('region-now');
                        assert(eventText.startsWith(row.valid_time_utc));
                        assert(eventText.includes(`所选事件面积 ${row.area_km2.toFixed(2)} km²`));
                        assert(eventText.includes(`所选事件最大风速 ${row.wind_peak_ms.toFixed(2)} m/s`));
                        assert(eventText.includes(`所选事件最大有效波高 Hs ${row.wave_peak_m.toFixed(2)} m`));
                        assert(regionText.includes(`区域共同超阈面积 ${region[i].joint_exceedance_area_km2.toFixed(2)} km²`));
                        assert(regionText.includes(`共同超阈面积占共同可分析面积 ${(region[i].joint_exceedance_fraction*100).toFixed(2)} %`));
                        frames.push({index:i, eventText, regionText});
                    }
                    assert.equal(await frame(`document.querySelectorAll('#event-charts svg').length`), 3);
                    await evaluate(`(() => {
                        const panel = document.querySelector('iframe');
                        const top = panel.contentDocument.getElementById('process-plots').getBoundingClientRect().top;
                        document.querySelector('[data-testid="stMain"]').scrollBy(0, panel.getBoundingClientRect().top + top - 75);
                    })()`);
                    await screenshot('event_and_region_process.png');
                    const download = await downloadZip('下载所选事件与区域过程', 'event_process.zip');
                    const shortId = Object.keys(summary.events)[1];
                    await selectMapOption('map-event', shortId);
                    await until('short event replay payload', async () => (await text('event-peaks')).includes(shortId));
                    const absent = series[shortId].find(row => row.event_status === 'no_event');
                    await seek(absent.frame_index);
                    await waitFrame(absent.frame_index);
                    const gapText = await text('event-now');
                    assert(gapText.startsWith(absent.valid_time_utc));
                    assert(gapText.includes('本时刻无该事件成员 · 所选事件面积 0.00 km² · 所选事件最大风速 — · 所选事件最大有效波高 Hs —'));
                    processCheck = {frames, absent:{id:shortId, text:gapText}, download};
                    await frame(`document.getElementById('region-process').open=false`);
                }
                await selectMapOption('map-event', '');
                await until('all-event replay payload', () => frame(`document.getElementById('map-chart').options[1].disabled`));
                await seek(index);
                await waitFrame(index);
                await until('all-event footprint restored', async () =>
                    (await frame(`activeMap.getSource('footprint').getData().then(data => data.features.filter(
                        f => f.properties.valid_time_utc === ${JSON.stringify(time)}).length)`)) === shown);
            }
            await seek(22);
            await waitFrame(22);
        }

        const pointStart = performance.now();
        await clickMap(179.94, 30, [178, 30]);
        const east = await until('east edge point', async () => {
            const value = await text('point-heading');
            return /30°N, 180°E/.test(value) ? value : null;
        });
        const pointMillis = performance.now() - pointStart;
        const pointStatus = await text('point-now');
        if (eventMode) {
            assert.match(pointStatus, /2026-11-01T00:00:00Z.*(?:均未超阈|仅风超阈|仅浪超阈|同时超阈).*区域事件/);
            assert.match(await text('point-cards'), /共同超阈 \d+ 次/);
        } else {
            assert.match(pointStatus, /2026-11-01T00:00:00Z.*资料不足.*区域事件 资料不足/);
            assert.match(await text('point-cards'), /共同超阈与复合片段 · 资料不足/);
        }
        console.log('East edge point selected in', Math.round(pointMillis), 'ms');
        await frame(`(() => {
            const point=new maplibregl.LngLat(-180,30);
            activeMap.fire('click',{lngLat:point,point:activeMap.project(point),originalEvent:new MouseEvent('click')});
        })()`);
        await until('wrapped 180-degree point request', async () => (await text('point-coordinates')).includes('点击坐标：30.0000°N，-180.0000°E'));
        assert.equal(await text('point-heading'), east);
        console.log('Wrapped east edge point preserved');
        await clickMap(180.4, 30, [178, 30]);
        await until('out of domain click', async () => (await text('status')).includes('超出资料覆盖范围'));
        assert.equal(await text('point-heading'), east);
        console.log('Outside east edge click rejected');
        await clickMap(100.09, .09, [102, 2]);
        const southwest = await until('southwest edge point', async () => {
            const value = await text('point-heading');
            return /0°N, 100°E/.test(value) ? value : null;
        });
        assert.equal((await frameState()).instance, initial.instance);
        const pointExport = eventMode ? await downloadZip('下载所选点资料包', 'browser_event_point.zip') : null;
        await screenshot(eventMode ? 'browser_event_preview.png' : 'browser_preview.png');
        const originalForecastArchived = baseline && await evaluate(`
            [...document.querySelectorAll('label')].some(el => el.textContent.trim() === '预报事件')`);
        if (originalForecastArchived) {
            await clickLabel('预报事件');
            await clickLabel('单轮预报回放');
            await clickLabel('原研究区');
            await choose('vis_forecast_cycle', '2026110200');
            await until('valid zero event notice', () => evaluate(
                `document.body.innerText.includes('本轮归档资料无已发布正式区域事件')`));
            const firstFrame = await waitFrame(0);
            assert.match(firstFrame.time, /2026-11-02T00:00:00Z/);
            await screenshot('zero_event.png');
            await clickMap(118, 34, [120, 32]);
            const windOnly = await until('wind-only grid point', async () => {
                if (!(await text('point-heading')).includes('34°N, 118°E')) return null;
                const value = await text('point-now');
                return /风速 \d/.test(value) && value.includes('资料不足') ? value : null;
            });
            assert.match(await text('point-cards'), /浪有效 0/);
            await clickMap(120.5, 33.5, [120.5, 33.5]);
            const missingWaveP95 = await until('missing wave threshold grid point', async () => {
                if (!(await text('point-heading')).includes('33.5°N, 120.5°E')) return null;
                const value = await text('point-now');
                return /Hs \d/.test(value) && value.includes('资料不足') ? value : null;
            });
            zeroEvent = {cycle:'2026110200', time:firstFrame.time, windOnly, missingWaveP95};
        } else if (baseline) {
            console.log('Original research area replay is checked by tests/test_p4_04b_replay.py.');
        }
        assert.deepEqual(cdp.exceptions, []);
        const report = {
            status: 'passed', browser: version.product, renderer: 'headless Chrome, SwiftShader software WebGL', site,
            cycle: '2026102906', domain: [100, 0, 180, 60], grid_shape: [121, 161], scope: entry.scope,
            run_id: entry.run_id, manifest_sha256: entry.manifest_sha256,
            cold_navigation_to_map_ms: Math.round(coldMillis), browser_frame_commit_ms: frameMillis,
            first_east_click_to_point_panel_ms: Math.round(pointMillis), initial_source_features: initialCounts,
            played_to_frame: played.index, paused_at_frame: paused.index, frame_instance_preserved: true,
            october: october.time, november: november.time, east, point_status: pointStatus,
            wrapped_click_to_east_edge: 'passed', outside_east_click_preserved_selection: 'passed', southwest,
            outline_check: outlineCheck, point_export: pointExport, offline_global_land: 'passed',
            history_expanded_view: integrated ? 'passed' : null,
        };
        if (baseline) report[stepOne ? 'step_one' : 'step_zero'] = {
            history, zeroEvent, browser_environment: version, configured_window: [1440, 1100],
        };
        if (stepOne) Object.assign(report.step_one, {autoCycle, selectedEvent});
        if (stepTwo) report.step_two = processCheck;
        await fs.writeFile(artifact(eventMode ? 'browser_event_validation.json' : 'browser_validation.json'), JSON.stringify(report, null, 2) + '\n');
        console.log(JSON.stringify(report, null, 2));
    } finally {
        cdp?.close();
        browser.kill();
        // Leave the isolated temporary Chrome profile for this test invocation to Windows cleanup.
    }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
