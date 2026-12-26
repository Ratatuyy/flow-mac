from itertools import pairwise

import pytest

from flow.viewing_trace import ViewingTrace


@pytest.mark.parametrize("local", [True, False])
def test_paused_session_keeps_active_time_and_real_observation_clocks(local):
    trace = ViewingTrace()

    def tick(at, rate, paused=False):
        trace.observe(dict(input_speed=rate if local else None, paused=paused),
                      dict(source="local" if local else "cloud", speed=None if local else rate), at)

    for i in range(60):
        tick(i, i)
    assert not trace.paused and trace.window()[0] == 0
    tick(60, 0)
    assert trace.window()[0] == 60 and not trace.paused
    before = trace.window()
    tick(61, 99, True)
    tick(650, 80, True)
    assert trace.paused and trace.window() == before
    tick(800, 100)
    period, start, readings = trace.window()
    assert not trace.paused and (period, start, trace.span) == (60, 1, 61)
    assert [r.at for r in readings[-2:]] == [60, 800]
    assert [r.rate for r in readings[-2:]] == [0, 100]
    trace.period = 0
    tick(801, 110)
    assert trace.window()[0] == 0 and trace.window()[2][0].at == 0


def test_idle_player_without_rate_continues_at_zero_after_resume():
    trace = ViewingTrace()
    local = {"source": "local"}
    trace.observe({}, local, 0)
    assert not trace.window()[2]
    trace.observe({"input_speed": 40}, local, 1)
    trace.observe({"paused": True}, local, 2)
    trace.observe({"idle": True}, local, 100)
    assert not trace.paused
    assert [p.rate for p in trace.window()[2]] == [40, 0]


def test_long_viewing_is_bounded_with_recent_detail_and_early_peak():
    trace = ViewingTrace()
    for i in range(25000):
        trace.observe({}, {"speed": 25000 if i == 42 else i}, i)
    for seconds in (60, 600, 3600, 0):
        trace.period = seconds
        period, start, points = trace.window()
        assert period == seconds and len(points) <= 145
        assert points[0].elapsed == start and points[-1].elapsed == 24999
        if seconds == 0:
            assert max(p.rate for p in points) == 25000
        assert all(a.elapsed < b.elapsed for a, b in pairwise(points))
