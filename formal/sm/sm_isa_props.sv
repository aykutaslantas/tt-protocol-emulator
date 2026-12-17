// sm_isa_props.sv - sm.v instruction semantics, per isa.md Section 5 (SymbiYosys)
// On every clock the next state (pc, x, osr, isr, pins, pindirs,
// delay_cnt) is computed per isa.md and compared with the real one on the next clock. Also the stall
// condition and the FIFO handshake are checked in the same clock.
// Program, config, en, FIFO state and pins are free. Internal signals become ports through
// "expose" in sm_isa.sby (src/sm.v is not changed). Side-set pins are not checked here
// (sm_props.sv proves them). Reset only on the first clock.
`default_nettype none

module sm_isa_props (
    input wire        clk,
    input wire        en,
    // config (free)
    input wire [15:0] clkdiv_int,
    input wire [7:0]  clkdiv_frac,
    input wire [3:0]  out_base,
    input wire [4:0]  out_count,
    input wire [3:0]  set_base,
    input wire [2:0]  set_count,
    input wire        out_shiftdir,
    input wire [5:0]  start_addr,
    input wire [3:0]  in_base,
    input wire        in_shiftdir,
    input wire [3:0]  jmp_pin,
    input wire        wrap_en,
    input wire [5:0]  wrap_top,
    input wire [5:0]  wrap_bottom,
    input wire [3:0]  side_base,
    input wire [1:0]  side_count,
    input wire        side_pindir,
    input wire        side_opt,
    input wire        release_on_disable,
    input wire [23:0] cycle_cnt,
    // program and environment (free)
    input wire [15:0] instr,
    input wire [31:0] tx_data,
    input wire        tx_empty,
    input wire        rx_full,
    input wire [15:0] pins_in
);

  // ---------------- reset: first clock only ----------------
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;
  wire rst_n = f_past_valid;

  // ---------------- design ----------------
  wire [5:0]  pc_o, imem_addr;
  wire        tx_pop, rx_push;
  wire [31:0] rx_data;
  wire [15:0] pins_out, pins_mask, pins_oe;
  // internal signals opened with expose
  wire        issue, exec, tick;
  wire [15:0] instr_q, pindirs;
  wire [31:0] x, osr, isr;
  wire [3:0]  delay_cnt;

  sm dut (
      .clk(clk), .rst_n(rst_n), .en(en),
      .clkdiv_int(clkdiv_int), .clkdiv_frac(clkdiv_frac),
      .out_base(out_base), .out_count(out_count),
      .set_base(set_base), .set_count(set_count),
      .out_shiftdir(out_shiftdir), .start_addr(start_addr),
      .in_base(in_base), .in_shiftdir(in_shiftdir), .jmp_pin(jmp_pin),
      .wrap_en(wrap_en), .wrap_top(wrap_top), .wrap_bottom(wrap_bottom),
      .side_base(side_base), .side_count(side_count),
      .side_pindir(side_pindir), .side_opt(side_opt),
      .release_on_disable(release_on_disable), .cycle_cnt(cycle_cnt),
      .pc_o(pc_o), .imem_addr(imem_addr), .instr(instr),
      .tx_data(tx_data), .tx_empty(tx_empty), .tx_pop(tx_pop),
      .rx_data(rx_data), .rx_full(rx_full), .rx_push(rx_push),
      .pins_in(pins_in), .pins_out(pins_out), .pins_mask(pins_mask), .pins_oe(pins_oe),
      .issue(issue), .exec(exec), .tick(tick), .instr_q(instr_q), .pindirs(pindirs),
      .x(x), .osr(osr), .isr(isr), .delay_cnt(delay_cnt)
  );

  // ---------------- instruction fields (isa.md 5) ----------------
  wire [3:0] op    = instr_q[15:12];
  wire [2:0] f75   = instr_q[7:5];              // SET/OUT destination, IN source
  wire [4:0] imm   = instr_q[4:0];
  wire [5:0] n     = (imm == 5'd0) ? 6'd32 : {1'b0, imm};   // OUT/IN bit count

  wire is_jmp  = (op == 4'h0);
  wire is_wait = (op == 4'h1);
  wire is_in   = (op == 4'h2);
  wire is_out  = (op == 4'h3);
  wire is_pull = (op == 4'h4) && !instr_q[7];
  wire is_push = (op == 4'h4) &&  instr_q[7];
  wire is_set  = (op == 4'h7);
  wire blk     = instr_q[6];

  // ---------------- 5.2 WAIT and stall (3.3, 5.5, 5.6) ----------------
  wire [1:0] w_src  = instr_q[6:5];
  wire [3:0] w_pin  = w_src[0] ? (in_base + instr_q[3:0]) : instr_q[3:0];  // mod 16
  wire       w_hold = is_wait && !w_src[1] && (pins_in[w_pin] != instr_q[7]);
  wire       stall_e = w_hold || (is_pull && blk && tx_empty) || (is_push && blk && rx_full);

  // ---------------- 5.1 JMP and 3.8 wrap ----------------
  reg taken;
  always @(*) begin
    case (instr_q[7:6])
      2'b00:   taken = 1'b1;
      2'b01:   taken = (x != 32'd0);           // x before the decrement
      2'b10:   taken = (x == 32'd0);
      default: taken = pins_in[jmp_pin];       // physical pin
    endcase
  end
  wire [5:0] pc_seq  = (wrap_en && pc_o == wrap_top) ? wrap_bottom : pc_o + 6'd1;
  wire [5:0] pc_exec = (is_jmp && taken) ? instr_q[5:0] : pc_seq;   // a taken JMP wins

  // ---------------- 5.4 OUT: bit by bit ----------------
  reg [31:0] o_data, o_osr;
  reg [15:0] o_mask, o_val;
  integer i;
  always @(*) begin
    o_data = 32'd0;
    o_osr  = 32'd0;
    for (i = 0; i < 32; i = i + 1) begin
      if (!out_shiftdir) begin                       // LSB first
        if (i < n)        o_data[i] = osr[i];
        if (i + n < 32)   o_osr[i]  = osr[i + n];
      end else begin                                 // MSB first: top n bits
        if (i < n)        o_data[i] = osr[32 - n + i];
        if (i >= n)       o_osr[i]  = osr[i - n];
      end
    end
    o_mask = 16'd0;
    o_val  = 16'd0;
    for (i = 0; i < 16; i = i + 1) begin
      if (i >= out_base && i < out_base + out_count) begin   // OUT group: base..base+count-1
        o_mask[i] = 1'b1;
        o_val[i]  = o_data[i - out_base];
      end
    end
  end

  // ---------------- 5.7 SET ----------------
  reg [15:0] s_mask, s_val;
  always @(*) begin
    s_mask = 16'd0;
    s_val  = 16'd0;
    for (i = 0; i < 16; i = i + 1) begin
      if (i >= set_base && i < set_base + set_count) begin   // SET group
        s_mask[i] = 1'b1;
        if (i - set_base < 5) s_val[i] = imm[i - set_base];  // 5 bits only; upper bits 0
      end
    end
  end

  // ---------------- 5.3 IN: bit by bit ----------------
  reg [31:0] i_src, i_bits, i_isr;
  always @(*) begin
    i_src = 32'd0;
    case (f75)
      3'b000: for (i = 0; i < 16; i = i + 1)
                if (i + in_base < 16) i_src[i] = pins_in[i + in_base];  // no wrap-around
      3'b001: i_src = x;
      3'b010: i_src = {8'd0, cycle_cnt};
      default: i_src = 32'd0;                       // 011 zeros, others reserved: 0
    endcase
    i_bits = 32'd0;
    i_isr  = 32'd0;
    for (i = 0; i < 32; i = i + 1) begin
      if (i < n) i_bits[i] = i_src[i];
    end
    for (i = 0; i < 32; i = i + 1) begin
      if (in_shiftdir) begin                        // new bits from the bottom
        if (i < n)            i_isr[i] = i_bits[i];
        else                  i_isr[i] = isr[i - n];
      end else begin                                // new bits from the top
        if (i >= 32 - n)      i_isr[i] = i_bits[i - (32 - n)];
        else                  i_isr[i] = isr[i + n];
      end
    end
  end

  // ---------------- side-set pins (not checked here) ----------------
  wire [1:0]  n_side = (side_count == 2'd1 || side_count == 2'd2) ? side_count : 2'd0;
  wire        e_req  = (n_side != 2'd0) && (!side_opt || instr_q[11]);
  wire [15:0] e_m0   = 16'd1 << side_base;
  wire [15:0] e_m1   = (n_side == 2'd2 && side_base != 4'd15) ? (16'd1 << (side_base + 4'd1))
                                                              : 16'd0;
  wire [15:0] side_pm = (issue && e_req && !side_pindir) ? (e_m0 | e_m1) : 16'd0;
  wire [15:0] side_dm = (issue && e_req &&  side_pindir) ? (e_m0 | e_m1) : 16'd0;

  // ---------------- 3.3 delay field: side-set bits removed ----------------
  wire [2:0] side_bits = {1'b0, n_side} + {2'b00, (side_opt && n_side != 2'd0)};
  wire [3:0] d_e = instr_q[11:8] & (4'hF >> side_bits);

  // ---------------- expected next state ----------------
  reg [5:0]  e_pc;
  reg [31:0] e_x, e_osr, e_isr;
  reg [15:0] e_pins, e_dirs;
  reg [3:0]  e_delay;
  always @(*) begin
    e_pc    = pc_o;
    e_x     = x;
    e_osr   = osr;
    e_isr   = isr;
    e_pins  = pins_out;
    e_dirs  = pindirs;
    e_delay = delay_cnt;

    if (!en) begin
      e_pc    = start_addr;                         // waits at start_addr when disabled
      e_delay = 4'd0;
    end else if (exec) begin
      e_pc    = pc_exec;
      e_delay = d_e;
      if (is_set) begin
        if (f75 == 3'b000) e_pins = (pins_out & ~s_mask) | (s_val & s_mask);
        if (f75 == 3'b001) e_x    = {27'd0, imm};
        if (f75 == 3'b100) e_dirs = (pindirs  & ~s_mask) | (s_val & s_mask);
      end
      if (is_out) begin
        e_osr = o_osr;                              // shifts for a reserved destination too
        if (f75 == 3'b000) e_pins = (pins_out & ~o_mask) | (o_val & o_mask);
        if (f75 == 3'b001) e_x    = o_data;
        if (f75 == 3'b100) e_dirs = (pindirs  & ~o_mask) | (o_val & o_mask);
      end
      if (is_in)   e_isr = i_isr;
      if (is_pull) e_osr = tx_empty ? x : tx_data;  // noblock + empty: osr = x
      if (is_push) e_isr = 32'd0;
      if (is_jmp && instr_q[7:6] == 2'b01) e_x = x - 32'd1;   // always decrements
    end else if (tick && delay_cnt != 4'd0) begin
      e_delay = delay_cnt - 4'd1;                   // delay is running
    end
    // en && (no tick or stall): nothing changes
  end

  // ---------------- save, check on the next clock ----------------
  reg        c_valid = 1'b0;
  reg [5:0]  n_pc    = 6'd0;
  reg [31:0] n_x     = 32'd0;
  reg [31:0] n_osr   = 32'd0;
  reg [31:0] n_isr   = 32'd0;
  reg [15:0] n_pins  = 16'd0;
  reg [15:0] n_dirs  = 16'd0;
  reg [15:0] n_pm    = 16'd0;
  reg [15:0] n_dm    = 16'd0;
  reg [3:0]  n_delay = 4'd0;

  always @(posedge clk) begin
    c_valid <= rst_n;
    n_pc    <= e_pc;
    n_x     <= e_x;
    n_osr   <= e_osr;
    n_isr   <= e_isr;
    n_pins  <= e_pins;
    n_dirs  <= e_dirs;
    n_pm    <= side_pm;
    n_dm    <= side_dm;
    n_delay <= e_delay;
  end

  // ---------------- properties ----------------
  always @(*) begin
    if (f_past_valid && c_valid) begin
      assert (pc_o      == n_pc);                   // 5.1, 3.8, 2: pc
      assert (x         == n_x);                    // 5.1 x--, 5.4 out x, 5.7 set x
      assert (osr       == n_osr);                  // 5.4, 5.5
      assert (isr       == n_isr);                  // 5.3, 5.6
      assert (((pins_out ^ n_pins) & ~n_pm) == 16'd0);   // 5.4, 5.7 (except side-set)
      assert (((pindirs  ^ n_dirs) & ~n_dm) == 16'd0);
      assert (delay_cnt == n_delay);                // 3.3
    end
    if (f_past_valid) begin
      if (issue) assert (exec == !stall_e);         // 5.2, 5.5, 5.6: stall condition
      if (exec)  assert (issue);
      assert (tx_pop  == (exec && is_pull && !tx_empty));   // 5.5: exactly one pop
      assert (rx_push == (exec && is_push));                // 5.6: push also when noblock + full
      assert (rx_data == isr);                              // 5.6: the old value of ISR
    end
  end

  // ---------------- cover ----------------
  always @(*) begin
    if (f_past_valid && rst_n) begin
      cover (exec && is_jmp && taken && wrap_en && pc_o == wrap_top);   // taken JMP versus wrap
      cover (exec && is_jmp && !taken && wrap_en && pc_o == wrap_top);  // a JMP that is not taken wraps
      cover (exec && is_jmp && instr_q[7:6] == 2'b01 && x == 32'd0);   // x-- from 0
      cover (issue && !exec && is_wait);                                // WAIT stall
      cover (issue && !exec && is_pull);                                // PULL block stall
      cover (exec && is_pull && !blk && tx_empty);                      // noblock: osr = x
      cover (exec && is_push && !blk && rx_full);                       // noblock: full
      cover (exec && is_out && imm == 5'd0 && out_shiftdir);            // OUT 32 bits
      cover (exec && is_in && f75 == 3'b010 && !in_shiftdir);           // in cnt
      cover (exec && is_set && f75 == 3'b000 && set_count == 3'd7);     // SET 7 pins
      cover (exec && op == 4'h5);                                       // reserved: NOP
      cover (tick && delay_cnt != 4'd0);                                // delay is counting
    end
  end

endmodule
