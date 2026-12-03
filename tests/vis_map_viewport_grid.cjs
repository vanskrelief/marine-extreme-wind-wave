const assert = require('node:assert/strict');
const { test } = require('node:test');
const ViewportGrid = require('../assets/map/viewport_grid.js');

const globalGrid = {
    latitude: [1, .5, 0, -.5, -1],
    longitude: Array.from({ length: 720 }, (_, index) => index / 2),
    bounds: [0, -1, 360, 1],
    periodic_longitude: true,
};

test('plans a split viewport in canonical column order without duplicates', () => {
    const view = { west: -.3, east: .3, south: -.1, north: .1 };
    const expected = { rows: [2, 3], columns: [[0, 2], [719, 720]], cellCount: 3 };
    assert.deepEqual(ViewportGrid.plan(globalGrid, view, 0), expected);
    assert.deepEqual(ViewportGrid.plan(globalGrid, { ...view, west: 359.7, east: .3 }, 0), expected);
    assert.deepEqual(ViewportGrid.plan(globalGrid, { ...view, west: 359.7, east: 360.3 }, 0), expected);
    assert.deepEqual(ViewportGrid.plan(globalGrid, { ...view, west: 179.6, east: -179.6 }, 0), {
        rows: [2, 3], columns: [[359, 362]], cellCount: 3,
    });
    assert.equal(ViewportGrid.plan(globalGrid, { ...view, west: -190, east: 190 }), null);
});

test('buffers the visible footprint and clips a regional grid to its declared bounds', () => {
    const regionalGrid = {
        latitude: [1, .5, 0],
        longitude: [179, 179.5, 180, 180.5, 181],
        bounds: [179, 0, 181, 1],
        periodic_longitude: false,
    };
    const visible = { west: -179.4, east: -178.9, south: .81, north: 1.15 };
    const inside = { rows: [0, 1], columns: [[3, 5]], cellCount: 2 };
    assert.deepEqual(ViewportGrid.plan(regionalGrid, visible, 0), inside);
    const buffered = ViewportGrid.plan(regionalGrid, visible, .5);
    assert.deepEqual(buffered, { rows: [0, 2], columns: [[2, 5]], cellCount: 6 });
    assert(ViewportGrid.contains(buffered, inside));
    assert(!ViewportGrid.contains(inside, buffered));
    assert(!ViewportGrid.contains(buffered, { ...inside, columns: [[1, 3]] }));
    assert.equal(ViewportGrid.plan(regionalGrid, { ...visible, south: 1.01 }, 0), null);
    assert.equal(ViewportGrid.plan(regionalGrid, { ...visible, west: 178.8, east: 178.99 }, 0), null);
});

test('renders exact per-frame values and marks only covered missing or analysis cells', () => {
    const detail = {
        window: { rows: [0, 2], columns: [[0, 2], [719, 720]], cellCount: 6 },
        frameCount: 2,
        wind: Float64Array.from([10, 11, 12, 13, 14, 15, 20.123456789, 21, 22, NaN, 24, 25]),
        wave: Float64Array.from([1, 2, 3, 4, 5, 6, 7, 8, NaN, 9, 10, 11]),
        coverage: Uint8Array.from([1, 0, 1, 1, 1, 1]),
        analysis: Uint8Array.from([1, 1, 1, 1, 1, 1, 1, 1, 0, 1, 0, 1]),
    };
    const result = ViewportGrid.layers(detail, globalGrid, 1, '风速', false);
    assert.deepEqual(result.cells.features.map(({ properties: { lon, lat, value } }) => [lon, lat, value]), [
        [0, 1, 20.123456789], [359.5, 1, 22], [.5, .5, 24], [359.5, .5, 25],
    ]);
    assert.equal(result.missing.features.length, 1);
    assert.equal(result.unavailable.features.length, 2);
    assert.deepEqual(result.cells.features[0].geometry.coordinates[0], [
        [-.25, .75], [.25, .75], [.25, 1], [-.25, 1], [-.25, .75],
    ]);
    assert.deepEqual(result.cells.features[1].geometry.coordinates[0][0], [359.25, .75]);
    assert.deepEqual(result.cells.features[1].geometry.coordinates[0][1], [359.75, .75]);
    const physicalOnly = ViewportGrid.layers(detail, globalGrid, 1, '有效波高', true);
    assert.deepEqual(physicalOnly.cells.features.map(item => item.properties.value), [7, 9, 10, 11]);
    assert.equal(physicalOnly.unavailable.features.length, 0);
    assert.equal(physicalOnly.missing.features.length, 1);
});

test('uses stable original anchor and density alignment for local wind vectors', () => {
    const detail = {
        window: { rows: [0, 1], columns: [[0, 5], [719, 720]], cellCount: 6 },
        frameCount: 2,
        wind: Float64Array.from([6, 6, 6, 6, 6, 6, 8, 0, 9, 10, 12, 11]),
        direction: Float32Array.from([1, 1, 1, 1, 1, 1, 33.25, 0, 45, 90, NaN, 60]),
        coverage: Uint8Array.from([1, 1, 1, 0, 1, 1]),
    };
    const result = ViewportGrid.vectors(detail, globalGrid, 1);
    assert.deepEqual(result.features.map(feature => [feature.geometry.coordinates, feature.properties]), [
        [[0, 1], { speed: 8, to_deg: 33.25, spacing: 4 }],
        [[1, 1], { speed: 9, to_deg: 45, spacing: 2 }],
        [[359.5, 1], { speed: 11, to_deg: 60, spacing: 1 }],
    ]);
});
