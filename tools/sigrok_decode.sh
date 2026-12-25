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
        expect="Left channel: 00008001|Right channel: 00007ffe|Left channel: 00001234|Right channel: 0000abcd|Left channel: 0000dead|Right channel: 0000beef|Left channel: 00000f0f|Right channel: 0000f0f0" ;;
    spdif)
        in=test/sigrok_out/spdif_system.vcd
        pd="spdif:data=spdif"
        ann=spdif
        # audio = the 24-bit sample field: the 16 bits are in its upper part
        expect="Preamble B|Preamble M|Preamble W|Audio 0x800100|Audio 0x7ffe00|Audio 0x123400|Audio 0xabcd00|Audio 0xdead00|Audio 0xbeef00|Audio 0xf0f00|Audio 0xf0f000" ;;
    mdio)
        in=test/sigrok_out/mdio_system.vcd
        pd="mdio:mdc=mdc:mdio=mdio"
        ann=mdio
        expect="READ:  001C PHYAD: 01 REGAD: 02|READ:  C915 PHYAD: 01 REGAD: 03|WRITE: 01E1 PHYAD: 01 REGAD: 04|READ:  01E1 PHYAD: 01 REGAD: 04" ;;
    nes)
        in=test/sigrok_out/nes_system.vcd
        # CLK idles high, DATA is read on the falling edge; LATCH resets the word
        pd="spi:clk=clk:miso=data:cs=latch:cpol=1:cpha=0,nes_gamepad"
        ann=nes_gamepad
        expect="A|B + Start|East|Select + North + West|No button is pressed" ;;
    lin)
        in=test/sigrok_out/lin_system.vcd
        pd="uart:rx=bus:baudrate=19200,lin:version=2"
        ann=lin
        expect="Break condition|ID: 10 Parity: 1 (ok)|Data: 0x12|Data: 0x34|Checksum: 0x69|ID: 2A Parity: 1 (ok)|Data: 0x00|Data: 0xFF|Data: 0x55|Data: 0xA5|Checksum: 0x9A" ;;
    rc6)
        in=test/sigrok_out/rc6_system.vcd
        pd="ir_rc6:ir=ir:polarity=active-high"
        ann=ir_rc6
        expect="Synchronisation|Startbit|Field: 0|Toggle: 0|Address: 5A|Data: 3C|Toggle: 1|Address: C3|Data: 0F" ;;
    em4100)
        in=test/sigrok_out/em4100_system.vcd
        # active-low: a 1 is a low half, then a high half
        pd="em4100:data=data:polarity=active-low"
        ann=em4100
        expect="Header|Version/customer: 3|Row parity: OK|Column parity 1: OK|Column parity 4: OK|Stop bit|Tag: 3A5C0F1E27" ;;
    tdm)
        in=test/sigrok_out/tdm_system.vcd
        pd="tdm_audio:clock=clk:frame=sync:data=data:bps=16:channels=8"
        ann=tdm_audio
        expect="Channel 1: 8001|Channel 2: 7ffe|Channel 3: 1234|Channel 4: abcd|Channel 5: ffff|Channel 6: 0000|Channel 7: dead|Channel 8: 0f0f|Channel 1: 0000|Channel 2: ffff|Channel 3: 5555|Channel 4: aaaa|Channel 5: 0001|Channel 6: 8000|Channel 7: beef|Channel 8: f0f0|Channel 1: 3000|Channel 2: 3111|Channel 3: 3222|Channel 4: 3333|Channel 5: 3444|Channel 6: 3555|Channel 7: 3666|Channel 8: 3777|Channel 1: 4000|Channel 2: 4111|Channel 3: 4222|Channel 4: 4333|Channel 5: 4444|Channel 6: 4555|Channel 7: 4666|Channel 8: 4777" ;;
    *)
        echo "usage: $0 nec|i2s|spdif|mdio|lin|nes|rc6|em4100|tdm" >&2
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
if grep -qiE "warning|error|unknown|invalid|illegal|short" "$log"; then
    echo "decoder reported a warning or an error"
    status=1
fi
[ $status -eq 0 ] && echo "PASS: all expected values decoded"
exit $status
