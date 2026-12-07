"""Whole joules of kiln gas per minute on the fixed-clock mill schedule."""
import random

FIRING_MINUTES = (780, 690, 600, 510, 420, 0)


def kiln_day(kiln, elapsed_day):
    """Return 1,440 interval energies starting at local midnight."""
    if kiln not in (1, 2):
        raise ValueError("Expected kiln 1 or 2")
    cycle, phase = divmod(elapsed_day + 3 * (kiln - 1), 6)
    minutes = FIRING_MINUTES[phase]
    values = [0] * 1440
    if not minutes:
        return values
    rng = random.Random(f"synthoria-kiln-gas-v1/{kiln}/{cycle}/{phase}")
    base, extra = divmod(minutes, 24)
    longer_hours = set(rng.sample(range(24), extra))
    fired = 0
    for hour in range(24):
        duration = base + int(hour in longer_hours)
        start = hour * 60 + rng.randrange(61 - duration)
        for minute in range(start, start + duration):
            # Difference successive cumulative energies rounded to whole joules.
            values[minute] = ((fired + 1) * 10**9 + 30) // 60 - (fired * 10**9 + 30) // 60
            fired += 1
    return values
