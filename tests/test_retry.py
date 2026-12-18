import time

from utils.retry import retry, retry_call


def test_success_first_try_no_sleep():
    calls = {"n": 0}
    sleeps = []

    def fn():
        calls["n"] += 1
        return "ok"

    result = retry_call(fn, sleep=sleeps.append)
    assert result == "ok"
    assert calls["n"] == 1
    assert sleeps == []


def test_retry_then_success():
    calls = {"n": 0}
    sleeps = []

    def fn():
        calls["n"] += 1
        if calls["n"] < 3:
            raise ConnectionError("blip")
        return "ok"

    result = retry_call(fn, retries=3, base_delay=0.1, sleep=sleeps.append)
    assert result == "ok"
    assert calls["n"] == 3
    assert len(sleeps) == 2


def test_exhaust_retries_raises():
    calls = {"n": 0}
    sleeps = []

    def fn():
        calls["n"] += 1
        raise ConnectionError("down")

    try:
        retry_call(fn, retries=2, base_delay=0.1, sleep=sleeps.append)
    except ConnectionError:
        pass
    else:
        raise AssertionError("expected ConnectionError")
    assert calls["n"] == 3
    assert len(sleeps) == 2


def test_backoff_delays():
    sleeps = []

    def fn():
        raise ConnectionError("down")

    try:
        retry_call(fn, retries=3, base_delay=1.0, factor=2.0, sleep=sleeps.append)
    except ConnectionError:
        pass
    assert sleeps == [1.0, 2.0, 4.0]


def test_max_delay_cap():
    sleeps = []

    def fn():
        raise ConnectionError("down")

    try:
        retry_call(fn, retries=3, base_delay=10.0, factor=10.0, max_delay=15.0, sleep=sleeps.append)
    except ConnectionError:
        pass
    assert sleeps == [10.0, 15.0, 15.0]


def test_non_retryable_propagates_immediately():
    calls = {"n": 0}
    sleeps = []

    def fn():
        calls["n"] += 1
        raise ValueError("bad")

    try:
        retry_call(fn, retries=3, base_delay=0.1, exceptions=(ConnectionError,), sleep=sleeps.append)
    except ValueError:
        pass
    else:
        raise AssertionError("expected ValueError")
    assert calls["n"] == 1
    assert sleeps == []


def test_retryable_predicate():
    calls = {"n": 0}
    sleeps = []

    def fn():
        calls["n"] += 1
        raise RuntimeError("x")

    try:
        retry_call(
            fn, retries=3, base_delay=0.1,
            exceptions=(RuntimeError,), retryable=lambda e: False,
            sleep=sleeps.append,
        )
    except RuntimeError:
        pass
    else:
        raise AssertionError("expected RuntimeError")
    assert calls["n"] == 1
    assert sleeps == []


def test_decorator_form():
    calls = {"n": 0}

    @retry(retries=2, base_delay=0.0, exceptions=(ConnectionError,))
    def fn():
        calls["n"] += 1
        if calls["n"] < 2:
            raise ConnectionError("blip")
        return "done"

    assert fn() == "done"
    assert calls["n"] == 2