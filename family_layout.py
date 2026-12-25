"""Deterministic, read-only pedigree layout shared by both family views.

Parent constraints take precedence over all horizontal relations. A spouse,
co-parent or sibling may share a generation only if collapsing that relation
does not create a cycle in the parent DAG. Corrupt parent cycles are condensed
and reported, not deleted or allowed to hide people.
"""
from collections import defaultdict
from itertools import combinations
from heapq import heappop, heappush

COLUMN = 330
ROW = 210
GAP = 420


def _person_key(person):
    # Missing dates never invent an age or a link.
    return (person.birth_year is None, person.birth_year or 0,
            person.birth_month or 13, person.birth_day or 32,
            (person.surname or '').casefold(), (person.name or '').casefold(), person.id)


class Groups:
    def __init__(self, ids):
        self.parent = {i: i for i in ids}

    def find(self, i):
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.parent[max(a, b)] = min(a, b)
        return min(a, b)


def _strong_components(ids, outgoing, incoming):
    """Iterative Kosaraju avoids recursion limits on imported long pedigrees."""
    visited, order = set(), []
    for start in sorted(ids):
        if start in visited:
            continue
        visited.add(start)
        stack = [(start, iter(sorted(outgoing[start])))]
        while stack:
            node, links = stack[-1]
            nxt = next(links, None)
            if nxt is None:
                order.append(node)
                stack.pop()
            elif nxt not in visited:
                visited.add(nxt)
                stack.append((nxt, iter(sorted(outgoing[nxt]))))
    membership = {}
    for start in reversed(order):
        if start in membership:
            continue
        stack, members = [start], []
        membership[start] = start
        while stack:
            node = stack.pop()
            members.append(node)
            for nxt in incoming[node]:
                if nxt not in membership:
                    membership[nxt] = start
                    stack.append(nxt)
        leader = min(members)
        for node in members:
            membership[node] = leader
    return membership


def _reachable(start, end, links):
    seen = {start}
    todo = [start]
    while todo:
        node = todo.pop()
        for nxt in links[node]:
            if nxt == end:
                return True
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return False


