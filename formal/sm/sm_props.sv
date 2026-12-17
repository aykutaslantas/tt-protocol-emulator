// sm_props.sv - formal properties for the side-set and pin write rules of sm.v (SymbiYosys)
// Program, config and en are free: on every clock the solver can give any instruction (imem output)
// and config. issue, exec, instr_q, pindirs are internal signals: the "expose" command
// in sm.sby makes them ports in the formal copy (src/sm.v is not changed).
// Rules (isa.md side-set table, sm.v header comment):
//   1. issue + side-set: on the next clock the side pins (or pindirs) have the expected
//      value; even with a stall, even if the same instruction writes the same pin via SET/OUT
//   2. no issue: pins and pindirs do not change
//   3. during a stall (issue, no exec) nothing except the side pins changes
//   4. release_on_disable && !en: no pin is driven
// The expected side-set value is derived independently of sm.v. Reset only on the first clock.
`default_nettype none

module sm_props (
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
  wire        issue, exec;            // internal signals opened with expose
  wire [15:0] instr_q, pindirs;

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
      .issue(issue), .exec(exec), .instr_q(instr_q), .pindirs(pindirs)
  );

  // ---------------- expected side-set: from the isa.md table, independent of sm.v ----------------
  //   side_count side_opt | [11] [10] [9]
  //       1        0      |  s0
  //       2        0      |  s1   s0
  //       1        1      |  en   s0
  //       2        1      |  en   s1   s0
  //   side_count 0 and 3: no side-set
  wire [1:0] n_side = (side_count == 2'd1 || side_count == 2'd2) ? side_count : 2'd0;
  wire [3:0] fld    = instr_q[11:8];
  wire       e_req  = (n_side != 2'd0) && (!side_opt || fld[3]);

  reg e_s0, e_s1;
  always @(*) begin
    e_s0 = 1'b0;
    e_s1 = 1'b0;
    case ({side_opt, n_side})
      3'b0_01: e_s0 = fld[3];
      3'b0_10: begin e_s1 = fld[3]; e_s0 = fld[2]; end
      3'b1_01: e_s0 = fld[2];
      3'b1_10: begin e_s1 = fld[2]; e_s0 = fld[1]; end
      default: ;
    endcase
  end

  // s0 -> side_base, s1 -> side_base+1; pins above 15 are not in the group (no wrap-around)
  wire [15:0] e_m0   = 16'd1 << side_base;
  wire [15:0] e_m1   = (n_side == 2'd2 && side_base != 4'd15) ? (16'd1 << (side_base + 4'd1))
                                                              : 16'd0;
  wire [15:0] e_mask = e_m0 | e_m1;
  wire [15:0] e_val  = (e_s0 ? e_m0 : 16'd0) | (e_s1 ? e_m1 : 16'd0);

  // ---------------- record what happens on this clock, check on the next ----------------
  reg        p_side   = 1'b0;     // issue + side-set happened
  reg        p_pindir = 1'b0;
  reg [15:0] p_mask   = 16'd0;
  reg [15:0] p_val    = 16'd0;
  reg        p_quiet  = 1'b0;     // no issue
  reg        p_stall  = 1'b0;     // issue, no exec
  reg [15:0] p_pins   = 16'd0;
  reg [15:0] p_dirs   = 16'd0;
  reg [15:0] p_pmask  = 16'd0;    // bits of pins that can change during a stall
  reg [15:0] p_dmask  = 16'd0;    // bits of pindirs that can change during a stall

  always @(posedge clk) begin
    p_side   <= rst_n && issue && e_req;
    p_pindir <= side_pindir;
    p_mask   <= e_mask;
    p_val    <= e_val;
    p_quiet  <= rst_n && !issue;
    p_stall  <= rst_n && issue && !exec;
    p_pins   <= pins_out;
    p_dirs   <= pindirs;
    p_pmask  <= (e_req && !side_pindir) ? e_mask : 16'd0;
    p_dmask  <= (e_req &&  side_pindir) ? e_mask : 16'd0;
  end

  // ---------------- properties ----------------
  always @(*) begin
    if (f_past_valid) begin
      // 1. side-set is applied at issue, independent of stall, wins against SET/OUT
      if (p_side)
        assert (((p_pindir ? pindirs : pins_out) & p_mask) == (p_val & p_mask));
      // 2. no issue: no pin changes
      if (p_quiet)
        assert (pins_out == p_pins && pindirs == p_dirs);
      // 3. stall: only the side-set pins can change
      if (p_stall)
        assert (((pins_out ^ p_pins) & ~p_pmask) == 16'd0 &&
                ((pindirs  ^ p_dirs) & ~p_dmask) == 16'd0);
    end
    // 4. release_on_disable: a disabled SM drives no pin
    if (release_on_disable && !en)
      assert (pins_oe == 16'd0);
  end

  // ---------------- cover ----------------
  always @(*) begin
    if (f_past_valid) begin
      cover (issue && e_req && !exec);                                  // side-set during stall
      cover (issue && e_req && !exec && side_pindir &&
             instr_q[15:12] == 4'h1);                                   // open drain: wait ... side
      cover (issue && exec && e_req && !side_pindir &&
             instr_q[15:12] == 4'h7 && instr_q[7:5] == 3'b000 &&
             set_count != 3'd0 && set_base == side_base);               // same pin as SET
    end
  end

endmodule
