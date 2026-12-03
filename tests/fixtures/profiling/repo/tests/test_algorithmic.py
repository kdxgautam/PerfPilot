from src.algorithmic import unique_members


def test_empty():
    assert unique_members([]) == []


def test_order_and_duplicates():
    assert unique_members([3, 1, 3, 2, 1]) == [3, 1, 2]


def test_equality_semantics():
    assert unique_members([1, True, 2, 1]) == [1, 2]
    assert unique_members([True, 1, 2]) == [True, 2]


def test_unhashable_members():
    assert unique_members([[1], [2], [1]]) == [[1], [2]]


def test_generator():
    assert unique_members(x for x in [1, 2, 1]) == [1, 2]