def family_layout(people, raw_edges):
    """Return coordinates (card centers), components and annotated edges.

    Input people must already be filtered by tree/access/search. All endpoints
    outside that set are discarded defensively. Repeated parent edges do not
    alter constraints. Numeric IDs are stable tie-breakers, not generation IDs.
    """
    people = dict(people)
    ids = set(people)
    key = lambda i: _person_key(people[i])
    edges = [dict(e) for e in raw_edges if e['from'] in ids and e['to'] in ids]
    outgoing = {i: set() for i in ids}
    incoming = {i: set() for i in ids}
    connected = Groups(ids)
    couples = set()
    sibling_pairs = set()
    for edge in edges:
        a, b = edge['from'], edge['to']
        if edge['kind'] == 'parents':
            outgoing[a].add(b)
            incoming[b].add(a)
            connected.union(a, b)
        elif edge['kind'] == 'marriages':
            if a != b:
                couples.add(tuple(sorted((a, b))))
            connected.union(a, b)
        elif edge['kind'] == 'siblings':
            if a != b and not edge.get('inferred'):
                sibling_pairs.add(tuple(sorted((a, b))))
            connected.union(a, b)
    # The two recorded parents of one child share a horizontal family block
    # even without a marriage record. This is not a fabricated marriage.
    coparents = {pair for links in incoming.values() for pair in combinations(sorted(links), 2)}
    scc = _strong_components(ids, outgoing, incoming)
    groups = Groups(ids)
    for i, representative in scc.items():
        groups.union(i, representative)
    dag_out = {g: set() for g in set(scc.values())}
    dag_in = {g: set() for g in dag_out}
    for a in ids:
        for b in outgoing[a]:
            ga, gb = groups.find(a), groups.find(b)
            if ga != gb:
                dag_out[ga].add(gb)
                dag_in[gb].add(ga)

    def align(a, b):
        a, b = groups.find(a), groups.find(b)
        if a == b:
            return
        if _reachable(a, b, dag_out) or _reachable(b, a, dag_out):
            return  # Parent ordering always wins.
        new, old = min(a, b), max(a, b)
        predecessors = dag_in[new] | dag_in[old]
        successors = dag_out[new] | dag_out[old]
        for pred in predecessors:
            dag_out[pred].discard(old)
            dag_out[pred].add(new)
        for succ in successors:
            dag_in[succ].discard(old)
            dag_in[succ].add(new)
        dag_in[new], dag_out[new] = predecessors, successors
        del dag_in[old], dag_out[old]
        groups.union(new, old)

    # Prefer parental pairs, then actual marriages, then sibling alignment.
    for pair_set in (coparents, couples, sibling_pairs):
        for a, b in sorted(pair_set):
            align(a, b)
    # Shared parent also establishes siblings if explicit sibling edges were
    # omitted for readability. A linear chain avoids constructing a clique.
    for parent in sorted(ids):
        siblings = sorted(outgoing[parent], key=key)
        for a, b in zip(siblings, siblings[1:]):
            align(a, b)

    rank = dict.fromkeys(dag_out, 0)
    indegree = {i: len(preds) for i, preds in dag_in.items()}
    heap = []
    for i, degree in indegree.items():
        if degree == 0:
            heappush(heap, i)
    while heap:
        a = heappop(heap)
        for b in sorted(dag_out[a]):
            rank[b] = max(rank[b], rank[a] + 1)
            indegree[b] -= 1
            if indegree[b] == 0:
                heappush(heap, b)
    generations = {i: rank[groups.find(i)] for i in ids}

    components = defaultdict(list)
    for i in ids:
        components[connected.find(i)].append(i)
    ordered_components = sorted(components.values(), key=lambda c: (min(map(key, c)), -len(c)))
    horizontal = defaultdict(set)
    for a, b in sorted(coparents | couples):
        if generations[a] == generations[b]:
            horizontal[a].add(b)
            horizontal[b].add(a)

    positions, bounds = {}, []
    cursor = 0
    for index, component in enumerate(ordered_components):
        rows = defaultdict(list)
        for i in sorted(component, key=key):
            rows[generations[i]].append(i)
        # Disconnected horizontal families act as blocks. Walk marriage/
        # co-parent links so a simple couple is always adjacent.
        blocks = {}
        for level, row in rows.items():
            remaining = set(row)
            result = []
            for i in row:
                if i not in remaining:
                    continue
                members = {i}
                todo = [i]
                while todo:
                    p = todo.pop()
                    for neighbor in horizontal[p]:
                        if neighbor not in members:
                            members.add(neighbor)
                            todo.append(neighbor)
                start = min(members, key=lambda p: (len(horizontal[p]), key(p)))
                block, seen, todo = [], set(), [start]
                while todo:
                    p = todo.pop()
                    if p in seen:
                        continue
                    seen.add(p)
                    block.append(p)
                    todo.extend(sorted(horizontal[p] - seen, key=key, reverse=True))
                remaining.difference_update(members)
                result.append(block)
            blocks[level] = result

        # Barycentric sweeps: order whole horizontal blocks by actual parents
        # and children to reduce crossovers, using dates for ties.
        def centers():
            result = {}
            for level, row in blocks.items():
                flat = [i for block in row for i in block]
                for n, i in enumerate(flat):
                    result[i] = n - (len(flat) - 1) / 2
            return result

        for sweep in range(4):
            coords = centers()
            down = sweep % 2 == 0
            neighbors = incoming if down else outgoing
            for level in sorted(blocks, reverse=not down):
                def ordering(block):
                    related = {r for i in block for r in neighbors[i]
                               if generations[r] != level}
                    values = [coords[r] for r in sorted(related) if r in coords]
                    center = (sum(values) / len(values) if values
                              else sum(coords[i] for i in block) / len(block))
                    return center, min(map(key, block))
                blocks[level].sort(key=ordering)
                flat = [i for block in blocks[level] for i in block]
                for n, i in enumerate(flat):
                    coords[i] = n - (len(flat) - 1) / 2

        width = max(len(row) for row in rows.values())
        component_positions = []
        for level in sorted(blocks):
            row = [i for block in blocks[level] for i in block]
            start_x = cursor + (width - len(row)) * (COLUMN // 2)
            for n, i in enumerate(row):
                pos = dict(x=start_x + n * COLUMN, y=level * ROW,
                           generation=level, component=index)
                positions[i] = pos
                component_positions.append(pos)
        bounds.append(dict(index=index, min_x=min(p['x'] for p in component_positions),
                           max_x=max(p['x'] for p in component_positions),
                           min_y=min(p['y'] for p in component_positions),
                           max_y=max(p['y'] for p in component_positions), size=len(component)))
        cursor += (width - 1) * COLUMN + COLUMN + GAP

    issues = 0
    for edge in edges:
        if edge['kind'] == 'parents':
            a, b = edge['from'], edge['to']
            if generations[a] >= generations[b]:
                edge['layout_conflict'] = True
                issues += 1
    return dict(positions=positions, components=bounds, issues=issues, edges=edges)
