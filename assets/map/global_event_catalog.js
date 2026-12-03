/* Streamlit component view for the published global forecast event catalog. */
const GlobalEventCatalog = (() => {
    const markerLayer = 'catalog-events';
    const homeCenter = [145, -7];
    const empty = {type: 'FeatureCollection', features: []};
    const number = new Intl.NumberFormat('zh-CN', {maximumFractionDigits: 1});
    let view;
    let sequence = 0;

    function element(tag, className, text) {
        const node = document.createElement(tag);
        node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    function send(type, data) {
        window.parent.postMessage({isStreamlitMessage: true, type, ...data}, '*');
    }

    function nonce() {
        return `${Date.now()}-${++sequence}`;
    }

    async function choose(key) {
        if (view.pending || !view.points.has(key)) return;
        closePopups();
        if (document.fullscreenElement === view.root) await document.exitFullscreen().catch(() => {});
        send('streamlit:setComponentValue', {
            dataType: 'json',
            value: {type: 'catalog_event', key, nonce: nonce()},
        });
    }

    function createFilters(root) {
        const panel = element('aside', 'catalog-panel');
        panel.hidden = true;
        panel.setAttribute('aria-label', '全球事件目录筛选');
        panel.innerHTML = `
            <fieldset class="catalog-filter-fields">
              <legend>有效时间（UTC）</legend>
              <label class="catalog-time-label" for="catalog-start">起始 <output id="catalog-start-time"></output></label>
              <input id="catalog-start" type="range" step="1">
              <label class="catalog-time-label" for="catalog-end">结束 <output id="catalog-end-time"></output></label>
              <input id="catalog-end" type="range" step="1">
              <div class="catalog-modes" role="group" aria-label="事件显示方式">
                <button id="catalog-window" type="button">时段概览</button>
                <button id="catalog-single" type="button">按时刻查看</button>
              </div>
              <label class="catalog-time-label" for="catalog-at">查看时刻 <output id="catalog-at-time"></output></label>
              <input id="catalog-at" type="range" step="1">
              <details>
                <summary id="catalog-highlighted-label">高亮起报版本</summary>
                <div id="catalog-highlighted" class="catalog-options" role="group" aria-labelledby="catalog-highlighted-label"></div>
              </details>
              <details>
                <summary id="catalog-hidden-label">隐藏起报版本</summary>
                <div id="catalog-hidden" class="catalog-options" role="group" aria-labelledby="catalog-hidden-label"></div>
              </details>
            </fieldset>
            <div class="catalog-summary" role="status"></div>
            <section class="catalog-legend" aria-label="预报提前量和版本图例">
              <strong>预报提前量（小时）</strong>
              <div class="catalog-ramp" aria-hidden="true"></div>
              <div class="catalog-ramp-ticks" aria-hidden="true"></div>
              <div class="catalog-reference"></div>
              <ul class="catalog-versions" aria-label="当前时段起报版本"></ul>
            </section>`;
        root.append(panel);
        const get = id => panel.querySelector('#catalog-' + id);
        const fields = panel.querySelector('fieldset');
        const start = get('start'), end = get('end'), at = get('at');
        const ranges = [start, end, at];
        const group = {highlighted: get('highlighted'), hidden: get('hidden')};
        const summary = panel.querySelector('.catalog-summary');
        let times = [], single = false, lastApplied, versionIds = '', focused;

        function showTimes() {
            for (const range of ranges) {
                const label = times[Number(range.value)][1];
                get(range.id.replace('catalog-', '') + '-time').textContent = label;
                range.setAttribute('aria-valuetext', label + ' UTC');
            }
            get('window').setAttribute('aria-pressed', String(!single));
            get('single').setAttribute('aria-pressed', String(single));
        }

        function applyValues(filters) {
            const index = value => times.findIndex(([key]) => key === value);
            for (const range of ranges) {
                range.min = '0';
                range.max = String(times.length - 1);
            }
            start.value = index(filters.start);
            end.value = index(filters.end);
            at.min = start.value;
            at.max = end.value;
            at.value = index(filters.at || filters.end);
            single = filters.at !== null;
            showTimes();
        }

        function submit() {
            if (!times.length || view.pending) return;
            const checked = node => [...node.querySelectorAll('input:checked')].map(input => input.value);
            const filters = {
                start: times[start.value][0], end: times[end.value][0],
                at: single ? times[at.value][0] : null,
                highlighted: checked(group.highlighted), hidden: checked(group.hidden),
            };
            if (JSON.stringify(filters) === JSON.stringify(lastApplied)) return;
            const token = nonce();
            view.pending = token;
            closePopups();
            focused = fields.contains(document.activeElement) ? document.activeElement.id : null;
            fields.disabled = true;
            summary.textContent = '正在更新事件…';
            send('streamlit:setComponentValue', {dataType: 'json',
                value: {type: 'catalog_filters', filters, nonce: token}});
        }

        for (const range of [start, end]) {
            range.addEventListener('input', () => {
                if (Number(start.value) > Number(end.value)) (range === start ? end : start).value = range.value;
                const previous = at.value;
                at.min = start.value;
                at.max = end.value;
                at.value = single ? previous : end.value;
                showTimes();
            });
            range.addEventListener('change', submit);
        }
        at.addEventListener('input', () => { single = true; showTimes(); });
        at.addEventListener('change', submit);
        for (const name of ['window', 'single']) get(name).addEventListener('click', () => {
            single = name === 'single';
            if (!single) at.value = end.value;
            showTimes();
            submit();
        });

        function updateOptions(versions, filters) {
            const ids = versions.map(row => row.id).join(',');
            for (const [name, node] of Object.entries(group)) {
                if (ids !== versionIds) {
                    node.replaceChildren(...versions.map(row => {
                        const option = element('label', 'catalog-option');
                        const input = element('input', '');
                        input.type = 'checkbox';
                        input.id = `catalog-${name}-${row.id}`;
                        input.value = row.id;
                        input.addEventListener('change', submit);
                        option.append(input, document.createTextNode(row.label));
                        return option;
                    }));
                }
                const selected = new Set(filters[name]);
                for (const input of node.querySelectorAll('input')) input.checked = selected.has(input.value);
                const title = name === 'highlighted' ? '高亮起报版本' : '隐藏起报版本';
                get(name + '-label').textContent = selected.size ? `${title}（${selected.size}）` : title;
            }
            versionIds = ids;
        }

        function updateLegend(payload) {
            const stops = payload.lead_stops;
            const max = stops.at(-1)[0];
            panel.querySelector('.catalog-ramp').style.background =
                'linear-gradient(90deg in srgb,' + stops.map(([hours, color]) => `${color} ${hours / max * 100}%`).join(',') + ')';
            panel.querySelector('.catalog-ramp-ticks').replaceChildren(...stops.map(([hours]) =>
                element('span', '', String(hours) + (hours === max ? '+' : ''))));
            panel.querySelector('.catalog-reference').textContent = single ? '按查看时刻计算' :
                '以时段结束为参考 · 灰色表示未覆盖参考时刻';
            panel.querySelector('.catalog-versions').replaceChildren(...payload.versions.map(row => {
                const item = element('li', row.hidden ? 'catalog-version-hidden' : row.highlighted ? 'catalog-version-highlighted' : '');
                const dot = element('span', 'catalog-version-dot');
                dot.style.setProperty('--version-color', row.color);
                dot.setAttribute('aria-hidden', 'true');
                const label = element('span', 'catalog-version-name', row.label);
                let detail = row.lead_hours === null ? '未覆盖参考时刻' : `${number.format(row.lead_hours)} 小时`;
                detail += row.hidden ? ' · 已隐藏' : ` · ${row.count} 个`;
                item.append(dot, label, element('small', '', detail));
                return item;
            }));
        }

        return {
            update(payload) {
                if (payload.filter_error) {
                    if (lastApplied) {
                        applyValues(lastApplied);
                        updateOptions(view.payload.versions, lastApplied);
                    }
                    summary.textContent = payload.filter_error;
                } else {
                    times = payload.times;
                    lastApplied = payload.filters;
                    applyValues(lastApplied);
                    updateOptions(payload.versions, lastApplied);
                    updateLegend(payload);
                    const description = single ? '显示该有效时刻的事件' : '显示时段内的峰值代表点';
                    summary.textContent = `${payload.points.length} 个事件点 · ${payload.visible_versions} 个版本。${description}。`;
                    panel.hidden = false;
                    root.classList.add('catalog-has-filters');
                }
                fields.disabled = false;
                if (focused && document.activeElement === document.body) panel.querySelector('#' + focused)?.focus({preventScroll: true});
                focused = null;
            },
        };
    }

    function graticule() {
        const lines = [];
        for (let latitude = -60; latitude <= 60; latitude += 30) {
            lines.push(Array.from({length: 73}, (_, i) => [i * 5 - 180, latitude]));
        }
        for (let longitude = -180; longitude < 180; longitude += 30) {
            lines.push(Array.from({length: 35}, (_, i) => [longitude, i * 5 - 85]));
        }
        return {type: 'Feature', geometry: {type: 'MultiLineString', coordinates: lines}, properties: {}};
    }

    function style() {
        return {
            version: 8,
            projection: {type: 'globe'},
            transition: {duration: 0, delay: 0},
            sky: {
                'sky-color': '#081521', 'horizon-color': '#203c52',
                'fog-color': '#173849', 'atmosphere-blend': 0.53,
            },
            sources: {
                catalogLand: {
                    type: 'geojson',
                    data: new URL('ne_110m_land.geojson', window.location.href).href,
                    attribution: 'Natural Earth',
                },
                catalogGrid: {type: 'geojson', data: graticule()},
                catalogEvents: {type: 'geojson', data: empty},
            },
            layers: [
                {id: 'catalog-ocean', type: 'background', paint: {'background-color': '#17364c'}},
                {id: 'catalog-land', type: 'fill', source: 'catalogLand', paint: {'fill-color': '#385263'}},
                {id: 'catalog-graticule', type: 'line', source: 'catalogGrid',
                    paint: {'line-color': '#9db5c7', 'line-width': 0.6, 'line-opacity': 0.25}},
                {id: 'catalog-coast', type: 'line', source: 'catalogLand',
                    paint: {'line-color': '#9eb6c3', 'line-width': 0.75, 'line-opacity': 0.68}},
                {id: markerLayer, type: 'circle', source: 'catalogEvents',
                    layout: {'circle-sort-key': ['get', 'priority']},
                    paint: {
                        'circle-color': ['get', 'color'],
                        'circle-radius': ['match', ['get', 'priority'], 0, 3.5, 2, 6.5, 5],
                        'circle-opacity': ['match', ['get', 'priority'], 0, 0.4, 1],
                        'circle-stroke-width': ['match', ['get', 'priority'], 0, 0.6, 2, 1.8, 1.1],
                        'circle-stroke-color': ['match', ['get', 'priority'], 2, '#f3fafc', '#102433'],
                        'circle-stroke-opacity': ['match', ['get', 'priority'], 0, 0.45, 1],
                    }},
            ],
        };
    }

    function homeZoom(stage, full) {
        const available = Math.min(stage.clientWidth - 34, stage.clientHeight - 24, full ? Infinity : 515);
        return 1.76 + Math.log2(Math.max(160, available) / 515);
    }

    function reportSize() {
        if (document.fullscreenElement === view.root) return;
        const height = view.root.offsetHeight;
        if (height === view.reportedHeight) return;
        view.reportedHeight = height;
        send('streamlit:setFrameHeight', {height});
    }

    function initialize(height) {
        const root = element('div', 'catalog-globe');
        root.id = 'catalog-globe';
        root.dataset.state = 'loading';
        root.style.setProperty('--catalog-height', `${height}px`);
        const stage = element('div', 'catalog-stage');
        const mapContainer = element('div', 'catalog-map');
        const controls = element('div', 'catalog-controls');
        const reset = element('button', 'catalog-reset', '复位地球');
        const rotate = element('button', 'catalog-rotation', '旋转地球');
        const fullscreen = element('button', 'catalog-fullscreen', '全屏查看');
        for (const button of [reset, rotate, fullscreen]) {
            button.type = 'button';
            button.disabled = true;
        }
        controls.append(reset, rotate, fullscreen);
        const status = element('div', 'catalog-status', '正在加载地球…');
        status.setAttribute('role', 'status');
        const fullscreenStatus = element('div', 'catalog-fullscreen-status');
        fullscreenStatus.setAttribute('role', 'status');
        stage.append(mapContainer, controls, status, fullscreenStatus);
        root.append(stage);
        const filters = createFilters(root);
        document.body.classList.add('global-event-catalog-mode');
        document.body.append(root);
        view = {root, status, filters, points: new Map(), features: empty, ready: false, homeZoom: homeZoom(stage, false)};
        function syncSize() {
            if (view.map) {
                const zoom = homeZoom(stage, document.fullscreenElement === root);
                const atOverviewZoom = Math.abs(view.map.getZoom() - view.homeZoom) < 0.01;
                view.homeZoom = zoom;
                view.map.resize();
                if (atOverviewZoom && Math.abs(view.map.getZoom() - zoom) >= 0.01) {
                    const rotating = view.rotation.isRunning();
                    view.rotation.stop();
                    view.map.jumpTo({zoom});
                    if (rotating) view.rotation.start();
                }
            }
            reportSize();
        }
        const resize = new ResizeObserver(syncSize);
        resize.observe(root);
        resize.observe(stage);
        const fullscreenChanged = () => {
            const full = document.fullscreenElement === root;
            fullscreen.textContent = full ? '退出全屏' : '全屏查看';
            fullscreen.setAttribute('aria-pressed', String(full));
            if (!full) view.reportedHeight = undefined;
            syncSize();
        };
        fullscreen.addEventListener('click', async () => {
            fullscreenStatus.textContent = '';
            try {
                if (document.fullscreenElement === root) await document.exitFullscreen();
                else await root.requestFullscreen();
            } catch (error) {
                fullscreenStatus.textContent = '浏览器未能切换全屏。';
            }
        });
        document.addEventListener('fullscreenchange', fullscreenChanged);

        try {
            const map = new maplibregl.Map({
                container: mapContainer,
                style: style(),
                center: homeCenter,
                zoom: view.homeZoom,
                maxZoom: 5,
                minZoom: 0.1,
                maxPitch: 0,
                renderWorldCopies: false,
                dragRotate: false,
                pitchWithRotate: false,
                touchPitch: false,
                locale: {'NavigationControl.ZoomIn': '放大', 'NavigationControl.ZoomOut': '缩小'},
            });
            view.map = map;
            const rotation = GlobeRotation.create(map, {onChange(running) {
                root.dataset.rotation = running ? 'running' : 'paused';
                rotate.textContent = running ? '暂停旋转' : '继续旋转';
            }});
            view.rotation = rotation;
            root.dataset.rotation = 'paused';
            const reducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)');
            const motionChanged = event => { if (event.matches) rotation.stop(); };
            const visibilityChanged = () => { if (document.hidden) rotation.stop(); };
            reducedMotion?.addEventListener('change', motionChanged);
            document.addEventListener('visibilitychange', visibilityChanged);
            window.addEventListener('pagehide', () => {
                rotation.stop();
                resize.disconnect();
                reducedMotion?.removeEventListener('change', motionChanged);
                document.removeEventListener('visibilitychange', visibilityChanged);
                document.removeEventListener('fullscreenchange', fullscreenChanged);
                map.remove();
            }, {once: true});
            for (const name of ['pointerdown', 'wheel', 'keydown']) {
                mapContainer.addEventListener(name, rotation.stop, {capture: true, passive: true});
            }
            map.getCanvas().setAttribute('aria-label', '三维地球，使用方向键移动视角');
            map.addControl(new maplibregl.NavigationControl({showCompass: false}), 'top-right');
            reset.addEventListener('click', () => {
                rotation.stop();
                map.jumpTo({center: homeCenter, zoom: view.homeZoom});
            });
            rotate.addEventListener('click', () => {
                if (rotation.isRunning()) { rotation.stop(); return; }
                if (Math.abs(map.getZoom() - view.homeZoom) >= 0.01) map.jumpTo({center: homeCenter, zoom: view.homeZoom});
                if (!document.hidden) rotation.start();
            });
            map.on('load', () => {
                if (root.dataset.state === 'error') return;
                view.ready = true;
                root.dataset.state = 'ready';
                reset.disabled = false;
                rotate.disabled = false;
                fullscreen.disabled = false;
                map.getSource('catalogEvents').setData(view.features);
                updateStatus();
                if (!document.hidden && !reducedMotion?.matches) rotation.start();
            });
            map.on('error', () => showError('地图资料加载失败，请尝试重新载入页面。'));
            map.on('mousemove', showHover);
            map.on('click', handleClick);
            map.on('movestart', closePopups);
            map.on('moveend', recordCamera);
            map.getCanvas().addEventListener('mouseleave', clearHover);
            recordCamera();
        } catch (error) {
            showError('无法启动三维地球，请检查浏览器的图形加速设置。');
        }
        reportSize();
    }

    function showError(message) {
        view.root.dataset.state = 'error';
        view.status.textContent = message;
        view.status.hidden = false;
    }

    function recordCamera() {
        const center = view.map.getCenter();
        view.root.dataset.center = `${center.lng.toFixed(3)},${center.lat.toFixed(3)}`;
        view.root.dataset.zoom = view.map.getZoom().toFixed(3);
    }

    function updateStatus() {
        view.status.textContent = '所选时段内没有可见事件';
        view.status.hidden = view.points.size !== 0;
    }

    function coordinate(point) {
        const longitude = ((point.lon + 180) % 360 + 360) % 360 - 180;
        return [longitude, point.lat];
    }

    function hitTest(pixel) {
        if (!view.ready || view.pending) return [];
        const radius = 6;
        const bounds = [[pixel.x - radius, pixel.y - radius], [pixel.x + radius, pixel.y + radius]];
        const keys = new Set(view.map.queryRenderedFeatures(bounds, {layers: [markerLayer]})
            .map(feature => feature.properties.key));
        const candidates = [];
        for (const key of keys) {
            const point = view.points.get(key);
            if (!point) continue;
            const location = new maplibregl.LngLat(...coordinate(point));
            if (view.map.transform.isLocationOccluded(location)) continue;
            const projected = view.map.project(location);
            candidates.push({point, distance: projected.dist(pixel)});
        }
        return candidates.sort((a, b) => a.distance - b.distance ||
            Number(Boolean(b.point.highlighted)) - Number(Boolean(a.point.highlighted)) ||
            a.point.key.localeCompare(b.point.key))
            .map(candidate => candidate.point);
    }

    function title(point) {
        return typeof point.event_number === 'number' ? `风浪事件 ${point.event_number}` :
            point.event_number || point.event_id;
    }

    function card(point) {
        const content = element('div', 'catalog-popup-card');
        content.append(
            element('strong', 'catalog-event-name', title(point)),
            element('div', 'catalog-event-meta', `起报 ${point.cycle_label}`),
            element('div', 'catalog-event-meta', `${view.payload?.filters?.at ? '有效时刻' : '代表帧'} ${point.time_label}`),
        );
        if ('lead_hours' in point) {
            const lead = point.lead_hours === null ? '该版本未覆盖参考时刻' : `预报提前量 ${number.format(point.lead_hours)} 小时`;
            content.append(element('div', 'catalog-event-meta', lead));
        }
        if (title(point) !== point.event_id) content.append(element('div', 'catalog-event-meta', point.event_id));
        const metrics = [
            ['峰值风速', point.wind_peak_ms, 'm/s'],
            ['峰值有效波高', point.wave_peak_m, 'm'],
            ['范围面积', point.area_km2, 'km²'],
        ].filter(([, value]) => Number.isFinite(value))
            .map(([name, value, unit]) => `${name} ${number.format(value)} ${unit}`);
        if (metrics.length) content.append(element('div', 'catalog-event-meta', metrics.join(' · ')));
        return content;
    }

    function clearHover() {
        view.hover?.remove();
        view.hover = undefined;
        view.hoverKey = undefined;
        if (view.map) view.map.getCanvas().style.cursor = '';
    }

    function showHover(event) {
        if (view.choices) return;
        const hits = hitTest(event.point);
        const first = hits[0];
        const hoverKey = hits.map(point => point.key).join(' ');
        if (view.hoverKey === hoverKey) return;
        clearHover();
        if (!first) return;
        view.rotation.stop();
        view.hoverKey = hoverKey;
        view.map.getCanvas().style.cursor = 'pointer';
        const content = card(first);
        if (hits.length > 1) {
            content.append(element('div', 'catalog-event-meta', `附近 ${hits.length} 个标记 · 点击选择`));
        }
        view.hover = new maplibregl.Popup({
            className: 'catalog-hover', closeButton: false, closeOnClick: false,
            focusAfterOpen: false, offset: 12, maxWidth: '268px', locationOccludedOpacity: 0,
        }).setLngLat(coordinate(first)).setDOMContent(content).addTo(view.map);
    }

    function closePopups() {
        clearHover();
        view.choices?.remove();
    }

    function handleClick(event) {
        closePopups();
        const hits = hitTest(event.point);
        if (hits.length === 1) choose(hits[0].key);
        if (hits.length > 1) showChoices(hits);
    }

    function showChoices(hits) {
        const menu = element('div', 'catalog-candidate-menu');
        menu.setAttribute('role', 'dialog');
        menu.setAttribute('aria-label', '选择风浪事件');
        menu.append(element('strong', 'catalog-candidate-title', `选择事件（${hits.length}）`));
        const buttons = element('div', 'catalog-candidate-list');
        for (const point of hits) {
            const button = element('button', 'catalog-candidate');
            button.type = 'button';
            button.dataset.eventKey = point.key;
            button.append(
                element('strong', 'catalog-event-name', title(point)),
                element('span', 'catalog-event-meta', `起报 ${point.cycle_label}`),
                element('span', 'catalog-event-meta', `${view.payload?.filters?.at ? '有效时刻' : '代表帧'} ${point.time_label}`),
            );
            button.addEventListener('click', () => choose(point.key));
            buttons.append(button);
        }
        menu.append(buttons);
        const popup = new maplibregl.Popup({
            className: 'catalog-choices', closeOnClick: false, focusAfterOpen: false,
            maxWidth: '260px', offset: 12, locationOccludedOpacity: 0,
        });
        view.choices = popup;
        popup.on('close', () => { view.choices = undefined; });
        popup.setLngLat(coordinate(hits[0])).setDOMContent(menu).addTo(view.map);
        const container = popup.getElement();
        const close = container.querySelector('.maplibregl-popup-close-button');
        close.setAttribute('aria-label', '关闭事件列表');
        close.addEventListener('click', () => view.map.getCanvas().focus());
        container.addEventListener('keydown', event => {
            if (event.key !== 'Escape') return;
            popup.remove();
            view.map.getCanvas().focus();
        });
        buttons.firstElementChild.focus({preventScroll: true});
    }

    function render(payload) {
        const height = Number.isFinite(payload.height) ? Math.min(800, Math.max(320, payload.height)) : payload.filters ? 630 : 540;
        if (!view) initialize(height);
        if (view.pending && payload.ack !== view.pending) return;
        view.pending = null;
        if (payload.filter_error) {
            if (view.payload) view.filters.update(payload);
            else showError(payload.filter_error);
            return;
        }
        view.payload = payload;
        view.root.style.setProperty('--catalog-height', `${height}px`);
        if (payload.filters) view.filters.update(payload);
        const incoming = Array.isArray(payload.points) ? payload.points : [];
        const version = JSON.stringify(incoming);
        if (version === view.version) return;
        view.version = version;
        closePopups();
        const points = incoming.filter(point => typeof point.key === 'string' &&
            Number.isFinite(point.lon) && Number.isFinite(point.lat) && Math.abs(point.lat) <= 90);
        view.points = new Map(points.map(point => [point.key, point]));
        view.root.dataset.pointCount = String(view.points.size);
        view.features = {
            type: 'FeatureCollection',
            features: points.map(point => ({
                type: 'Feature',
                geometry: {type: 'Point', coordinates: coordinate(point)},
                properties: {
                    key: point.key,
                    color: point.color || '#8ce8f2',
                    priority: point.dimmed ? 0 : point.highlighted ? 2 : 1,
                },
            })),
        };
        if (!view.ready) return;
        view.map.getSource('catalogEvents').setData(view.features);
        updateStatus();
    }

    return {render};
})();
