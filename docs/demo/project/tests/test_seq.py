from mylib import chunked, total


def test_chunked():
    assert chunked([1, 2, 3, 4, 5], 2) == [[1, 2], [3, 4], [5]]


def test_total():
    assert total([1, 2, 3]) == 6
