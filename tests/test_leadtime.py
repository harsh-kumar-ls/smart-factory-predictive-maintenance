from datetime import UTC, datetime, timedelta

import pytest

from smartfactory.analytics import AlertEvent, evaluate_run, lead_time_hours

T0 = datetime(2025, 1, 1, tzinfo=UTC)


def at(hours: float) -> datetime:
    return T0 + timedelta(hours=hours)


def ev(start_h: float, end_h: float | None = None) -> AlertEvent:
    return AlertEvent(at(start_h), at(end_h if end_h is not None else start_h), 1)


def test_lead_time_hours():
    assert lead_time_hours(at(100), at(148)) == pytest.approx(48.0)
    assert lead_time_hours(None, at(1)) is None


def test_detection_with_false_alarm():
    # eval from day 7 (168 h); onset at 300 h; failure at 400 h
    events = [ev(10), ev(200), ev(250, 260), ev(330), ev(360)]
    out = evaluate_run(events, at(168), at(300), at(400))
    assert out.detected
    assert out.lead_time_h == pytest.approx(70.0)
    assert out.false_alarms == 2  # 200 h and 250 h; 10 h is inside the training period
    assert out.healthy_days_evaluated == pytest.approx((300 - 168) / 24)
    assert out.false_alarms_per_day == pytest.approx(2 / ((300 - 168) / 24))
    assert out.first_detection == at(330)


def test_missed_detection():
    out = evaluate_run([ev(200)], at(168), at(300), at(400))
    assert not out.detected
    assert out.lead_time_h is None
    assert out.false_alarms == 1


def test_event_straddling_onset_is_false_alarm_not_detection():
    out = evaluate_run([ev(290, 320)], at(168), at(300), at(400))
    assert out.false_alarms == 1 and not out.detected


def test_invalid_timeline():
    with pytest.raises(ValueError):
        evaluate_run([], at(300), at(200), at(400))
