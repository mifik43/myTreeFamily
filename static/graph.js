const personalLayout = graph.mode === 'all';
function initialPositions() {
    if (personalLayout) {
        let local = {};
        try {
            local = JSON.parse(localStorage.getItem(graph.key)) || {};
        } catch { /* Хранилище браузера отключено или повреждено. */ }
        return {...local, ...graph.positions};
    }
    const rows = new Map();
    for (const node of graph.nodes) {
        if (!rows.has(node.generation)) rows.set(node.generation, []);
        rows.get(node.generation).push(node.id);
    }
    const coords = {};
    for (const [generation, ids] of rows) {
        const y = generation * (graph.mode === 'ancestors' ? -170 : 170);
        ids.forEach((id, i) => {
            coords[id] = {x: (i - (ids.length - 1) / 2) * 295, y};
        });
    }
    return coords;
}
const themePicker = document.querySelector('#graph-theme');
const detailsButton = document.querySelector('#details');
const peopleById = new Map(graph.nodes.map(person => [person.id, person]));
const portraits = new Map();
const ancestors = new Set();
const folded = new Set();
let hiddenPeople = new Set();
let redrawFrame;
const parents = new Map();
const children = new Map();
for (const edge of graph.edges) {
    if (edge.kind !== 'parents') continue;
    if (!parents.has(edge.to)) parents.set(edge.to, []);
    if (!children.has(edge.from)) children.set(edge.from, []);
    parents.get(edge.to).push(edge.from);
    children.get(edge.from).push(edge.to);
}

function ageText(n) {
    if (n == null) return '';
    const ending = n % 100 >= 11 && n % 100 <= 14 ? 'лет'
        : n % 10 === 1 ? 'год' : [2, 3, 4].includes(n % 10) ? 'года' : 'лет';
    return n + ' ' + ending;
}
function appearance(p) {
    const portrait = themePicker.value === 'portraits';
    const print = themePicker.value === 'print';
    const detailed = detailsButton.getAttribute('aria-pressed') === 'true';
    const dates = p.death_date ? (p.birth_date || '?') + ' – ' + p.death_date : p.birth_date;
    const age = ageText(p.age);
    const label = [p.full_name, [p.relation, p.death_date && age ? '† ' + age : age].filter(Boolean).join(' · ')];
    if (detailed) label.push(dates, p.city);
    if (folded.has(p.id)) label.push('＋ Ветвь свёрнута');
    const fill = print ? '#fff' : p.gender === 'M' ? '#e5f3ee' : '#fff1df';
    return {
        id: p.id, label: label.filter(Boolean).join('\n'),
        margin: {left: portrait ? 70 : 14, right: 14, top: 12, bottom: 12},
        heightConstraint: {minimum: portrait ? 50 : 34},
        widthConstraint: {minimum: portrait ? 142 : 130, maximum: 180},
        color: {background: fill, border: print ? '#333' : '#81a495',
            highlight: {background: '#ffe9a8', border: '#ab7418'},
            hover: {background: fill, border: '#186353'}}
    };
}

// Миниатюры запрашиваются только для видимых карточек и выгружаемой части схемы.
function loadPortrait(p) {
    if (!p.portrait) return;
    if (!portraits.has(p.id)) {
        const image = new Image();
        const ready = new Promise(resolve => {
            image.onload = image.onerror = () => {
                resolve();
                if (!redrawFrame) redrawFrame = requestAnimationFrame(() => {
                    redrawFrame = null;
                    network.redraw();
                });
            };
        });
        portraits.set(p.id, {image, ready});
        image.src = p.portrait;
    }
    return portraits.get(p.id);
}
function decorateCards(ctx, chart, ids, withPortraits, highlighted) {
    ctx.save();
    ctx.font = 'bold 16px sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    const transform = ctx.getTransform();
    for (const id of ids) {
        if (!withPortraits && !highlighted.has(id)) continue;
        const box = chart.getBoundingBox(id);
        if (!box || box.right * transform.a + transform.e < 0 ||
            box.left * transform.a + transform.e > ctx.canvas.width ||
            box.bottom * transform.d + transform.f < 0 ||
            box.top * transform.d + transform.f > ctx.canvas.height) continue;
        if (highlighted.has(id)) {
            ctx.beginPath();
            ctx.roundRect(box.left + 6, box.top + 6, box.right - box.left - 12, box.bottom - box.top - 12, 10);
            ctx.strokeStyle = withPortraits || themePicker.value !== 'print' ? '#17845f' : '#111';
            ctx.lineWidth = 3;
            ctx.stroke();
        }
        if (!withPortraits) continue;
        const p = peopleById.get(id);
        const x = box.left + 44, y = (box.top + box.bottom) / 2;
        const image = loadPortrait(p)?.image;
        ctx.save();
        ctx.beginPath();
        ctx.arc(x, y, 24, 0, Math.PI * 2);
        ctx.clip();
        if (image?.naturalWidth) {
            const side = Math.min(image.naturalWidth, image.naturalHeight);
            ctx.drawImage(image, (image.naturalWidth - side) / 2, (image.naturalHeight - side) / 2,
                side, side, x - 24, y - 24, 48, 48);
        } else {
            ctx.fillStyle = p.gender === 'M' ? '#276253' : '#88543e';
            ctx.fillRect(x - 24, y - 24, 48, 48);
            ctx.fillStyle = '#fff';
            ctx.fillText(p.initials, x, y + 1);
        }
        ctx.restore();
    }
    ctx.restore();
}

