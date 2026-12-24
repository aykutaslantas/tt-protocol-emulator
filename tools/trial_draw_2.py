# SPDX-License-Identifier: Apache-2.0
"""
trial_draw_2.py - picks six protocols for round 2 of the flexibility trial
(docs/flexibility_trial_2.md).

Input: the `randomness` field of drand round 6756086 (default chain), 64 hex characters.
Usage: python3 tools/trial_draw_2.py <randomness>
"""

import sys

CANDIDATES = [
    "RC-5 infrared remote",
    "DMX512",
    "LIN 2.x master",
    "Wiegand 26-bit",
    "DALI",
    "MDIO, clause 22",
    "RC-6 infrared remote, mode 0",
    "TDM audio",
    "EM4100 RFID tag",
    "Microwire EEPROM (93C46 type)",
    "SSI absolute encoder, 32-bit",
    "NES controller",
]


def draw(randomness, count=6):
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
