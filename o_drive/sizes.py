"""The one place sizes become text."""

_UNITS = ["kB", "MB", "GB", "TB", "PB"]


def format_size(n: int) -> str:
    if n < 1000:
        return "%d B" % n
    value = float(n)
    unit = 0
    value /= 1000
    while value >= 1000 and unit < len(_UNITS) - 1:
        value /= 1000
        unit += 1
    return "%.1f %s" % (value, _UNITS[unit])
