"""Small sequence helpers."""


def last_n(items, n):
    """Return the last n items of a list (all of them if n > len(items))."""
    if n <= 0:
        return []
    return items[-n:]


def chunked(items, size):
    """Split items into lists of at most `size` elements."""
    if size <= 0:
        raise ValueError("size must be positive")
    return [items[i:i + size] for i in range(0, len(items), size)]


def total(items):
    return sum(items)