const positions = initialPositions();
const nodes = new vis.DataSet(graph.nodes.map(node => {
    const saved = positions[node.id];
    const title = document.createElement('span');
    title.textContent = [node.full_name, node.birth_date, node.death_date, node.city].filter(Boolean).join(' · ');
    const style = {...appearance(node), title};
    if (saved && Number.isFinite(saved.x) && Number.isFinite(saved.y)) {
        Object.assign(style, {x: saved.x, y: saved.y, physics: false});
    }
    return style;
}));
const edges = new vis.DataSet(graph.edges.map((edge, id) => ({...edge, id})));
const graphStyle = {
    nodes: {shape: 'box', shapeProperties: {borderRadius: 9},
        borderWidth: 1.5, borderWidthSelected: 3, font: {size: 16, color: '#183d36'}},
    edges: {font: {size: 12, align: 'middle', color: '#183d36', strokeColor: '#f5f7f4', strokeWidth: 5},
        color: '#71978a', width: 1.6, smooth: personalLayout ? {type: 'continuous', roundness: .2}
            : {type: 'cubicBezier', forceDirection: 'vertical', roundness: .55}}
};
const network = new vis.Network(document.querySelector('#mynetwork'), {nodes, edges}, {
    ...graphStyle,
    layout: {improvedLayout: !graph.nodes.some(node => positions[node.id])},
    interaction: {hover: true, tooltipDelay: 200},
    physics: {enabled: personalLayout, barnesHut: {springLength: 245, avoidOverlap: 0.8},
        stabilization: {iterations: 250}}
});
const layoutStatus = document.querySelector('#layout-status');
let saving = Promise.resolve();
const pending = new Map();
function persist(reset = false) {
    layoutStatus.textContent = 'Сохраняем…';
    saving = saving.then(async () => {
        if (!reset && pending.size === 0) return;
        const changes = [...pending.values()];
        try {
            const response = await fetch(graph.save, {
                method: 'POST',
                headers: {'Content-Type': 'application/json', 'X-CSRFToken': csrfToken},
                body: JSON.stringify({tree: graph.tree, reset, positions: changes})
            });
            if (!response.ok || response.redirected || !(await response.json()).saved) throw Error();
            if (reset) {
                try { localStorage.removeItem(graph.key); } catch {}
                location.reload();
                return;
            }
            for (const change of changes) {
                if (pending.get(change.id) === change) pending.delete(change.id);
            }
            layoutStatus.textContent = pending.size ? 'Сохраняем…' : 'Сохранено в аккаунте.';
        } catch {
            layoutStatus.textContent = 'Сохранение не удалось. Проверьте подключение и активное дерево.';
            document.querySelector('#reset-positions').disabled = false;
        }
    });
}
function pin(ids) {
    const coords = network.getPositions(ids);
    const changes = ids.map(id => ({id, ...coords[id]}));
    nodes.update(changes.map(item => ({...item, physics: false})));
    for (const item of changes) pending.set(item.id, item);
    persist();
}
if (personalLayout) {
    network.on('dragEnd', event => {
        if (event.nodes.length) pin(event.nodes);
    });
    document.querySelector('#save-positions').onclick = () => pin(visibleIds());
    document.querySelector('#reset-positions').onclick = function () {
        if (!confirm('Сбросить ваши позиции для всего дерева на всех устройствах?')) return;
        this.disabled = true;
        persist(true);
    };
}
function visibleIds() {
    return nodes.getIds({filter: p => !hiddenPeople.has(p.id)});
}
function fitVisible(animation = false) {
    network.fit({nodes: visibleIds(), animation});
}
network.on('afterDrawing', ctx => decorateCards(ctx, network, visibleIds(), themePicker.value === 'portraits', ancestors));
document.querySelector('#fit-graph').onclick = () => fitVisible(true);
network.on('doubleClick', event => {
    if (event.nodes.length) location.href = graph.detail.replace(/0$/, event.nodes[0]);
});

