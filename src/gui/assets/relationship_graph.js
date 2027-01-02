/**
 * 3D view of the Graph tab. The data comes from src/services/relationship_graph.py,
 * the controls from src/gui/tabs/graph.py. The 3D library (graph3d.vendor.js) is
 * loaded when the tab is opened for the first time.
 */
(function() {
    const COLORS = {
        up: '#45c97c', down: '#ff6a5e', neutral: '#8ea1ac', accent: '#1fb4ec', warning: '#e5b04a',
        company: '#338ced', etf: '#9887ef', sector: '#cfdae0', topic: '#d28e05', news: '#8ea1ac',
    };
    // Checked for color blindness on the dark background; names and the panel tell groups apart as well
    const GROUPS = ['#338ced', '#e76624', '#00a888', '#d28e05', '#e24d8b', '#0aac23', '#9887ef', '#eb6263'];
    const KINDS = { company: 'Company', etf: 'Fund', sector: 'Sector', topic: 'Topic', news: 'Article' };
    const MAX_LABELS = 60; // of these, the ones that do not cover each other
    const PLAY_SECONDS = 20;
    const SETTLE_MS = 6000; // how long the layout moves after a change
    const IDLE_MS = 3000;   // drawing goes on this long after the last movement of the pointer
    const calm = window.matchMedia('(prefers-reduced-motion: reduce)').matches;

    let library = null;     // promise of the 3D library
    let graph = null;       // the 3D view
    let data = null;        // last answer of the server
    let view = {};          // state of the controls
    const nodes = new Map(); // drawn nodes by id; they keep their position when data is reloaded
    let near = new Map();   // ids of the neighbours that are drawn
    let hovered = null;
    let drawn = '';         // what the layout was made for
    let moment = null;      // end of the timeline, null for now
    let playing = null;
    let fitted = false;
    let onScreen = true;    // the tab is open
    let awakeUntil = 0;
    let sleepTimer = null;
    let refreshed = false;  // the data is new, the drawn objects may show old values

    const byId = id => document.getElementById(id);
    const end = side => (typeof side === 'object' ? side.id : side);
    const send = (id, props) => window.dash_clientside.set_props(id, props);

    function message(text) {
        const box = byId('graph-message');
        if (box) box.textContent = text;
    }

    function loadLibrary() {
        library = library || new Promise((resolve, reject) => {
            const version = document.querySelector('meta[name="app-version"]')?.content || '';
            const script = document.createElement('script');
            script.src = `/assets/graph3d.vendor.js?v=${version}`;
            script.onload = () => resolve(window.Graph3D);
            script.onerror = () => { library = null; reject(new Error('3D library not loaded')); };
            document.head.append(script);
        });
        return library;
    }

    /** Draws for a while. A still picture needs no new frames, which would keep the computer busy. */
    function wake(duration = IDLE_MS) {
        if (!graph || !onScreen) return;
        awakeUntil = Math.max(awakeUntil, performance.now() + duration);
        if (sleepTimer) return;
        graph.resumeAnimation();
        sleepTimer = setTimeout(doze, duration);
    }

    function doze() {
        const left = awakeUntil - performance.now();
        if (left > 0) {
            sleepTimer = setTimeout(doze, left);
            return;
        }
        declutter();
        sleep();
    }

    function sleep() {
        clearTimeout(sleepTimer);
        sleepTimer = null;
        awakeUntil = 0;
        graph.pauseAnimation();
    }

    /* ----- Colors ----- */

    function rgb(hex) {
        return [1, 3, 5].map(start => parseInt(hex.slice(start, start + 2), 16));
    }

    function mix(from, to, share) {
        const [a, b] = [rgb(from), rgb(to)];
        return '#' + a.map((value, i) => Math.round(value + (b[i] - value) * share).toString(16).padStart(2, '0')).join('');
    }

    function fade(hex, alpha) {
        return `rgba(${rgb(hex).join(',')},${alpha})`;
    }

    /** Gray for no effect, to green or red for a strong one. */
    function signed(value) {
        return mix(COLORS.neutral, value < 0 ? COLORS.down : COLORS.up, Math.min(1, Math.abs(value || 0) / 0.6));
    }

    function isMuted(id) {
        if (view.path) return !view.path.nodes.has(id);
        if (view.shock) return !(id in view.shock);
        const center = hovered || view.selected;
        return Boolean(center && near.has(center)) && id !== center && !near.get(center).has(id);
    }

    function nodeColor(node) {
        if (isMuted(node.id)) return '#2a3343';
        if (view.shock) return node.id === view.selected ? COLORS.warning : signed(view.shock[node.id] * 1.5);
        let color = COLORS[node.kind] || COLORS.company;
        if (view.color === 'sentiment' && node.kind !== 'topic' && node.sentiment != null) color = signed(node.sentiment);
        if (view.color === 'group' && node.kind !== 'topic') color = GROUPS[node.group] || COLORS.neutral;
        // Old news fade
        return mix('#3a4558', color, node.kind === 'sector' ? 1 : 0.35 + 0.65 * Math.sqrt(node.fresh || 0));
    }

    // Links of the same color are drawn together, so a few shades are much faster than many
    const shade = value => Math.round((value || 0) * 10) / 10;

    function linkColor(link) {
        const [source, target] = [end(link.source), end(link.target)];
        if (isMuted(source) || isMuted(target)) return fade('#3a515e', 0.12);
        const center = hovered || view.selected;
        const touched = view.path ? view.path.links.has(linkKey(link)) : source === center || target === center;
        if (view.path && !touched) return fade('#3a515e', 0.12);
        const alpha = touched ? 0.95 : shade(0.25 + 0.5 * link.strength);
        if (link.kind === 'relation') return fade(signed(shade(link.effect)), Math.max(alpha, 0.8));
        if (link.kind === 'correlation') {
            return fade(link.broken ? COLORS.warning : link.sign < 0 ? '#e76624' : '#7f9cf5', alpha);
        }
        if (link.kind === 'article') return fade(signed(shade(link.effect)), alpha * 0.7);
        if (link.kind === 'topic') return fade(COLORS.topic, alpha * 0.6);
        if (link.kind === 'sector') return fade('#657a86', touched ? 0.7 : 0.22);
        return fade(link.new ? COLORS.accent : COLORS.neutral, alpha);
    }

    const linkKey = link => [end(link.source), end(link.target), link.kind, link.type || null].join('|');

    /* ----- Nodes ----- */

    function size(node) {
        if (node.kind === 'news') return 0.6;
        if (node.kind === 'sector') return 10;
        return 1.5 + 2.5 * Math.sqrt(node.mentions || 0);
    }

    function radius(node) {
        return 3 * Math.cbrt(size(node));
    }

    /** A flat ring around a node that always faces the viewer. */
    function ring(distance, thickness, color, pulse) {
        const { Mesh, MeshBasicMaterial, TorusGeometry } = window.Graph3D;
        const mesh = new Mesh(new TorusGeometry(distance, thickness, 6, 36),
            new MeshBasicMaterial({ color, transparent: true, opacity: 0.9 }));
        mesh.onBeforeRender = (renderer, scene, camera) => {
            mesh.quaternion.copy(camera.quaternion);
            if (pulse && !calm) mesh.scale.setScalar(1 + 0.25 * (1 + Math.sin(Date.now() / 300)) / 2);
        };
        return mesh;
    }

    /** Name, ring of the prediction and a pulse for an earnings surprise, added to the ball. */
    function decorate(node) {
        const { Group, SpriteText } = window.Graph3D;
        const group = new Group();
        const around = radius(node);
        if (node.kind !== 'news') {
            const label = new SpriteText(node.name.length > 26 ? `${node.name.slice(0, 25)}\u2026` : node.name);
            label.fontFace = 'Archivo, sans-serif';
            label.color = node.kind === 'company' || node.kind === 'etf' ? '#cfdae0' : '#f2f7f9';
            label.fontWeight = node.kind === 'company' || node.kind === 'etf' ? '500' : '700';
            // The same size on the screen from any distance
            label.textHeight = node.kind === 'sector' ? 0.024 : 0.019;
            label.material.sizeAttenuation = false;
            label.material.depthWrite = false;
            label.material.depthTest = false; // in front of all lines
            label.renderOrder = 10;
            label.position.y = -around;
            label.center.set(0.5, 1.2);
            node.label = label;
            group.add(label);
        }
        const direction = node.prediction?.direction;
        node.rings = [];
        if (direction === 'up' || direction === 'down') node.rings.push(ring(around * 1.35, 0.35, COLORS[direction]));
        if (node.surprise) node.rings.push(ring(around * 1.6, 0.25, COLORS.warning, true));
        node.rings.forEach(mesh => group.add(mesh));
        showLabel(node);
        return group;
    }

    function showLabel(node) {
        node.rings?.forEach(mesh => { mesh.visible = !isMuted(node.id); });
        if (!node.label) return;
        const center = hovered || view.selected;
        const related = center && (node.id === center || near.get(center)?.has(node.id));
        // 0: no label; of two that cover each other, the higher one stays
        node.labelRank = view.path ? (view.path.nodes.has(node.id) ? 3 : 0)
            : view.shock ? (node.id in view.shock ? 1 + Math.abs(view.shock[node.id]) : 0)
            : node.id === center ? 4 : related ? 2
            : node.prominent && !isMuted(node.id) ? 1 : 0;
        if (!node.labelRank) node.label.visible = false;
    }

    /** Hides labels that would cover a more important one; runs while the view may move. */
    function declutter() {
        const canvas = byId('graph-canvas');
        if (!graph || !sleepTimer || !canvas?.offsetParent || document.hidden) return;
        const camera = graph.camera();
        const pixels = canvas.clientHeight / (2 * Math.tan(camera.fov * Math.PI / 360));
        const drawnNodes = graph.graphData().nodes.filter(node => node.labelRank && node.x !== undefined);
        const placed = [];
        drawnNodes.sort((a, b) => b.labelRank - a.labelRank || size(b) - size(a)).forEach(node => {
            const at = graph.graph2ScreenCoords(node.x, node.y - radius(node), node.z || 0);
            const [width, height] = [node.label.scale.x * pixels, node.label.scale.y * pixels];
            const box = [at.x - width / 2, at.y, at.x + width / 2, at.y + height * 1.2];
            const free = placed.every(other => box[2] < other[0] || box[0] > other[2] || box[3] < other[1] || box[1] > other[3]);
            node.label.visible = free;
            if (free) placed.push(box);
        });
    }

    function tooltip(title, lines) {
        // Headlines come from the web: text only, never HTML
        const box = document.createElement('div');
        box.className = 'graph-tooltip';
        const heading = document.createElement('strong');
        heading.textContent = title;
        box.append(heading);
        lines.filter(Boolean).forEach(line => {
            const row = document.createElement('div');
            row.textContent = line;
            box.append(row);
        });
        return box;
    }

    const plus = value => `${value > 0 ? '+' : ''}${value.toFixed(2)}`;

    function nodeTooltip(node) {
        return tooltip(node.name, [
            KINDS[node.kind] + (node.source ? `, ${node.source}` : ''),
            node.kind !== 'news' && `${node.mentions} articles`,
            node.sentiment != null && node.mentions > 0 && `Sentiment ${plus(node.sentiment)}`,
            node.prediction && `Prediction ${node.prediction.horizon}: ${node.prediction.direction}, ${plus(node.prediction.expected)}%`,
            node.surprise && `Earnings ${node.surprise.toFixed(1)} times the usual surprise`,
            node.contradiction && 'The price moves against the news',
            node.doubtful && 'The fact check found contradictions',
        ]);
    }

    function linkTooltip(link) {
        const names = `${link.source.name} ${link.kind === 'relation' ? '\u2192' : '/'} ${link.target.name}`;
        const text = {
            news: () => `${link.count} shared articles${link.new ? ', new this week' : ''}`,
            topic: () => `${link.count} articles on this topic`,
            sector: () => 'Sector',
            article: () => link.effect != null && `Sentiment ${plus(link.effect)}`,
            correlation: () => `Correlation ${plus(link.strength * link.sign)}`
                + (link.recent != null ? `, last 20 sessions ${plus(link.recent)}` : ''),
            relation: () => link.type.replaceAll('_', ' ') + (link.effect != null ? `, effect ${plus(link.effect)}` : ''),
        }[link.kind]();
        return tooltip(names, [text, link.mechanism]);
    }

    /* ----- What is drawn ----- */

    /** Nodes and links that pass the filters, up to the moment of the timeline. */
    function select() {
        const layers = new Set(view.layers);
        const hiddenKinds = { news: 'article', topic: 'topic', etf: 'etf', sector: 'sector' };
        const until = moment ?? Infinity;
        const allowed = new Map(data.nodes.filter(node => {
            if (hiddenKinds[node.kind] && !layers.has(hiddenKinds[node.kind])) return false;
            if (node.first && node.first > until) return false;
            if (view.sector && (node.kind === 'company' || node.kind === 'etf')) return node.sector === view.sector;
            return !(view.sector && node.kind === 'sector') || node.id === view.sector;
        }).concat(view.path ? data.nodes.filter(node => view.path.nodes.has(node.id)) : []).map(node => [node.id, node]));
        let links = data.links.filter(link => view.path?.links.has(linkKey(link)) || layers.has(link.kind)
            && allowed.has(link.source) && allowed.has(link.target)
            && !(link.first > until)
            && (link.kind === 'sector' || link.kind === 'article' || link.strength >= view.strength));
        if (view.focus && !view.path && view.selected && allowed.has(view.selected)) {
            let around = new Set([view.selected]);
            for (let step = 0; step < view.focus; step++) {
                const next = new Set(around);
                links.forEach(link => {
                    // A sector would pull in all of its companies
                    if (link.kind === 'sector' && step > 0) return;
                    if (around.has(link.source)) next.add(link.target);
                    if (around.has(link.target)) next.add(link.source);
                });
                around = next;
            }
            links = links.filter(link => around.has(link.source) && around.has(link.target));
            allowed.forEach((_, id) => { if (!around.has(id)) allowed.delete(id); });
        }
        const linked = new Set(links.filter(link => link.kind !== 'sector').flatMap(link => [link.source, link.target]));
        const withCompany = new Set(links.filter(link => link.kind === 'sector').map(link => link.target));
        allowed.forEach((node, id) => {
            // Without news of its own, a node is only worth showing for its connections
            const needed = node.mentions && !['topic', 'news', 'sector'].includes(node.kind);
            if (!needed && !linked.has(id) && !withCompany.has(id) && id !== view.selected && !view.path?.nodes.has(id)) allowed.delete(id);
        });
        links = links.filter(link => allowed.has(link.source) && allowed.has(link.target));
        return { shown: [...allowed.values()], links };
    }

    function refresh() {
        if (!graph) return;
        graph.nodeColor(graph.nodeColor()).linkColor(graph.linkColor())
            .linkDirectionalArrowColor(graph.linkDirectionalArrowColor());
        nodes.forEach(showLabel);
        wake();
    }

    /** What the ball, label and rings of a node are made from. */
    const looks = node => [node.name, node.kind, size(node), node.prediction?.direction, Boolean(node.surprise)].join('|');

    function update() {
        if (!graph || !data) return null;
        const { shown, links } = select();
        const ids = new Set(shown.map(node => node.id));
        near = new Map(shown.map(node => [node.id, new Set()]));
        links.forEach(link => {
            near.get(link.source).add(link.target);
            near.get(link.target).add(link.source);
        });
        const prominent = new Set([...shown].filter(node => node.kind !== 'news')
            .sort((a, b) => size(b) + 8 * (b.bridge || 0) - size(a) - 8 * (a.bridge || 0))
            .slice(0, MAX_LABELS).map(node => node.id));
        const layout = JSON.stringify([shown.map(node => node.id), links.map(link => [link.source, link.target, link.kind, link.type])]);
        const changed = layout !== drawn;
        let restyled = false;
        const objects = shown.map(node => {
            const known = nodes.get(node.id) || {};
            restyled = restyled || (known.id !== undefined && looks(known) !== looks(node));
            // A new node appears next to one it is connected with
            if (known.x === undefined) {
                const anchor = [...near.get(node.id)].map(id => nodes.get(id)).find(other => other?.x !== undefined);
                if (anchor) ['x', 'y', 'z'].forEach(axis => { known[axis] = anchor[axis] + (Math.random() - 0.5) * 20; });
            }
            Object.assign(known, node, { prominent: prominent.has(node.id) });
            nodes.set(node.id, known);
            return known;
        });
        nodes.forEach((_, id) => { if (!ids.has(id) && !data.nodes.some(node => node.id === id)) nodes.delete(id); });
        if (changed) {
            drawn = layout;
            // Only links between the same two nodes need a curve to be told apart: it is rebuilt in every frame
            const pair = link => [link.source, link.target].sort().join('|');
            const between = new Map();
            links.forEach(link => between.set(pair(link), (between.get(pair(link)) || 0) + 1));
            graph.graphData({
                nodes: objects, links: links.map(link => ({ ...link, shared: between.get(pair(link)) > 1 })),
            });
            wake(SETTLE_MS + IDLE_MS);
        } else if (refreshed) {
            // The same layout with new numbers: keep every position
            const current = new Map(links.map(link => [linkKey(link), link]));
            graph.graphData().links.forEach(link => {
                const { source, target, ...values } = current.get(linkKey(link));
                Object.assign(link, values);
            });
        }
        if (refreshed) {
            refreshed = false;
            // Setting an accessor again makes the library redraw with it
            graph.linkWidth(graph.linkWidth());
            // Drawing every name anew is slow
            if (restyled) graph.nodeVal(graph.nodeVal()).nodeThreeObject(graph.nodeThreeObject());
        }
        refresh();
        message(shown.length ? '' : data.nodes.length
            ? 'Nothing matches these filters.'
            : 'No analyzed news in this period. Start the pipeline in Agent Control, or choose a longer period.');
        return `${shown.filter(node => node.kind !== 'news').length} nodes, ${links.length} connections`;
    }

    function create(library3d) {
        const canvas = byId('graph-canvas');
        graph = library3d.ForceGraph3D({ controlType: 'orbit' })(canvas)
            .backgroundColor('#0b151b').showNavInfo(false)
            .width(canvas.clientWidth).height(canvas.clientHeight)
            .nodeVal(size).nodeRelSize(3).nodeColor(nodeColor).nodeOpacity(0.95).nodeResolution(14)
            .nodeLabel(nodeTooltip).nodeThreeObjectExtend(true).nodeThreeObject(decorate)
            .linkColor(linkColor).linkOpacity(1).linkLabel(linkTooltip)
            .linkWidth(link => (link.kind === 'relation' ? 0.6 + link.strength
                : link.kind !== 'sector' && link.strength > 0.6 ? link.strength : 0))
            // Arrows and their moving dots need links of their own
            .optimizeLinkRendering(link => link.kind !== 'relation')
            .linkCurvature(link => (!link.shared ? 0 : link.kind === 'relation' ? 0.15 : link.kind === 'correlation' ? -0.15 : 0))
            .linkDirectionalArrowLength(link => (link.kind === 'relation' ? 5 : 0))
            .linkDirectionalArrowRelPos(0.85).linkDirectionalArrowColor(linkColor)
            .linkDirectionalParticles(link => (link.kind === 'relation' && !calm ? 2 : 0))
            .linkDirectionalParticleWidth(1.4).linkDirectionalParticleSpeed(0.006)
            .cooldownTime(SETTLE_MS)
            .onNodeHover(node => { hovered = node ? node.id : null; refresh(); })
            .onNodeDragEnd(() => wake(SETTLE_MS + IDLE_MS))
            .onNodeClick(node => send('graph-selected', { data: { id: node.id, at: Date.now() } }))
            .onLinkClick(link => send('graph-selected', { data: { source: end(link.source), target: end(link.target), at: Date.now() } }))
            .onBackgroundClick(() => { if (view.selected || view.pair) send('graph-selected', { data: null }); })
            .onEngineStop(() => {
                if (fitted) return;
                fitted = true;
                // Opened for one company, e.g. from its chart
                if (view.selected && !view.focus && nodes.has(view.selected)) flyTo(view.selected);
                else fit();
            });
        graph.d3Force('charge').strength(-170).distanceMax(500);
        graph.d3Force('link').distance(link => (link.kind === 'sector' ? 70 : link.kind === 'article' ? 25 : 90 - 50 * link.strength))
            .strength(link => (link.kind === 'sector' ? 0.06 : link.kind === 'article' ? 0.3 : 0.1 + 0.3 * link.strength));
        new ResizeObserver(() => {
            if (canvas.clientWidth && canvas.clientHeight) graph.width(canvas.clientWidth).height(canvas.clientHeight);
            wake();
        }).observe(canvas);
        ['pointermove', 'pointerdown', 'pointerup', 'wheel'].forEach(
            name => canvas.addEventListener(name, () => wake(), { capture: true, passive: true }));
        setInterval(declutter, 200);
        // For a look at the state from the console and from browser tests
        window.tradeMeUpGraph = graph;
    }

    function fit() {
        // Loosely connected nodes drift far out and would shrink all others
        const inner = id => near.size < 30 || (near.get(id)?.size || 0) > 2;
        wake();
        graph?.zoomToFit(calm ? 0 : 700, 20, node => inner(node.id));
    }

    /** In 2D, all nodes lie in one plane that is seen from the front. */
    function setFlat(flat) {
        if (Boolean(flat) === (graph.numDimensions() === 2)) return;
        // Forces never leave a plane by themselves
        nodes.forEach(node => { node.z = flat ? 0 : (Math.random() - 0.5) * 100; node.vz = 0; });
        graph.numDimensions(flat ? 2 : 3);
        wake(SETTLE_MS + IDLE_MS);
        const controls = graph.controls();
        controls.enableRotate = !flat;
        controls.mouseButtons.LEFT = flat ? 2 : 0; // three.js: 2 moves the view, 0 rotates it
        controls.touches.ONE = flat ? 1 : 0;
        graph.cameraPosition({ x: 0, y: 0, z: 700 }, { x: 0, y: 0, z: 0 }, 0);
        fitted = false;
        setTimeout(fit, 1200);
    }

    function flyTo(id) {
        const node = nodes.get(id);
        if (!graph || !node || node.x === undefined) return;
        wake();
        const camera = graph.cameraPosition();
        const offset = ['x', 'y', 'z'].map(axis => camera[axis] - node[axis]);
        const scale = 170 / (Math.hypot(...offset) || 1);
        if (graph.numDimensions() === 2) {
            graph.cameraPosition({ x: node.x, y: node.y, z: 260 }, { x: node.x, y: node.y, z: 0 }, calm ? 0 : 900);
            return;
        }
        graph.cameraPosition(
            { x: node.x + offset[0] * scale, y: node.y + offset[1] * scale, z: node.z + offset[2] * scale },
            { x: node.x, y: node.y, z: node.z }, calm ? 0 : 900);
    }

    /* ----- Legend and timeline ----- */

    function drawLegend() {
        const legend = byId('graph-legend');
        const rows = view.shock
            ? [['', COLORS.warning, 'Start of the shock'], ['', COLORS.up, 'Would gain'], ['', COLORS.down, 'Would lose']]
            : {
                sentiment: [['', COLORS.up, 'Good news'], ['', COLORS.down, 'Bad news'], ['', COLORS.neutral, 'Neutral']],
                group: [...new Set(data.nodes.map(node => node.group).filter(group => group != null))].sort((a, b) => a - b)
                    .map(group => ['', GROUPS[group], `Around ${largestOf(group)}`]),
                kind: ['company', 'sector', 'topic', 'etf', 'news'].map(kind => ['', COLORS[kind], KINDS[kind]]),
            }[view.color];
        const layers = new Set(view.layers);
        if (!view.shock) {
            // With the color by kind they are listed already
            if (view.color !== 'kind' && layers.has('topic')) rows.push(['', COLORS.topic, KINDS.topic]);
            rows.push(['ring', COLORS.neutral, 'Ring: predicted direction']);
            if (layers.has('news')) rows.push(['line', COLORS.neutral, 'Shared news'], ['line', COLORS.accent, 'New this week']);
            if (layers.has('correlation')) {
                rows.push(['line', '#7f9cf5', 'Move together'], ['line', '#e76624', 'Move oppositely'], ['line', COLORS.warning, 'No longer together']);
            }
            if (layers.has('relation')) {
                rows.push(['line', COLORS.up, 'Arrow: helps the other'], ['line', COLORS.down, 'Arrow: harms the other']);
            }
        }
        legend.replaceChildren(...rows.map(([shape, color, text]) => {
            const row = document.createElement('span');
            const mark = document.createElement('i');
            mark.className = shape;
            mark.style[shape === 'ring' ? 'borderColor' : 'background'] = color;
            row.append(mark, text);
            return row;
        }));
    }

    function largestOf(group) {
        return data.nodes.filter(node => node.group === group).reduce((a, b) => (size(b) > size(a) ? b : a)).name;
    }

    const momentFormat = new Intl.DateTimeFormat('en-GB', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });

    function stopPlaying() {
        clearInterval(playing);
        playing = null;
        const button = byId('graph-play');
        if (button) {
            button.firstChild.className = 'icon icon-play';
            button.setAttribute('aria-label', 'Play');
        }
    }

    function showMoment(share) {
        moment = share >= 1 ? null : data.start + (data.end - data.start) * share;
        byId('graph-moment').textContent = moment ? momentFormat.format(moment) : 'Now';
        const count = update();
        if (count) send('graph-count', { children: count });
    }

    function buildTimeline() {
        const box = byId('graph-timeline');
        if (box.childElementCount) return;
        if (window.innerWidth < 900) byId('graph-legend-box').open = false; // it would cover the graph
        const button = document.createElement('button');
        button.id = 'graph-play';
        button.type = 'button';
        button.className = 'btn btn-secondary btn-sm';
        button.append(document.createElement('i'));
        const slider = document.createElement('input');
        Object.assign(slider, { type: 'range', min: 0, max: 100, step: 1, value: 100 });
        slider.setAttribute('aria-label', 'Show the graph as of');
        const text = document.createElement('output');
        text.id = 'graph-moment';
        text.textContent = 'Now';
        box.append(button, slider, text);
        stopPlaying();
        slider.addEventListener('input', () => { stopPlaying(); showMoment(slider.value / 100); });
        button.addEventListener('click', () => {
            if (playing) return stopPlaying();
            if (slider.value >= 100) slider.value = 0;
            button.firstChild.className = 'icon icon-pause';
            button.setAttribute('aria-label', 'Pause');
            playing = setInterval(() => {
                slider.value = Number(slider.value) + 1;
                showMoment(slider.value / 100);
                if (slider.value >= 100) stopPlaying();
            }, PLAY_SECONDS * 10);
        });
    }

    /* ----- Called by Dash ----- */

    /** Draws the graph after any change of the data or the controls; returns the counts. */
    async function draw(loaded, layers, strength, sector, color, focus, selected, shock, path, flat) {
        const same = window.dash_clientside.no_update;
        if (!loaded) return same;
        if (loaded.error) {
            message('The graph could not be loaded. Check the system logs.');
            return '';
        }
        const before = view.selected;
        const focused = `${view.focus && view.selected} ${view.sector}`;
        refreshed = refreshed || data !== loaded;
        data = loaded;
        view = {
            layers: layers || [], strength: strength || 0, sector, color, focus, shock,
            selected: selected?.id || null, pair: selected?.target || null,
            path: path && {
                nodes: new Set(path.flatMap(([source, target]) => [source, target])),
                links: new Set(path.map(ends => ends.map(part => part ?? null).join('|'))),
            },
        };
        if (!graph) {
            try {
                const library3d = await loadLibrary();
                if (!graph) create(library3d);
            } catch (error) {
                graph = null;
                console.error(error);
                message('The 3D view could not start. It needs WebGL, which this browser may have turned off.');
                return '';
            }
        }
        setFlat(flat);
        buildTimeline();
        drawLegend();
        const count = update();
        if (focused !== `${view.focus && view.selected} ${view.sector}`) {
            // Other nodes are left: show them all, now and once the layout has settled
            fitted = false;
            setTimeout(fit, 600);
        } else if (view.selected && view.selected !== before) flyTo(view.selected);
        return count;
    }

    function options(loaded) {
        if (!loaded || loaded.error) return [[], [], ''];
        const byName = (a, b) => a.label.localeCompare(b.label);
        const found = loaded.nodes.filter(node => node.kind !== 'news').map(node => ({
            value: node.id, label: node.kind === 'company' || node.kind === 'etf' ? `${node.name} (${node.id})` : node.name,
        })).sort(byName);
        const sectors = loaded.nodes.filter(node => node.kind === 'sector').map(node => ({ value: node.id, label: node.name })).sort(byName);
        const { volatility, trend, risk_appetite: risk } = loaded.regime || {};
        const words = [trend && `Trend ${trend}`, volatility && `volatility ${volatility}`, risk && `risk appetite ${risk}`];
        return [found, sectors, words.filter(Boolean).join(', ').replaceAll('_', ' ')];
    }

    const chosen = id => (id ? { id, at: Date.now() } : window.dash_clientside.no_update);

    function onGoTo() {
        const { no_update: same, callback_context: context } = window.dash_clientside;
        const trigger = context.triggered[0];
        if (!trigger || !trigger.value) return same; // the list was only drawn
        const id = context.triggered_id;
        if (id.type !== 'graph-close') return chosen(id.node);
        send('graph-search', { value: null }); // or the same company could not be searched again
        return null;
    }

    /** "Show in graph" of other tabs: opens the tab with the company selected. */
    function onOpen() {
        const { no_update: same, callback_context: context } = window.dash_clientside;
        const clicked = window.tradeMeUpFreshClicks(context).pop();
        if (!clicked) return [same, same, same]; // the button was only drawn
        return ['graph', { id: clicked.symbol, at: Date.now() }, false];
    }

    function saveImage() {
        if (graph) {
            // The browser clears the picture after showing it, so draw it once more
            graph.renderer().render(graph.scene(), graph.camera());
            const link = document.createElement('a');
            link.href = graph.renderer().domElement.toDataURL('image/png');
            link.download = `graph-${new Date().toLocaleDateString('sv-SE')}.png`; // local YYYY-MM-DD
            link.click();
        }
        return window.dash_clientside.no_update;
    }

    /** Hidden, the view would keep using the graphics card. */
    function onTab(tab) {
        const context = window.dash_clientside.callback_context;
        if (context.triggered_id === 'graph-fit') {
            if (graph) fit();
            return window.dash_clientside.no_update;
        }
        onScreen = tab === 'graph';
        if (graph && onScreen) wake(SETTLE_MS + IDLE_MS); // the layout may have been interrupted
        else if (graph) {
            stopPlaying();
            sleep();
        }
        return window.dash_clientside.no_update;
    }

    window.dash_clientside = Object.assign({}, window.dash_clientside, {
        graph: { draw, options, onSearch: chosen, onGoTo, onOpen, onTab, saveImage },
    });
})();
