from random import Random
from types import SimpleNamespace

from family_layout import COLUMN, ROW, family_layout


def people(*birth_years):
    return {i: SimpleNamespace(id=i, surname='Test', name=str(i), birth_year=year,
                               birth_month=None, birth_day=None)
            for i, year in enumerate(birth_years, 1)}


def edge(a, b, kind='parents'):
    return {'from': a, 'to': b, 'kind': kind}


def verify_hierarchy(result, expected_ids):
    coords = result['positions']
    assert set(coords) == set(expected_ids)
    assert len({(p['x'], p['y']) for p in coords.values()}) == len(coords)
    for connection in result['edges']:
        a, b = coords[connection['from']], coords[connection['to']]
        if connection['kind'] == 'parents' and not connection.get('layout_conflict'):
            assert a['component'] == b['component']
            assert a['y'] + ROW <= b['y']
    for component in result['components']:
        members = [p for p in coords.values() if p['component'] == component['index']]
        assert component['size'] == len(members)
        assert component['min_x'] == min(p['x'] for p in members)
        assert component['max_x'] == max(p['x'] for p in members)
        assert component['min_y'] == min(p['y'] for p in members)
        assert component['max_y'] == max(p['y'] for p in members)
    for a, b in zip(result['components'], result['components'][1:]):
        assert a['max_x'] + COLUMN < b['min_x']


def test_generations_coparents_siblings_and_disconnected_branches():
    members = people(1890, 1895, 1920, 1922, 1950, 1953, 1990, 1880, 1920, None)
    links = [edge(1, 3), edge(2, 3), edge(1, 4), edge(2, 4),
             edge(1, 2, 'marriages'), edge(3, 5), edge(4, 6), edge(5, 7),
             edge(8, 9), edge(3, 4, 'siblings'), edge(3, 10, 'godparents')]
    result = family_layout(members, links)
    verify_hierarchy(result, members)
    positions = result['positions']
    assert positions[1]['y'] == positions[2]['y']
    assert abs(positions[1]['x'] - positions[2]['x']) == COLUMN
    assert positions[3]['generation'] == positions[4]['generation'] == 1
    assert positions[7]['generation'] == 3
    assert positions[8]['component'] != positions[1]['component']
    assert positions[10]['component'] not in {positions[8]['component'], positions[1]['component']}
    assert result['issues'] == 0
    assert family_layout(dict(reversed(list(members.items()))), reversed(links))['positions'] == positions


def test_coparent_constraints_take_parent_order_over_bad_marriage_or_sibling():
    members = people(1900, 1920, 1940, 1945, 1980)
    links = [edge(1, 2), edge(2, 3), edge(3, 5), edge(4, 5),
             edge(1, 3, 'marriages'), edge(2, 3, 'siblings')]
    result = family_layout(members, links)
    verify_hierarchy(result, members)
    assert result['positions'][3]['y'] == result['positions'][4]['y']
    assert result['positions'][1]['y'] < result['positions'][3]['y']
    assert result['issues'] == 0  # No fabricated parent-cycle warning.


def test_parent_cycles_reported_no_person_disappears_or_cross_tree_link():
    members = people(1900, 1930, 1950, 1980, None)
    result = family_layout(members, [edge(1, 2), edge(2, 3), edge(3, 1),
                                     edge(3, 4), edge(5, 5), edge(1, 999), edge(999, 2)])
    verify_hierarchy(result, members)
    assert result['issues'] == 4
    assert {e['from'] for e in result['edges'] if e.get('layout_conflict')} == {1, 2, 3, 5}
    assert result['positions'][4]['generation'] > result['positions'][3]['generation']
    assert len(result['edges']) == 5


def test_large_imported_family_does_not_recurse():
    members = people(*([None] * 1300))
    links = [edge(i, i + 1) for i in range(1, 1300)]
    result = family_layout(members, links)
    assert result['positions'][1300]['generation'] == 1299
    assert result['issues'] == 0
    verify_hierarchy(result, members)


def test_parent_dag_remains_strict_with_many_horizontal_relations():
    for seed in range(10):
        rng = Random(seed)
        members = people(*range(1900, 1940))
        links = [edge(a, b) for a in range(1, 41) for b in range(a + 1, 41) if rng.random() < .045]
        links += [edge(*rng.sample(range(1, 41), 2), kind=rng.choice(['marriages', 'siblings']))
                  for _ in range(30)]
        result = family_layout(members, links)
        verify_hierarchy(result, members)
        assert result['issues'] == 0


def test_empty_tree():
    assert family_layout({}, []) == dict(positions={}, components=[], issues=0, edges=[])



def test_graph_extra_inferred_sibling_edges_dont_change_tree_positions():
    members = people(1900, 1920, 1940, 1945, 1948, 1980)
    links = [edge(1, 2), edge(1, 3), edge(1, 4), edge(2, 4), edge(1, 5), edge(5, 6)]
    inferred = [{**edge(a, b, 'siblings'), 'inferred': True} for a,b in [(2,3),(2,4),(2,5),(3,4),(3,5),(4,5)]]
    assert family_layout(members, links)['positions'] == family_layout(members, links + inferred)['positions']
