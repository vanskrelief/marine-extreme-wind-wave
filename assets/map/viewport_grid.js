/* Plan and render a window on the published half-degree display grid. */
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    root.ViewportGrid = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
    const halfCell = .25;

    function longitudeEdges(grid, longitude) {
        return [
            grid.periodic_longitude ? longitude - halfCell : Math.max(grid.bounds[0], longitude - halfCell),
            Math.min(grid.bounds[2], longitude + halfCell),
        ];
    }

    function latitudeEdges(grid, latitude) {
        return [Math.max(grid.bounds[1], latitude - halfCell), Math.min(grid.bounds[3], latitude + halfCell)];
    }

    function plan(grid, view, buffer = 1) {
        const { west, east, south, north } = view || {};
        const span = east - west;
        if (![west, east, south, north, buffer].every(Number.isFinite) ||
            south > north || Math.abs(span) > 360 || buffer < 0) return null;
        const viewWest = west - buffer;
        const viewEast = west + (span < 0 ? (span + 360 || 360) : span) + buffer;
        const viewSouth = south - buffer;
        const viewNorth = north + buffer;
        const viewCenter = (viewWest + viewEast) / 2;
        let rowStart = null;
        let rowStop = 0;
        for (let row = 0; row < grid.latitude.length; row++) {
            const [bottom, top] = latitudeEdges(grid, grid.latitude[row]);
            if (bottom > viewNorth || top < viewSouth || bottom >= top) continue;
            if (rowStart === null) rowStart = row;
            rowStop = row + 1;
        }
        if (rowStart === null) return null;

        const columns = [];
        let columnCount = 0;
        for (let column = 0; column < grid.longitude.length; column++) {
            const [left, right] = longitudeEdges(grid, grid.longitude[column]);
            const world = 360 * Math.round((viewCenter - (left + right) / 2) / 360);
            if (left + world > viewEast || right + world < viewWest || left >= right) continue;
            const last = columns.at(-1);
            if (last?.[1] === column) last[1] = column + 1;
            else columns.push([column, column + 1]);
            columnCount++;
        }
        if (!columnCount) return null;
        return { rows: [rowStart, rowStop], columns, cellCount: (rowStop - rowStart) * columnCount };
    }

    function contains(window, other) {
        return Boolean(window && other &&
            window.rows[0] <= other.rows[0] && window.rows[1] >= other.rows[1] &&
            other.columns.every(([start, stop]) => window.columns.some(([left, right]) => left <= start && stop <= right)));
    }

    function forEachCoveredCell(detail, index, visit) {
        const { window, coverage } = detail;
        let cell = 0;
        for (let row = window.rows[0]; row < window.rows[1]; row++) {
            for (const [start, stop] of window.columns) {
                for (let column = start; column < stop; column++) {
                    const offset = index * window.cellCount + cell;
                    if (coverage[cell++] === 1) visit(row, column, offset);
                }
            }
        }
    }

    const collection = features => ({ type: 'FeatureCollection', features });

    function layers(detail, grid, index, field, physicalOnly) {
        const values = field === '风速' ? detail.wind : detail.wave;
        const cells = [], missing = [], unavailable = [];
        forEachCoveredCell(detail, index, (row, column, offset) => {
            const lat = grid.latitude[row], lon = grid.longitude[column];
            const [bottom, top] = latitudeEdges(grid, lat);
            const [left, right] = longitudeEdges(grid, lon);
            const ring = [[left, bottom], [right, bottom], [right, top], [left, top], [left, bottom]];
            const geometry = { type: 'Polygon', coordinates: [ring] };
            const value = values[offset];
            if (!Number.isFinite(value)) {
                missing.push({ type: 'Feature', geometry, properties: { label: '所选物理量无有效资料' } });
                return;
            }
            cells.push({ type: 'Feature', geometry, properties: { value, lat, lon } });
            if (!physicalOnly && detail.analysis[offset] !== 1) {
                unavailable.push({ type: 'Feature', geometry, properties: { label: '气候共同分析不可用' } });
            }
        });
        return { cells: collection(cells), missing: collection(missing), unavailable: collection(unavailable) };
    }

    function vectors(detail, grid, index) {
        const features = [];
        forEachCoveredCell(detail, index, (row, column, offset) => {
            const speed = detail.wind[offset], to_deg = detail.direction[offset];
            if (!Number.isFinite(speed) || speed <= 0 || !Number.isFinite(to_deg)) return;
            const spacing = row % 4 === 0 && column % 4 === 0 ? 4 : row % 2 === 0 && column % 2 === 0 ? 2 : 1;
            features.push({
                type: 'Feature',
                geometry: { type: 'Point', coordinates: [grid.longitude[column], grid.latitude[row]] },
                properties: { speed, to_deg, spacing },
            });
        });
        return collection(features);
    }

    return { plan, contains, layers, vectors };
});
