'use strict';
(() => {
    const root = document.getElementById('familyHierarchy');
    if (!root) return;
    const CARD_W = 270, CARD_H = 126, HALF_W = CARD_W / 2, HALF_H = CARD_H / 2;
    const ns = 'http://www.w3.org/2000/svg';
    let edges = [];
    try { edges = JSON.parse(document.getElementById('familyHierarchyData').textContent); } catch (_) {}
    if (!Array.isArray(edges)) edges = [];
    const stages = [...root.querySelectorAll('.family-stage')];
    const cardById = new Map([...root.querySelectorAll('.family-person-card')].map(card => [card.dataset.personId,card]));
    function path(svg, points, kind, label) {
        if (points.length < 2) return;
        const line = document.createElementNS(ns,'path');
        line.setAttribute('d',points.map((p,i)=>(i?'L':'M')+p[0]+' '+p[1]).join(' '));
        line.setAttribute('class','family-link-'+kind);
        if(label) { const title=document.createElementNS(ns,'title');title.textContent=label;line.append(title); }
        svg.append(line);
    }
    function endpoint(c){return {id:c.dataset.personId,x:Number(c.dataset.x),y:Number(c.dataset.y)};}
    // Route long vertical connections through a vacant horizontal gutter.
    // The top/bottom stubs sit in the inter-generation lane, never inside cards.
    function channel(cards,x,y1,y2,width) {
        const lo=Math.min(y1,y2),hi=Math.max(y1,y2);
        const blocked=cards.filter(c=>c.y+HALF_H>lo&&c.y-HALF_H<hi);
        const candidate=[x,30,width-30];
        blocked.forEach(c=>candidate.push(c.x-HALF_W-12,c.x+HALF_W+12));
        return candidate.filter(v=>v>=20&&v<=width-20&&blocked.every(c=>Math.abs(v-c.x)>HALF_W+5))
            .sort((a,b)=>Math.abs(a-x)-Math.abs(b-x))[0] ?? 30;
    }
    function downward(svg,cards,p,c,label,width,conflict=false) {
        const kind=conflict?'conflict':'parent';
        const start=p.y+HALF_H,end=c.y-HALF_H;
        if(end<=start) {
            // Inconsistent/cyclic relationship: take an exterior lane, never
            // draw a line through one of the person cards.
            const side=channel(cards,Math.min(p.x,c.x)-HALF_W-24,p.y,c.y,width);
            path(svg,[[p.x,p.y+HALF_H],[p.x,p.y+HALF_H+16],[side,p.y+HALF_H+16],[side,c.y-HALF_H-16],[c.x,c.y-HALF_H-16],[c.x,c.y-HALF_H]],kind,label);
            return;
        }
        const top=start+16,bottom=end-16;
        if (c.y-p.y <= 240) {
            const middle=(start+end)/2;
            path(svg,[[p.x,start],[p.x,middle],[c.x,middle],[c.x,end]],kind,label);
        } else {
            const lane=channel(cards,c.x,top,bottom,width);
            path(svg,[[p.x,start],[p.x,top],[lane,top],[lane,bottom],[c.x,bottom],[c.x,end]],kind,label);
        }
    }
    function lateral(svg,cards,a,b,kind,label,width) {
        const left=a.x<=b.x?a:b,right=a.x<=b.x?b:a;
        if (a.y===b.y && right.x-left.x>=CARD_W && !cards.some(c=>c.id!==a.id&&c.id!==b.id&&c.y===a.y&&c.x>left.x&&c.x<right.x)) {
            path(svg,[[left.x+HALF_W,left.y],[right.x-HALF_W,right.y]],kind,label);return;
        }
        if(a.y===b.y) {
            const lane=a.y-HALF_H-12;
            path(svg,[[a.x,a.y-HALF_H],[a.x,lane],[b.x,lane],[b.x,b.y-HALF_H]],kind,label);return;
        }
        const lane=channel(cards,(a.x+b.x)/2,a.y-HALF_H-12,b.y-HALF_H-12,width);
        path(svg,[[a.x,a.y-HALF_H],[a.x,a.y-HALF_H-12],[lane,a.y-HALF_H-12],[lane,b.y-HALF_H-12],[b.x,b.y-HALF_H-12],[b.x,b.y-HALF_H]],kind,label);
    }
    const stageByPerson = new Map([...cardById].map(([id,card])=>[id,card.closest('.family-stage')]));
    const edgesByStage = new Map(stages.map(stage=>[stage,[]]));
    for (const edge of edges) {
        const stage = stageByPerson.get(String(edge.from));
        if (stage && stage === stageByPerson.get(String(edge.to))) edgesByStage.get(stage).push(edge);
    }
    for (const stage of stages) {
        const svg=stage.querySelector('.family-tree-svg'),cards=[...stage.querySelectorAll('.family-person-card')].map(endpoint);
        const points=new Map(cards.map(c=>[c.id,c])),width=Number(stage.dataset.width);
        const unique=new Set(),parents=new Map(),lateralEdges=[];
        for (const e of edgesByStage.get(stage)) {
            const a=points.get(String(e.from)),b=points.get(String(e.to));
            if(!a||!b)continue;
            if(a.id===b.id) {
                if(e.kind==='parents'&&e.layout_conflict) {
                    const x=a.x+HALF_W+20;
                    path(svg,[[a.x+HALF_W,a.y],[x,a.y],[x,a.y-HALF_H-14],[a.x,a.y-HALF_H-14],[a.x,a.y-HALF_H]],'conflict','Связь требует проверки: '+(e.label||'родитель'));
                }
                continue;
            }
            const key=e.kind==='parents'?e.kind+':'+a.id+':'+b.id:e.kind+':'+[a.id,b.id].sort().join(':');
            if(unique.has(key))continue;unique.add(key);
            if(e.kind==='parents') {
                if(!parents.has(b.id))parents.set(b.id,[]);
                parents.get(b.id).push({p:a,c:b,label:e.label,conflict:!!e.layout_conflict});
            } else if(['marriages','siblings','godparents'].includes(e.kind)) lateralEdges.push({a,b,kind:e.kind,label:e.label});
        }
        // Optional lines are drawn behind the primary parent/child lines.
        lateralEdges.filter(e=>e.kind!=='marriages').forEach(e=>lateral(svg,cards,e.a,e.b,'other',e.label,width));
        for(const [id,group] of parents) {
            const child=points.get(id);
            if(group.length===2&&!group.some(e=>e.conflict)&&group[0].p.y===group[1].p.y&&child.y-group[0].p.y> CARD_H&&child.y-group[0].p.y<=240) {
                const [p1,p2]=group.map(e=>e.p),start=p1.y+HALF_H,end=child.y-HALF_H,middle=(start+end)/2;
                // Two parents share a single horizontal bar and child stem.
                path(svg,[[p1.x,start],[p1.x,middle],[p2.x,middle],[p2.x,start]],'parent','Родители');
                path(svg,[[Math.max(Math.min(child.x,Math.max(p1.x,p2.x)),Math.min(p1.x,p2.x)),middle],[child.x,middle],[child.x,end]],'parent','Родители → ребёнок');
            } else group.forEach(e=>downward(svg,cards,e.p,e.c,e.conflict?'Связь требует проверки: '+(e.label||'родитель'):e.label,width,e.conflict));
        }
        lateralEdges.filter(e=>e.kind==='marriages').forEach(e=>lateral(svg,cards,e.a,e.b,'spouse',e.label,width));
    }
    let zoom=1;
    const zoomLabel=document.getElementById('familyZoomValue'),out=document.getElementById('familyZoomOut'),inside=document.getElementById('familyZoomIn');
    function setZoom(value,preserve=true) {
        const next=Math.max(.35,Math.min(1.5,Math.round(value*100)/100));
        for(const stage of stages){
            const shell=stage.parentElement,viewport=shell.parentElement,ratio=next/zoom;
            const centerX=(viewport.scrollLeft+viewport.clientWidth/2)*ratio-viewport.clientWidth/2;
            stage.style.transform='scale('+next+')';
            shell.style.width=Number(stage.dataset.width)*next+'px';
            shell.style.height=Number(stage.dataset.height)*next+'px';
            if(preserve)viewport.scrollLeft=Math.max(0,centerX);
        }
        zoom=next;zoomLabel.textContent=Math.round(zoom*100)+'%';out.disabled=zoom<=.35;inside.disabled=zoom>=1.5;
    }
    out.addEventListener('click',()=>setZoom(zoom-.15));
    inside.addEventListener('click',()=>setZoom(zoom+.15));
    document.getElementById('familyFit').addEventListener('click',()=>{
        const available=stages.map(s=>s.parentElement.parentElement.clientWidth/Number(s.dataset.width));
        setZoom(Math.min(1,...available),false);
        stages.forEach(s=>s.parentElement.parentElement.scrollLeft=0);
    });
    document.getElementById('familyExtraLinks').addEventListener('change',e=>root.classList.toggle('family-show-extra',e.target.checked));
    const find=document.getElementById('familyFind'),findButton=document.getElementById('familyFindButton');
    find.addEventListener('change',()=>findButton.disabled=!find.value);
    findButton.addEventListener('click',()=>{
        const card=cardById.get(find.value);if(!card)return;
        root.querySelectorAll('.family-highlight').forEach(c=>c.classList.remove('family-highlight'));
        card.classList.add('family-highlight');
        card.scrollIntoView({block:'center',inline:'center',behavior:matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'});
        card.focus({preventScroll:true});
    });
    // Default to legible cards, with native horizontal scrolling on a phone.
    setZoom(1,false);
})();