const connections = document.querySelector('#connections');
function filterEdges() {
    edges.update(graph.edges.map((edge, id) => {
        const hidden = hiddenPeople.has(edge.from) || hiddenPeople.has(edge.to) ||
            (!!connections?.value && connections.value !== edge.kind);
        const color = themePicker.value === 'print' ? '#444' : edge.color?.color || '#71978a';
        return {id, hidden, physics: !hidden, color: {color}};
    }));
}
function restyle() {
    nodes.update(graph.nodes.map(appearance));
    filterEdges();
    if (!personalLayout) fitVisible();
}
detailsButton.onclick = function () {
    const detailed = this.getAttribute('aria-pressed') !== 'true';
    this.setAttribute('aria-pressed', String(detailed));
    this.textContent = detailed ? 'Компактно' : 'Подробнее';
    restyle();
};
themePicker.onchange = restyle;
if (connections) connections.onchange = filterEdges;
filterEdges();

const foldButton = document.querySelector('#fold-branch');
const unfoldButton = document.querySelector('#unfold-all');
const direction = graph.mode === 'ancestors' ? parents : children;

// Один предок может встречаться в нескольких ветвях. Обходим все открытые пути.
function reachable(roots, links, stops = new Set()) {
    const reached = new Set(roots);
    for (const id of reached) {
        if (stops.has(id)) continue;
        for (const next of links.get(id) || []) reached.add(next);
    }
    return reached;
}
function updateSelection(id) {
    ancestors.clear();
    if (id) {
        for (const key of reachable([id], parents)) {
            if (key !== id && !hiddenPeople.has(key)) ancestors.add(key);
        }
    }
    if (foldButton) {
        foldButton.hidden = !direction.has(id);
        foldButton.textContent = folded.has(id) ? 'Развернуть ветвь' : 'Свернуть ветвь';
        unfoldButton.hidden = !folded.size;
        if (personalLayout) document.querySelector('#save-positions').textContent =
            folded.size ? 'Закрепить видимые' : 'Закрепить все';
    }
    const status = [];
    if (ancestors.size) status.push('Выделено предков · ' + ancestors.size);
    if (hiddenPeople.size) status.push('Скрыто карточек · ' + hiddenPeople.size);
    document.querySelector('#branch-status').textContent = status.join(' / ');
    network.redraw();
}
function applyFolds(id) {
    if (personalLayout) {
        hiddenPeople = new Set();
        for (const root of folded) {
            for (const child of reachable([root], children)) {
                if (child !== root && child !== id) hiddenPeople.add(child);
            }
        }
    } else {
        const shown = reachable([graph.focus], direction, folded);
        hiddenPeople = new Set(graph.nodes.filter(node => !shown.has(node.id)).map(node => node.id));
    }
    nodes.update(graph.nodes.map(p => ({...appearance(p), hidden: hiddenPeople.has(p.id)})));
    filterEdges();
    updateSelection(id);
    fitVisible();
}
if (foldButton) {
    foldButton.onclick = () => {
        const id = Number(picker.value);
        if (folded.has(id)) folded.delete(id);
        else folded.add(id);
        applyFolds(id);
    };
    unfoldButton.onclick = () => {
        folded.clear();
        applyFolds(Number(picker.value));
    };
}
const picker = document.querySelector('#graph-person');
const kinshipMe = document.querySelector('#kinship-me');
const card = document.querySelector('#open-person');
function pickPerson(id, zoom) {
    if (hiddenPeople.has(id)) {
        folded.clear();
        applyFolds(id);
    } else updateSelection(id);
    picker.value = id || '';
    card.hidden = !id;
    if (kinshipMe) {
        const url = new URL(kinshipMe.dataset.url, location.href);
        kinshipMe.hidden = !id || Number(url.searchParams.get('focus')) === id;
        url.searchParams.set('target', id);
        kinshipMe.href = url.href;
    }
    if (!id) {
        network.unselectAll();
        return;
    }
    card.href = graph.detail.replace(/0$/, id);
    network.selectNodes([id], false);
    if (zoom) network.focus(id, {scale: 1.15, animation: {duration: 300}});
}
network.on('click', event => pickPerson(event.nodes[0], false));
picker.onchange = () => pickPerson(Number(picker.value), true);
const findMe = document.querySelector('#find-me');
if (findMe) findMe.onclick = () => pickPerson(Number(findMe.dataset.id), true);
if (graph.focus) {
    pickPerson(graph.focus, personalLayout);
    if (personalLayout) network.once('stabilized', () => {
        if (Number(picker.value) === graph.focus) pickPerson(graph.focus, true);
    });
}

function zoomBy(factor) {
    network.moveTo({scale: Math.min(4, Math.max(.02, network.getScale() * factor)),
        animation: {duration: 160}});
}
document.querySelector('#zoom-in').onclick = () => zoomBy(1.35);
document.querySelector('#zoom-out').onclick = () => zoomBy(1 / 1.35);
const expand = document.querySelector('#expand-graph');
expand.onclick = () => {
    const expanded = document.body.classList.toggle('graph-expanded');
    expand.setAttribute('aria-pressed', String(expanded));
    expand.textContent = expanded ? 'Свернуть' : 'На весь экран';
    requestAnimationFrame(() => {
        network.redraw();
        fitVisible();
    });
};
document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && document.body.classList.contains('graph-expanded')) expand.click();
});
