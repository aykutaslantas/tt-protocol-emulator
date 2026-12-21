# SPDX-License-Identifier: Apache-2.0
"""
trial_draw.py - picks three protocols for the flexibility trial (docs/flexibility_trial.md).

Input: the `randomness` field of drand round 6747446 (default chain), 64 hex characters.
Usage: python3 tools/trial_draw.py <randomness>
"""

import sys

CANDIDATES = [
    "NEC infrared remote",
    "RC-5 infrared remote",
    "DMX512",
    "LIN 2.x master",
    "Wiegand 26-bit",
    "DALI",
    "MDIO, clause 22",
    "I2S transmitter",
    "SAE J1850 VPW",
    "S/PDIF transmitter",
]


def draw(randomness, count=3):
    """Each pick takes the next 8 hex characters as a number, modulo the candidates left."""
    assert len(randomness) == 64 and all(c in "0123456789abcdef" for c in randomness.lower())
    left = list(range(len(CANDIDATES)))
    picks = []
    for k in range(count):
        value = int(randomness[8 * k:8 * k + 8], 16)
        picks.append(left.pop(value % len(left)))
    return picks


if __name__ == "__main__":
    for i in draw(sys.argv[1].strip().lower()):
        print(f"{i}: {CANDIDATES[i]}")
