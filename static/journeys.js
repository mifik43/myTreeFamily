(() => {
    const city = document.querySelector('#city');
    const points = new Map(journeys.points.map((p, i) => [p.city, {...p, id: i + 1}]));
    const mapNode = document.querySelector('#map');
    const label = p => p.city + (p.born ? ' · ' + p.born : '');
    function filter() {
        for (const [selector, counter] of [['[data-origin]', '#move-count'], ['[data-birth]', '#born-count']]) {
            let count = 0;
            document.querySelectorAll(selector).forEach(item => {
                item.hidden = !!city.value && !Object.values(item.dataset).includes(city.value);
                if (!item.hidden) count++;
            });
            document.querySelector(counter).textContent = count;
        }
    }
    function choose(name) {
        city.value = name;
        filter();
    }
    city.addEventListener('change', filter);
    function diagram() {
        if (journeys.interactive) {
            document.querySelector('#map-title').textContent = 'Схема городов';
            document.querySelector('#map-status').textContent = 'Карта недоступна. Показана схема без географического масштаба.';
        }
        const nodes = [...points.values()].map(p => ({id: p.id, label: label(p)}));
        const edges = journeys.edges.map(e => ({
            from: points.get(e.origin).id, to: points.get(e.destination).id,
            arrows: e.actual ? 'to' : '', dashes: !e.actual, width: e.actual ? 3 : 1,
            color: e.actual ? '#29947c' : '#bf8a4c', label: e.count > 1 ? String(e.count) : ''
        }));
        const network = new vis.Network(mapNode, {nodes, edges}, {
            nodes: {shape: 'box', color: '#d9eae9', margin: 12, font: {color: '#153f37'}, widthConstraint: {maximum: 190}},
            physics: {barnesHut: {springLength: 220, avoidOverlap: 1}},
            edges: {font: {background: '#eaf3ef', color: '#153f37'}},
            interaction: {hover: true, zoomView: true}
        });
        network.on('click', e => choose(e.nodes.length ? journeys.points[e.nodes[0] - 1].city : ''));
        city.addEventListener('change', () => network.selectNodes(city.value ? [points.get(city.value).id] : []));
    }
    const located = [...points.values()].filter(p => p.coords);
    if (!journeys.interactive || !located.length || !window.ymaps) return diagram();
    ymaps.ready(() => {
        const map = new ymaps.Map('map', {center: located[0].coords, zoom: 8, controls: ['zoomControl']});
        for (const edge of journeys.edges) {
            const line = [points.get(edge.origin).coords, points.get(edge.destination).coords];
            if (line.some(v => !v)) continue;
            map.geoObjects.add(new ymaps.Polyline(line, {}, {
                strokeColor: edge.actual ? '#186353' : '#ad6933', strokeWidth: 3,
                strokeStyle: edge.actual ? 'solid' : 'dash', strokeEndStyle: edge.actual ? 'arrow' : 'none'
            }));
        }
        for (const p of located) {
            const safe = document.createElement('span');
            safe.textContent = label(p);
            const marker = new ymaps.Placemark(p.coords, {iconCaption: safe.innerHTML}, {iconColor: '#186353'});
            marker.events.add('click', () => choose(p.city));
            map.geoObjects.add(marker);
        }
        function fit() {
            if (located.length > 1) map.setBounds(map.geoObjects.getBounds(), {checkZoomRange: true, zoomMargin: 32});
        }
        fit();
        city.addEventListener('change', () => {
            const point = points.get(city.value);
            if (point?.coords) map.setCenter(point.coords, 9);
            else fit();
        });
    });
})();
