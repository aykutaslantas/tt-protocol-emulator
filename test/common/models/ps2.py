# SPDX-License-Identifier: Apache-2.0
"""
ps2.py - PS/2 device model (keyboard/mouse side) and frame helpers.

ISS tests (tools/tests/test_ps2.py), RTL core tests (test/core/test_ps2.py) and
system tests (test/test_ps2.py) use the same model. The model advances in time: at each
sample it takes the level of the two lines and returns which one it pulls to 0.

    dev = Ps2Device(send=[0x1C], half=40 * US)
    pull_clk, pull_data = dev.step(t_ns, clk, data)   # clk, data: line level
    dev.errors                                         # rule violations
    dev.sent, dev.received                             # bytes sent / received

The lines are open drain with pull-ups: both the chip and the device can only pull to 0. The
level given to step also includes the device's own pull (the return of the previous step).

Timing (IBM PS/2 Technical Reference; Chapweske, "The PS/2 Mouse/Keyboard Protocol"):
  - the device generates CLK in both directions: 10..16.7 kHz, half period 30..50 us
  - frame is 11 bits: start (0), 8 data LSB first, odd parity, stop (1)
  - device -> host: DATA changes while CLK is high (at least 5 us away from the edges); the
    host reads while CLK is low
  - host -> device: the host holds CLK low for at least 100 us (inhibit), pulls DATA low,
    releases CLK (request to send). The device generates 10 clocks and reads DATA on the
    rising edge (8 data, parity, stop); the host changes DATA only while CLK is low. Then the
    device holds DATA low for one clock (ACK).
  - if the host pulls CLK low while the device is sending, the device drops the frame, resends later
The model writes everything that breaks the rules to errors; the tests require errors == [].
"""

US = 1000.0                     # ns

ACK, NACK = 0x7FFFFFFF, 0xFFFFFFFF      # word that ps2_host.haay pushes after 'tx'
INHIBIT_MIN = 100 * US
HOST_DATA_GRACE = 0.1 * US              # the line settles right after the rising edge


def odd_parity(byte):
    return 1 ^ (bin(byte).count("1") & 1)


def frame_bits(byte):
    """11 bits: start, data LSB first, odd parity, stop."""
    return [0] + [(byte >> i) & 1 for i in range(8)] + [odd_parity(byte), 1]


def decode_frame(word):
    """ps2_host.haay RX word -> (byte, errors). [21] start, [29:22] data, [30] parity,
    [31] stop."""
    start, byte = (word >> 21) & 1, (word >> 22) & 0xFF
    par, stop = (word >> 30) & 1, word >> 31
    errors = []
    if start != 0:
        errors.append("start")
    if stop != 1:
        errors.append("stop")
    if par != odd_parity(byte):
        errors.append("parity")
    return byte, errors


def is_ack_word(word):
    """In the ACK/NACK word bit 0 is always 1; in frame words [20:0] = 0."""
    return word & 1 == 1


def tx_word(byte):
    """Host -> device TX word: the 10 bits after start (data, parity, stop), each inverted
    (1 = pull DATA), in [31:22] in sending order (OUT MSB first)."""
    w = 0
    for i, b in enumerate(frame_bits(byte)[1:]):
        w |= (1 - b) << (31 - i)
    return w


