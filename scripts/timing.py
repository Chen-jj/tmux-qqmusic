"""Finite millisecond values shared by protocol and local lyric parsing."""
import math

MAX_TIME_MS = 2**53 - 1


def valid_time(value):
    try:
        return type(value) in (int, float) and math.isfinite(value) and 0 <= value <= MAX_TIME_MS
    except OverflowError:
        return False
