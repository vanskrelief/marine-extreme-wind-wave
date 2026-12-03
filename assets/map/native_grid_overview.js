/* MapLibre custom layer for published half-degree fields. */
(function (root, factory) {
    const api = factory();
    if (typeof module === 'object' && module.exports) module.exports = api;
    root.NativeGridOverview = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function () {
    const width = 720;
    const height = 361;
    const valueMaximum = 4094;
    const mercatorLimit = 85.0511287798066;

    function worldAtlas(samples, grid) {
        const {latitude, longitude} = grid;
        if (samples.length !== latitude.length * longitude.length) {
            throw new Error('Invalid native grid frame dimensions');
        }
        const rows = latitude.map(lat => 180 - Math.round(2 * lat));
        const columns = longitude.map(lon => ((Math.round(2 * lon) % width) + width) % width);
        const atlas = new Uint16Array(width * height).fill(65534);
        for (let y = 0; y < rows.length; y++) {
            const sourceRow = y * columns.length;
            const worldRow = rows[y] * width;
            for (let x = 0; x < columns.length; x++) {
                atlas[worldRow + columns[x]] = samples[sourceRow + x];
            }
        }
        return atlas;
    }

    // The mesh follows MapLibre's globe, while the native cells are sampled independently.
    function globeMesh() {
        const latitudes = [];
        for (let lat = -90; lat <= 90; lat++) {
            if (lat === -85) latitudes.push(-mercatorLimit);
            if (lat === 86) latitudes.push(mercatorLimit);
            latitudes.push(lat);
        }
        const rowWidth = 361;
        const vertices = new Float32Array(latitudes.length * rowWidth * 2);
        const indices = new Uint32Array((latitudes.length - 1) * (rowWidth - 1) * 6);
        let vertex = 0;
        let index = 0;
        latitudes.forEach((lat, row) => {
            for (let column = 0; column < rowWidth; column++) {
                vertices[vertex++] = column - 180;
                vertices[vertex++] = lat;
                if (row === 0 || column === 0) continue;
                const corner = row * rowWidth + column;
                indices[index++] = corner - rowWidth - 1;
                indices[index++] = corner - rowWidth;
                indices[index++] = corner - 1;
                indices[index++] = corner - 1;
                indices[index++] = corner - rowWidth;
                indices[index++] = corner;
            }
        });
        return { vertices, indices };
    }

    function palettePixels(scale, encodingLimit) {
        const stops = scale.stops.map(([value, color]) => {
            const rgb = Number.parseInt(color.slice(1), 16);
            return { value, channels: [(rgb >> 16) & 255, (rgb >> 8) & 255, rgb & 255] };
        });
        const maximum = stops.at(-1).value;
        const pixels = new Uint8Array(4096 * 4);
        let right = 1;
        for (let code = 0; code <= valueMaximum; code++) {
            const value = Math.min(maximum, code * encodingLimit / valueMaximum);
            while (right < stops.length - 1 && value >= stops[right].value) right++;
            const low = stops[right - 1];
            const high = stops[right];
            const blend = scale.mode === 'step' ? 0 : (value - low.value) / (high.value - low.value);
            const offset = code * 4;
            for (let channel = 0; channel < 3; channel++) {
                pixels[offset + channel] = Math.round(low.channels[channel] + blend * (high.channels[channel] - low.channels[channel]));
            }
            pixels[offset + 3] = 255;
        }
        return pixels;
    }

    const fragmentShader = `#version 300 es
precision highp float;
precision highp int;
uniform highp usampler2D u_values;
uniform sampler2D u_palette;
uniform float u_opacity;
uniform float u_pixel_ratio;
uniform bool u_physical_only;
in vec2 v_cell;
out vec4 out_color;
void main() {
    ivec2 cell = ivec2(floor(v_cell + 0.5));
    cell = ivec2((cell.x + 720) % 720, clamp(cell.y, 0, 360));
    uint encoded = texelFetch(u_values, cell, 0).r;
    if (encoded == 65534u) discard;
    vec2 pixel = floor(gl_FragCoord.xy / u_pixel_ratio);
    if (encoded == 65535u) {
        vec3 ink = mod(pixel.x - pixel.y, 8.0) < 2.0
            ? vec3(155.0, 168.0, 179.0) : vec3(71.0, 85.0, 98.0);
        out_color = vec4(ink / 255.0 * 0.88, 0.88);
        return;
    }
    uint value = encoded & 4095u;
    vec3 rgb = texelFetch(u_palette, ivec2(int(value & 255u), int(value >> 8u)), 0).rgb;
    if (!u_physical_only && (encoded & 32768u) != 0u) {
        vec2 position = fract(v_cell + 0.5);
        vec2 edgeDistance = min(position, 1.0 - position);
        vec2 cellPerPixel = max(fwidth(v_cell) * u_pixel_ratio, vec2(0.001));
        vec2 edge = (1.0 - smoothstep(vec2(0.25), vec2(0.8), edgeDistance / cellPerPixel)) *
                    (1.0 - smoothstep(vec2(0.15), vec2(0.35), cellPerPixel));
        float hatch = max(edge.x * step(4.0, mod(pixel.y, 7.0)), edge.y * step(4.0, mod(pixel.x, 7.0)));
        rgb = mix(rgb, vec3(0.95, 0.75, 0.84), 0.035 + 0.60 * hatch);
    }
    out_color = vec4(rgb * u_opacity, u_opacity);
}`;

    function vertexShader({ define, vertexShaderPrelude }) {
        return `#version 300 es
precision highp float;
${define}
${vertexShaderPrelude}
layout(location = 0) in vec2 a_longitude_latitude;
uniform float u_world_wrap;
out vec2 v_cell;
void main() {
    vec2 ll = radians(a_longitude_latitude);
    float limit = radians(${mercatorLimit});
    float mercatorLat = clamp(ll.y, -limit, limit);
    vec2 mercator = vec2(a_longitude_latitude.x / 360.0 + 0.5 + u_world_wrap,
                        0.5 - log(tan(PI * 0.25 + mercatorLat * 0.5)) / (2.0 * PI));
    v_cell = vec2(2.0 * a_longitude_latitude.x, 180.0 - 2.0 * a_longitude_latitude.y);
#ifdef GLOBE
    float latitudeFactor = cos(ll.y);
    vec3 sphere = vec3(sin(ll.x) * latitudeFactor, sin(ll.y), cos(ll.x) * latitudeFactor);
    gl_Position = interpolateProjection(mercator, sphere, 0.0);
#else
    gl_Position = projectTile(mercator);
#endif
}`;
    }

    function compileShader(gl, type, source) {
        const shader = gl.createShader(type);
        if (!shader) throw new Error('Unable to create native grid shader');
        gl.shaderSource(shader, source);
        gl.compileShader(shader);
        if (gl.getShaderParameter(shader, gl.COMPILE_STATUS)) return shader;
        const message = gl.getShaderInfoLog(shader);
        gl.deleteShader(shader);
        throw new Error(`Unable to compile native grid shader: ${message}`);
    }

    function compileProgram(gl, shaderData) {
        const program = gl.createProgram();
        if (!program) throw new Error('Unable to create native grid program');
        let vertex, fragment;
        try {
            vertex = compileShader(gl, gl.VERTEX_SHADER, vertexShader(shaderData));
            fragment = compileShader(gl, gl.FRAGMENT_SHADER, fragmentShader);
            gl.attachShader(program, vertex);
            gl.attachShader(program, fragment);
            gl.linkProgram(program);
            if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
                throw new Error(`Unable to link native grid program: ${gl.getProgramInfoLog(program)}`);
            }
            const uniforms = {};
            for (const name of ['u_projection_matrix', 'u_projection_fallback_matrix', 'u_projection_clipping_plane',
                'u_projection_transition', 'u_world_wrap', 'u_values', 'u_palette', 'u_opacity', 'u_pixel_ratio', 'u_physical_only']) {
                uniforms[name] = gl.getUniformLocation(program, name);
            }
            return { program, uniforms };
        } catch (error) {
            gl.deleteProgram(program);
            throw error;
        } finally {
            if (vertex) gl.deleteShader(vertex);
            if (fragment) gl.deleteShader(fragment);
        }
    }

    function setTextureParameters(gl) {
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MIN_FILTER, gl.NEAREST);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_MAG_FILTER, gl.NEAREST);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_S, gl.CLAMP_TO_EDGE);
        gl.texParameteri(gl.TEXTURE_2D, gl.TEXTURE_WRAP_T, gl.CLAMP_TO_EDGE);
    }

    function create(onFailure = () => {}) {
        let map, resources, frame, uploadedSamples, uploadedScale, uploadedEncodingLimit;
        let visible = true;
        let opacity = 0.86;
        let failed = false;
        const programs = new Map();

        function release(gl) {
            if (resources && !gl.isContextLost()) {
                if (resources.mesh) gl.deleteVertexArray(resources.mesh);
                if (resources.vertices) gl.deleteBuffer(resources.vertices);
                if (resources.indices) gl.deleteBuffer(resources.indices);
                if (resources.values) gl.deleteTexture(resources.values);
                if (resources.palette) gl.deleteTexture(resources.palette);
                for (const { program } of programs.values()) gl.deleteProgram(program);
            }
            resources = uploadedSamples = uploadedScale = uploadedEncodingLimit = undefined;
            programs.clear();
        }

        function fail(gl, error) {
            if (failed || gl.isContextLost()) return;
            failed = true;
            release(gl);
            // Let MapLibre finish drawing before the caller restores the ordinary field layers.
            queueMicrotask(() => onFailure(error));
        }

        function initialize(gl) {
            if (typeof gl.createVertexArray !== 'function') throw new Error('Native grid overview requires WebGL 2');
            const { vertices, indices } = globeMesh();
            resources = { count: indices.length };
            resources.mesh = gl.createVertexArray();
            resources.vertices = gl.createBuffer();
            resources.indices = gl.createBuffer();
            resources.values = gl.createTexture();
            resources.palette = gl.createTexture();
            if (!resources.mesh || !resources.vertices || !resources.indices || !resources.values || !resources.palette) {
                throw new Error('Unable to allocate native grid buffers or textures');
            }
            gl.bindVertexArray(resources.mesh);
            gl.bindBuffer(gl.ARRAY_BUFFER, resources.vertices);
            gl.bufferData(gl.ARRAY_BUFFER, vertices, gl.STATIC_DRAW);
            gl.enableVertexAttribArray(0);
            gl.vertexAttribPointer(0, 2, gl.FLOAT, false, 0, 0);
            gl.bindBuffer(gl.ELEMENT_ARRAY_BUFFER, resources.indices);
            gl.bufferData(gl.ELEMENT_ARRAY_BUFFER, indices, gl.STATIC_DRAW);
            gl.bindVertexArray(null);

            gl.activeTexture(gl.TEXTURE0);
            gl.bindTexture(gl.TEXTURE_2D, resources.values);
            setTextureParameters(gl);
            gl.texStorage2D(gl.TEXTURE_2D, 1, gl.R16UI, width, height);
            gl.activeTexture(gl.TEXTURE1);
            gl.bindTexture(gl.TEXTURE_2D, resources.palette);
            setTextureParameters(gl);
            gl.texStorage2D(gl.TEXTURE_2D, 1, gl.RGBA8, 256, 16);
        }

        function upload(gl) {
            gl.activeTexture(gl.TEXTURE0);
            gl.bindTexture(gl.TEXTURE_2D, resources.values);
            if (uploadedSamples !== frame.samples) {
                gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, width, height, gl.RED_INTEGER, gl.UNSIGNED_SHORT, frame.samples);
                uploadedSamples = frame.samples;
            }
            gl.activeTexture(gl.TEXTURE1);
            gl.bindTexture(gl.TEXTURE_2D, resources.palette);
            if (uploadedScale !== frame.scale || uploadedEncodingLimit !== frame.encodingLimit) {
                gl.texSubImage2D(gl.TEXTURE_2D, 0, 0, 0, 256, 16, gl.RGBA, gl.UNSIGNED_BYTE,
                    palettePixels(frame.scale, frame.encodingLimit));
                uploadedScale = frame.scale;
                uploadedEncodingLimit = frame.encodingLimit;
            }
        }

        function draw(gl, shaderData, projection) {
            if (!resources) initialize(gl);
            let compiled = programs.get(shaderData.variantName);
            if (!compiled) {
                compiled = compileProgram(gl, shaderData);
                programs.set(shaderData.variantName, compiled);
            }
            upload(gl);
            const { uniforms, program } = compiled;
            gl.useProgram(program);
            gl.uniformMatrix4fv(uniforms.u_projection_matrix, false, projection.mainMatrix);
            gl.uniformMatrix4fv(uniforms.u_projection_fallback_matrix, false, projection.fallbackMatrix);
            gl.uniform4fv(uniforms.u_projection_clipping_plane, projection.clippingPlane);
            gl.uniform1f(uniforms.u_projection_transition, projection.projectionTransition);
            gl.uniform1f(uniforms.u_opacity, opacity);
            gl.uniform1f(uniforms.u_pixel_ratio, map.getPixelRatio());
            gl.uniform1i(uniforms.u_physical_only, frame.physicalOnly ? 1 : 0);
            gl.uniform1i(uniforms.u_values, 0);
            gl.uniform1i(uniforms.u_palette, 1);
            gl.bindVertexArray(resources.mesh);
            if (shaderData.variantName !== 'globe' && map.getRenderWorldCopies()) {
                const canvas = map.getCanvas();
                const pixelsPerWorld = 512 * Math.pow(2, map.getZoom());
                const radius = Math.ceil(Math.hypot(canvas.clientWidth, canvas.clientHeight) / (2 * pixelsPerWorld));
                const center = Math.floor((map.getCenter().lng + 180) / 360);
                for (let wrap = center - radius; wrap <= center + radius; wrap++) {
                    gl.uniform1f(uniforms.u_world_wrap, wrap);
                    gl.drawElements(gl.TRIANGLES, resources.count, gl.UNSIGNED_INT, 0);
                }
            } else {
                gl.uniform1f(uniforms.u_world_wrap, 0);
                gl.drawElements(gl.TRIANGLES, resources.count, gl.UNSIGNED_INT, 0);
            }
            gl.bindVertexArray(null);
        }

        function onContextLost() {
            resources = uploadedSamples = uploadedScale = uploadedEncodingLimit = undefined;
            programs.clear();
        }

        return {
            id: 'native-grid-overview',
            type: 'custom',
            renderingMode: '2d',
            onAdd(owner) {
                map = owner;
                map.on('webglcontextlost', onContextLost);
            },
            onRemove(owner, gl) {
                owner.off('webglcontextlost', onContextLost);
                release(gl);
                map = frame = undefined;
            },
            render(gl, input) {
                if (!visible || !frame || failed || gl.isContextLost()) return;
                try {
                    draw(gl, input.shaderData, input.defaultProjectionData);
                } catch (error) {
                    fail(gl, error);
                }
            },
            setFrame(samples, scale, physicalOnly, encodingLimit = scale.stops.at(-1)[0]) {
                if (!(samples instanceof Uint16Array) || samples.length !== width * height) {
                    throw new Error('Invalid native grid frame dimensions');
                }
                frame = { samples, scale, physicalOnly, encodingLimit };
                map?.triggerRepaint();
            },
            setVisible(next) {
                if (visible === next) return;
                visible = next;
                map?.triggerRepaint();
            },
            setOpacity(next) {
                if (opacity === next) return;
                opacity = next;
                map?.triggerRepaint();
            },
        };
    }

    return { create, worldAtlas };
});
