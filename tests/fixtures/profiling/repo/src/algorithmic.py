"""Public fixture with an actual algorithmic bottleneck."""


def unique_members(items):
    seen = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen
