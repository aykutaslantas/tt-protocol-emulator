#!/usr/bin/env bash
# run_eqy.sh - netlist equivalence for one GDS run.
# Usage: formal/eqy/run_eqy.sh <unzipped tt_submission artifact> <stdcell .lib> [jobs]
#   <tt_submission>: contains src/ (the RTL of that run) and
#                    tt_submission/tt_um_aykutaslantas_protoemu.v (post-route netlist)
#   <stdcell .lib>:  sg13cmos5l_stdcell_typ_1p20V_25C.lib of the PDK used by the run
# About 45 minutes with 8 jobs.
set -euo pipefail
if [ $# -lt 2 ]; then
  echo "usage: $0 <tt_submission dir> <stdcell .lib> [jobs]" >&2
  exit 1
fi
SUB=$(realpath "$1")
LIB=$(realpath "$2")
JOBS=${3:-8}
HERE=$(cd "$(dirname "$0")" && pwd)
SRC=$SUB/src
NETLIST=$SUB/tt_submission/tt_um_aykutaslantas_protoemu.v
for f in "$SRC/project.v" "$NETLIST" "$LIB"; do
  [ -f "$f" ] || { echo "missing: $f" >&2; exit 1; }
done
sed -e "s|@SRC@|$SRC|g" -e "s|@NETLIST@|$NETLIST|g" -e "s|@LIB@|$LIB|g" \
    "$HERE/protoemu.eqy.in" > "$HERE/protoemu.eqy"
cd "$HERE"
eqy -f protoemu.eqy -j "$JOBS"
