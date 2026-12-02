from src.algorithm import calculate


def test_zero():
    assert calculate(0) == 0


def test_value():
    assert calculate(100) == 4950
