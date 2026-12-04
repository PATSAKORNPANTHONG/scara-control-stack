"""User-facing AND/OR guards evaluate the same saved DI expressions offline."""

import pytest

from scara_studio.sfc.contract import SFCChart, loads_chart, dumps_chart
from test_sfc_inputs_runtime import _chart_mapping, _observation, _runtime


@pytest.mark.parametrize('op', ['and', 'or'])
@pytest.mark.parametrize('image', range(4))
def test_saved_two_input_group_truth_table(op, image):
    guard = {'op': op, 'terms': [
        {'kind': 'level', 'channel': 1, 'expected': True},
        {'kind': 'level', 'channel': 2, 'expected': False},
    ]}
    chart = SFCChart.from_mapping(_chart_mapping(guard=guard))
    saved = loads_chart(dumps_chart(chart))
    runtime = _runtime(saved.to_mapping())
    runtime.start(0, 'test-session')
    snapshot = runtime.tick(1, _observation(1, 1, 1, image=image))
    terms = (bool(image & 1), not bool(image & 2))
    expected = all(terms) if op == 'and' else any(terms)
    assert snapshot.active_step_id == ('step-b' if expected else 'step-a')


@pytest.mark.parametrize('op', ['and', 'or'])
def test_group_cannot_advance_on_invalid_input(op):
    runtime = _runtime(_chart_mapping(guard={'op': op, 'terms': [
        {'kind': 'level', 'channel': 1, 'expected': True},
        {'kind': 'level', 'channel': 2, 'expected': True},
    ]}))
    runtime.start(0, 'test-session')
    snapshot = runtime.tick(1, _observation(1, 1, 1, image=3, valid=False))
    assert snapshot.active_step_id == 'step-a'


@pytest.mark.parametrize('outer,inner', [('or', 'and'), ('and', 'or')])
@pytest.mark.parametrize('image', range(8))
def test_mixed_nested_group_roundtrip_and_truth_table(outer, inner, image):
    guard = {'op': outer, 'terms': [
        {'op': inner, 'terms': [
            {'kind': 'level', 'channel': 1, 'expected': True},
            {'kind': 'level', 'channel': 2, 'expected': True},
        ]},
        {'kind': 'level', 'channel': 3, 'expected': True},
    ]}
    saved = loads_chart(dumps_chart(SFCChart.from_mapping(_chart_mapping(guard=guard))))
    runtime = _runtime(saved.to_mapping())
    runtime.start(0, 'test-session')
    snapshot = runtime.tick(1, _observation(1, 1, 1, image=image))
    values = (bool(image & 1), bool(image & 2))
    inside = all(values) if inner == 'and' else any(values)
    expected = (inside or bool(image & 4)) if outer == 'or' else (inside and bool(image & 4))
    assert snapshot.active_step_id == ('step-b' if expected else 'step-a')
