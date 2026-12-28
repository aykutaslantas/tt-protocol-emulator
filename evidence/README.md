# Evidence from the layout run

The numbers in the documentation come from the files in this folder. GitHub deletes the artifacts of
a workflow run after 90 days, so the small ones are copied here, unchanged except for their names.

Run: [51747728084](https://github.com/aykutaslantas/tt-protocol-emulator/actions/runs/51747728084),
25 December 2026, commit `d04ec59`, LibreLane 3.1.0, IHP sg13cmos5l. The RTL is that of the tag
`rtl-freeze`.

| File in `layout/` | What it shows | Artifact it comes from |
|---|---|---|
| `metrics.json` | Every number the flow measured: slack, cells, area, power, DRC, LVS, antenna | `GDS_logs` |
| `resolved.json` | Every setting of the flow, for repeating the run | `GDS_logs` |
| `sta_summary.rpt` | Slack and violations at the three corners | `GDS_logs` |
| `sta_slow_corner.rpt` | Slow corner: the critical path gate by gate, and every pin beyond a slew, fanout or capacitance limit | `GDS_logs` |
| `gate_level_results.xml` | 41 whole-chip tests on the gate-level netlist, all passing | `gatelevel_test_results` of the second run, below |
| `precheck_results.md` | Tiny Tapeout's precheck, all ten checks passing | `precheck_reports` |
| `precheck_drc.xml` | KLayout DRC with the foundry's rules, no violation. The flow itself runs Magic's DRC only | `precheck_reports` |

Where to look in `metrics.json`:

| Claim | Key | Value |
|---|---|---|
| Setup slack, slow corner | `timing__setup__ws__corner:nom_slow_1p08V_125C` | 7.3226 ns |
| Hold slack, worst corner | `timing__hold__ws` | 0.0706 ns |
| Standard cells, without fill | `design__instance__count__stdcell` | 41134 |
| Flip-flops | `design__instance__count__class:sequential_cell` | 3455 |
| Power, typical corner | `power__total` | 0.01134 W |
| DRC, LVS, antenna | `magic__drc_error__count`, `design__lvs_error__count`, `antenna__violating__nets` | 0, 0, 0 |
| Slew, capacitance, fanout beyond the limit | `design__max_slew_violation__count`, `design__max_cap_violation__count`, `design__max_fanout_violation__count` | 205, 80, 17: see [design.md](../docs/design.md#timing-experiments) |

The layout was run again on 28 December
([52233625261](https://github.com/aykutaslantas/tt-protocol-emulator/actions/runs/52233625261),
commit `8f71a76`), after a test for the host library had been added. The RTL is the same, and so is
every design figure in `metrics.json`: only the tool run times differ. All 41 whole-chip tests pass
on that netlist, and the precheck passes.

The gate-level tests simulate the logic of the netlist, without the delays of the layout. The timing
is checked by the static timing analysis above.

The layout picture in the main README is drawn from the final DEF file of the same run. A flip-flop
belongs to the block that the name of its output net gives.

The other evidence is next to what it belongs to: the decoder logs in
[`docs/trial/`](../docs/trial), the FPGA measurements in [fpga.md](../docs/fpga.md), the proofs in
[formal.md](../docs/formal.md); `make -C formal` repeats them.
