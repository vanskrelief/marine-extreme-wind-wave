/* Rotate only the camera. A completed turn segment schedules the next one. */
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    root.GlobeRotation = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
    function create(map, {
        onChange = () => {},
        requestFrame = callback => requestAnimationFrame(callback),
        cancelFrame = id => cancelAnimationFrame(id),
        speed = 4,
        segment = 36,
    } = {}) {
        let running = false;
        let easing = false;
        let nextFrame = null;

        function step() {
            nextFrame = null;
            if (!running) return;
            const center = map.getCenter();
            const longitude = ((center.lng + segment + 180) % 360 + 360) % 360 - 180;
            easing = true;
            map.easeTo({
                center: [longitude, center.lat],
                duration: segment / speed * 1000,
                easing: progress => progress,
                essential: true,
            }, { overviewRotation: true });
        }

        map.on('moveend', event => {
            if (!event?.overviewRotation) return;
            easing = false;
            if (running && nextFrame === null) nextFrame = requestFrame(step);
        });

        return {
            start() {
                if (running) return;
                running = true;
                nextFrame = requestFrame(step);
                onChange(true);
            },
            stop() {
                if (!running) return;
                running = false;
                if (nextFrame !== null) cancelFrame(nextFrame);
                nextFrame = null;
                if (easing) map.stop();
                easing = false;
                onChange(false);
            },
            isRunning: () => running,
        };
    }

    return { create };
});
