# SPDX-License-Identifier: Apache-2.0
"""
vcd.py - writes recorded pin edges as a VCD file, for an independent decoder (sigrok).

    write_vcd(path, {"ir": [(t_ns, level), ...]}, timescale_ns=100)

Each signal is a list of (time in ns, new level), in time order, starting with its level
at time 0. Times are rounded to the timescale; keep the timescale well below the shortest
pulse (sigrok takes its sample rate from it).
"""

import os

_IDS = "!\"#$%&'()*+,-./"


def write_vcd(path, signals, timescale_ns=1):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    ids = {name: _IDS[i] for i, name in enumerate(signals)}
    changes = {}
    for name, edges in signals.items():
        for t, level in edges:
            changes.setdefault(round(t / timescale_ns), []).append(f"{level & 1}{ids[name]}")
    with open(path, "w") as f:
        f.write(f"$timescale {timescale_ns}ns $end\n$scope module top $end\n")
        for name, i in ids.items():
            f.write(f"$var wire 1 {i} {name} $end\n")
        f.write("$upscope $end\n$enddefinitions $end\n")
        for t in sorted(changes):
            f.write(f"#{t}\n" + "\n".join(changes[t]) + "\n")