class Ps2Device:
    """PS/2 device. send: bytes to send. half: CLK half period (ns).
    answer: reply to send for every received command (0xFA) or None. ack: whether to give an
    ACK in a host -> device frame. bad_parity: these bytes are sent with wrong parity.
    data_delay: in the device -> host direction DATA changes this long after the rising edge
    (default the middle of the half period; the spec worst case is 5 us). start: earliest
    time of the first frame."""

    def __init__(self, send=(), half=40 * US, answer=0xFA, ack=True, start=50 * US,
                 bad_parity=(), data_delay=None):
        self.queue = list(send)
        self.half = half
        self.data_delay = half / 2 if data_delay is None else data_delay
        self.bad_parity = set(bad_parity)
        self.answer, self.ack = answer, ack
        self.sent, self.received, self.errors = [], [], []
        self.pull_clk = self.pull_data = False
        self.state = "idle"             # idle, tx (device is sending), inhibit, rx, ack
        self.next_t = start             # time of the next event
        self.inhibit_from = None
        self.aborted = 0
        self.k = 0
        self.cur = None
        self.rx_bits = []
        self.rise_t = 0.0
        self.last_data = 1

    def step(self, t, clk, data):
        host_clk = clk == 0 and not self.pull_clk          # the host is pulling CLK
        host_data = data == 0 and not self.pull_data
        if self.state in ("idle", "tx") and host_clk:
            if self.state == "tx":                         # transmission interrupted: resend later
                self.queue.insert(0, self.cur)
                self.aborted += 1
            self.state, self.inhibit_from = "inhibit", t
            self.pull_clk = self.pull_data = False
        if self.state == "inhibit":
            if clk == 1:                                   # the host released CLK
                held = t - self.inhibit_from
                if host_data:                              # request to send
                    if held < INHIBIT_MIN:
                        self.errors.append(f"inhibit {held / US:.1f} us < 100 us")
                    self.state, self.k, self.next_t = "rx", 0, t + self.half
                    self.rx_bits = []
                else:
                    self.state, self.next_t = "idle", t + 50 * US
        elif self.state == "idle" and self.queue and t >= self.next_t:
            self.cur = self.queue.pop(0)
            self.bits, self.k = frame_bits(self.cur), 0
            if self.cur in self.bad_parity:
                self.bits[9] ^= 1
            self.state, self.phase, self.next_t = "tx", "data", t
        elif self.state == "tx" and t >= self.next_t:
            self._tx_step(t)
        elif self.state in ("rx", "ack") and t >= self.next_t:
            self._rx_step(t, data)
        elif self.state == "rx" and not self.pull_clk and self.k > 0:
            # the host must not change DATA while CLK is high (only while CLK is low)
            if data != self.last_data and t > self.rise_t + HOST_DATA_GRACE:
                self.errors.append(f"host changed DATA while CLK was high (bit {self.k})")
                self.last_data = data
        return self.pull_clk, self.pull_data

    def _tx_step(self, t):
        h = self.half
        if self.phase == "data":                           # CLK high: DATA changes
            self.pull_data = self.bits[self.k] == 0
            self.phase, self.next_t = "fall", t + h - self.data_delay
        elif self.phase == "fall":
            self.pull_clk = True
            self.phase, self.next_t = "rise", t + h
        else:                                              # rise
            self.pull_clk = False
            self.k += 1
            if self.k == 11:
                self.pull_data = False
                self.sent.append(self.cur)
                self.state, self.next_t = "idle", t + 2 * h
            else:
                self.phase, self.next_t = "data", t + self.data_delay

    def _rx_step(self, t, data):
        h = self.half
        if self.state == "ack":
            if self.pull_clk:                              # end of the ACK clock
                self.pull_clk = self.pull_data = False
                self.state, self.next_t = "idle", t + 2 * h
                if self.answer is not None and self.received:
                    self.queue.append(self.answer)
            else:
                self.pull_clk = True
                self.next_t = t + h
            return
        if not self.pull_clk:                              # falling edge
            self.pull_clk = True
            self.next_t = t + h
        else:                                              # rising edge: read
            self.pull_clk = False
            self.rise_t = t
            self.last_data = data
            self.rx_bits.append(data)
            self.k += 1
            self.next_t = t + h
            if self.k == 10:                               # 8 data, parity, stop
                bits = self.rx_bits
                byte = sum(b << i for i, b in enumerate(bits[:8]))
                if bits[8] != odd_parity(byte):
                    self.errors.append(f"parity {byte:#04x}")
                if bits[9] != 1:
                    self.errors.append("stop bit 0")
                self.received.append(byte)
                self.state = "ack"
                self.pull_data = self.ack
                self.next_t = t + h / 2
