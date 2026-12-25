// Отдельный холст сохраняет все узлы, даже если на экране видна лишь часть графа.
async function graphPng() {
    const ids = visibleIds();
    const withPortraits = themePicker.value === 'portraits';
    const print = themePicker.value === 'print';
    const highlighted = new Set(ancestors);
    const points = network.getPositions(ids);
    const drawn = nodes.get(ids).map(({title, ...node}) => ({...node, ...points[node.id]}));
    const lines = edges.get().filter(edge => !edge.hidden).map(({title, ...edge}) => edge);
    let left = Infinity, top = Infinity, right = -Infinity, bottom = -Infinity;
    for (const id of ids) {
        const box = network.getBoundingBox(id);
        left = Math.min(left, box.left);
        right = Math.max(right, box.right);
        top = Math.min(top, box.top);
        bottom = Math.max(bottom, box.bottom);
    }
    const w = Math.max(580, right - left + 140);
    const h = Math.max(240, bottom - top + 110);
    // Ограничиваем память на телефонах и в больших деревьях.
    const scale = Math.min(2.5, 5400 / Math.max(w, h), Math.sqrt(9000000 / (w * h)));
    const width = Math.max(1200, Math.ceil(w * scale));
    const height = Math.max(540, Math.ceil(h * scale));
    const header = 158;
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height + header;
    const ctx = canvas.getContext('2d');
    ctx.fillStyle = print ? '#fff' : '#f8faf6';
    ctx.fillRect(0, 0, width, canvas.height);
    ctx.fillStyle = print ? '#fff' : '#153f37';
    ctx.fillRect(0, 0, width, header);
    ctx.fillStyle = print ? '#111' : '#fff';
    ctx.font = 'bold 46px Georgia, serif';
    ctx.fillText(graph.name, 50, 67, width - 100);
    ctx.fillStyle = print ? '#333' : '#c9e8d9';
    ctx.font = '29px sans-serif';
    const caption = document.querySelector('#graph-title').textContent.trim();
    const filter = connections ? connections.selectedOptions[0].textContent : '';
    ctx.fillText([caption, filter, 'Персон · ' + ids.length].filter(Boolean).join('     /     '),
        50, 119, width - 100);

    if (withPortraits) {
        const remaining = ids.values();
        await Promise.all(Array.from({length: 6}, async () => {
            for (const id of remaining) await loadPortrait(peopleById.get(id))?.ready;
        }));
    }
    const stage = document.createElement('div');
    const ratio = window.devicePixelRatio || 1;
    stage.style.cssText = 'position:fixed;left:-20000px;top:0;pointer-events:none';
    stage.style.width = Math.ceil(width / ratio) + 'px';
    stage.style.height = Math.ceil(height / ratio) + 'px';
    document.body.append(stage);
    let copy;
    try {
        copy = new vis.Network(stage, {
            nodes: drawn, edges: lines
        }, {...graphStyle, autoResize: false, physics: false, layout: {improvedLayout: false}});
        copy.on('beforeDrawing', context => drawFamilyConnectors(context, copy, lines));
        copy.on('afterDrawing', context => decorateCards(context, copy, ids, withPortraits, highlighted));
        copy.moveTo({position: {x: (left + right) / 2, y: (top + bottom) / 2}, scale: scale / ratio});
        copy.redraw();
        ctx.drawImage(stage.querySelector('canvas'), 0, header, width, height);
    } finally {
        if (copy) copy.destroy();
        stage.remove();
    }
    return new Promise((resolve, reject) => canvas.toBlob(
        blob => blob ? resolve(blob) : reject(new Error()), 'image/png'));
}

document.querySelector('#download-graph').onclick = async function () {
    const status = document.querySelector('#export-status');
    this.disabled = true;
    status.textContent = 'Готовим PNG…';
    try {
        const blob = await graphPng();
        const link = document.createElement('a');
        link.download = 'family-' + graph.tree + '-' + graph.mode + '.png';
        link.href = URL.createObjectURL(blob);
        document.body.append(link);
        link.click();
        link.remove();
        setTimeout(() => URL.revokeObjectURL(link.href), 60000);
        status.textContent = 'PNG готов.';
    } catch {
        status.textContent = 'Не удалось создать PNG. Попробуйте выбрать меньшую ветвь.';
    } finally {
        this.disabled = false;
    }
};
