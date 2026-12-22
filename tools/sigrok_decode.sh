#!/bin/sh
# sigrok_decode.sh - decodes a waveform written by a whole-chip test with sigrok's own
# protocol decoder (independent of this project's models), keeps the output as a log and
# checks that the expected values are in it.
#
# Usage, after `make -C test` has written test/sigrok_out/<name>_system.vcd:
#     tools/sigrok_decode.sh nec
# Writes docs/trial/<name>_sigrok.log. Needs sigrok-cli (apt install sigrok-cli).
set -e
cd "$(dirname "$0")/.."
name=$1
case "$name" in
    nec)
        in=test/sigrok_out/nec_system.vcd
        pd="ir_nec:ir=ir:cd_freq=38000:polarity=active-high"
        ann=ir_nec
        expect="Address: 0x5A|Address#: 0xA5|Command: 0x3C|Command#: 0xC3" ;;
    i2s)
        in=test/sigrok_out/i2s_system.vcd
        pd="i2s:sck=bclk:ws=ws:sd=sd"
        ann=i2s
        expect="Left: 0x8001|Right: 0x7FFE|Left: 0x1234|Right: 0xABCD" ;;
    spdif)
        in=test/sigrok_out/spdif_system.vcd
        pd="spdif:data=spdif"
        ann=spdif
        expect="" ;;
    *)
        echo "usage: $0 nec|i2s|spdif" >&2
        exit 2 ;;
esac
mkdir -p docs/trial
log=docs/trial/${name}_sigrok.log
{
    echo "# $(sigrok-cli --version | head -n 1)"
    echo "# sigrok-cli -I vcd -i $in -P $pd -A $ann"
    sigrok-cli -I vcd -i "$in" -P "$pd" -A "$ann" 2>&1
} > "$log"
cat "$log"
status=0
IFS='|'
for line in $expect; do
    grep -qF ": $line" "$log" || { echo "MISSING: $line"; status=1; }
done
if grep -qiE "warning|error" "$log"; then
    echo "decoder reported a warning or an error"
    status=1
fi
[ $status -eq 0 ] && echo "PASS: all expected values decoded"
exit $status
