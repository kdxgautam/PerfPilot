import pytest


@pytest.mark.xfail(strict=True)
def test_strict():
    assert True


@pytest.mark.xfail(strict=False)
def test_non_strict():
    assert True
