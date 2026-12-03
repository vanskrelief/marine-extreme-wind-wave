const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const { test } = require('node:test');
const GlobeRotation = require('../assets/map/globe_rotation.js');

class MapDouble extends EventEmitter {
    constructor({ lng = 179.75, lat = 14 } = {}) {
        super();
        this.center = { lng, lat };
        this.zoom = 1.25;
        this.eases = [];
        this.stopCount = 0;
    }

    getCenter() { return this.center; }
    getZoom() { return this.zoom; }

    easeTo(options, eventData) {
        this.eases.push({ options, eventData });
        this.active = this.eases.at(-1);
        this.emit('movestart', eventData);
        return this;
    }

    finish() {
        const ease = this.active;
        assert(ease, 'map has an active camera animation');
        const [lng, lat] = ease.options.center;
        this.center = { lng, lat };
        this.active = null;
        this.emit('moveend', ease.eventData);
    }

    stop() {
        this.stopCount++;
        if (this.active) {
            const ease = this.active;
            this.active = null;
            this.emit('moveend', ease.eventData);
        }
        return this;
    }
}

function setup(options = {}) {
    const map = new MapDouble();
    const queued = new Map();
    const changes = [];
    let id = 0;
    const rotation = GlobeRotation.create(map, {
        ...options,
        onChange: running => changes.push(running),
        requestFrame: callback => { queued.set(++id, callback); return id; },
        cancelFrame: handle => queued.delete(handle),
    });
    const flush = () => {
        for (const [handle, callback] of [...queued]) {
            queued.delete(handle);
            callback(100);
        }
    };
    return { map, rotation, queued, changes, flush };
}

test('rotation crosses the dateline with a linear camera target and preserves the view scale', () => {
    const { map, rotation, changes, flush } = setup();
    rotation.start();
    rotation.start();
    flush();
    assert.equal(rotation.isRunning(), true);
    assert.deepEqual(changes, [true]);
    assert.equal(map.eases.length, 1);
    const { options, eventData } = map.eases[0];
    assert.deepEqual(options.center, [-144.25, 14]);
    assert.equal(options.duration, 9000);
    assert.equal(options.easing(.25), .25);
    assert.equal(options.easing(.8), .8);
    assert.equal(options.zoom ?? map.zoom, 1.25);
    assert.equal(eventData.overviewRotation, true);
});

test('only the tagged rotation completion schedules another segment', () => {
    const { map, rotation, queued, flush } = setup({ speed: 6, segment: 30 });
    rotation.start();
    flush();
    assert.equal(map.eases[0].options.duration, 5000);
    map.emit('moveend', { originalEvent: { type: 'wheel' } });
    assert.equal(queued.size, 0);
    map.finish();
    assert.equal(queued.size, 1);
    assert.equal(map.eases.length, 1, 'the follow-on starts outside the moveend stack');
    flush();
    assert.deepEqual(map.eases[1].options.center, [-120.25, 14]);
});

test('pause cancels queued rotation and leaves an independent map animation alone', () => {
    const { map, rotation, queued, changes, flush } = setup();
    rotation.start();
    flush();
    map.finish();
    assert.equal(queued.size, 1);
    map.easeTo({ center: [126, 24] }, { originalEvent: { type: 'click' } });
    rotation.stop();
    rotation.stop();
    assert.equal(rotation.isRunning(), false);
    assert.equal(queued.size, 0);
    assert.equal(map.stopCount, 0, 'a queued rotation has no active ease to stop');
    assert.deepEqual(changes, [true, false]);
    flush();
    map.finish();
    assert.deepEqual(map.center, { lng: 126, lat: 24 });
    assert.equal(map.eases.length, 2);
});

test('pause stops its own ease without requeue and resume uses the current center', () => {
    const { map, rotation, queued, changes, flush } = setup();
    rotation.start();
    flush();
    rotation.stop();
    assert.equal(map.stopCount, 1);
    assert.equal(queued.size, 0, 'the stopped ease cannot trigger a follow-on segment');
    map.emit('moveend', { overviewRotation: true });
    flush();
    assert.equal(map.eases.length, 1);
    map.center = { lng: 126, lat: 24 };
    rotation.start();
    flush();
    assert.deepEqual(map.eases[1].options.center, [162, 24]);
    assert.deepEqual(changes, [true, false, true]);
});
