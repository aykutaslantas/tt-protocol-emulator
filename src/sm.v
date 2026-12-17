/*
 * sm.v - Protocol emulator state machine (ISA v1 + wrap + side-set, next-PC prefetch)
 * SPDX-License-Identifier: Apache-2.0
 *
 * Instruction (16 bit): [15:12] opcode, [11:8] delay/side-set, [7:0] operand
 *   0x0 JMP   [7:6] condition: 00 always, 01 x!=0 (x--), 10 x==0, 11 pins_in[jmp_pin]
 *             [5:0] address
 *   0x1 WAIT  [7] expected level, [6:5] source: 00 absolute pin, 01 relative to in_base
 *             [3:0] pin no. Stalls until the condition is met.
 *   0x2 IN    [7:5] source: 000 pins (from in_base), 001 x, 010 cycle counter,
 *             011 zeros
 *             [4:0] bit count (0 = 32). Bits shift into ISR.
 *   0x3 OUT   [7:5] destination: 000 pins, 001 x, 100 pindirs; [4:0] bit count (0 = 32)
 *   0x4 PULL  [7]=0, [6] block: TX FIFO -> OSR (if empty and block=0, OSR <= x)
 *       PUSH  [7]=1, [6] block: ISR -> RX FIFO, ISR <= 0
 *             (if full and block=0 the push is still issued: the FIFO drops the data, overflow is set)
 *   0x7 SET   [7:5] destination: 000 pins, 001 x, 100 pindirs; [4:0] constant
 *   Other opcodes: NOP (reserved).
 *
 * Each instruction takes 1 tick + delay ticks (except stalls).
 *
 * Wrap (EXECCTRL): when wrap_en=1, if the instruction at wrap_top executes WITHOUT jumping,
 * the next PC is wrap_bottom instead of pc+1. It costs no extra tick.
 * A JMP whose condition is false (not taken) also wraps; a taken JMP always wins.
 * wrap_en=0 (reset) -> v1 behavior.
 *
 * Side-set (EXECCTRL): side_count + side_opt bits are taken from the top of the delay field [11:8],
 * the delay is the remaining low bits:
 *   side_count side_opt | [11] [10] [9] [8] | delay
 *       0        -      |  d3   d2  d1  d0  | 0-15 (v1)
 *       1        0      |  s0   d2  d1  d0  | 0-7
 *       2        0      |  s1   s0  d1  d0  | 0-3
 *       1        1      |  en   s0  d1  d0  | 0-3
 *       2        1      |  en   s1  s0  d0  | 0-1
 *   side_count = 3 reserved: no side-set (delay 4 bits). s0 -> side_base, s1 -> side_base+1
 *   (pins above 15 are not in the group). With side_opt=1, an instruction with en=0 does not touch the side
 *   pins. side_pindir=1: side bits are written to pindirs instead of pins (open drain).
 *   TIMING: side-set is applied when the instruction is ISSUED (en && tick && delay_cnt==0),
 *   independent of stall. "wait 1 pin SCL side 0" first releases SCL, then waits.
 *   During a stall the same value is written again on every tick (no effect).
 *   PRIORITY: if the same instruction also writes a side pin via OUT/SET, side-set wins.
 *   Side pins are added to the pin mask (the merge in core.v sees them too).
 *
 * release_on_disable (EXECCTRL): when 1, a disabled SM drives no pin (pins_oe = 0).
 * pindirs is kept: pins come back when the SM is enabled again. 0 (reset) -> v1 behavior.
 *
 * Fetch (next-PC prefetch): imem is read (imem_addr) with the PC that will be valid in the
 * NEXT clock and the result is written to the instr_q flop. So instr_q always
 * holds imem[pc] and decode/execute does not wait for the imem read. From the program's
 * point of view timing is identical to v1 (JMP takes effect immediately).
 * Rule: a running SM holds a copy of the word at its PC. If that word is rewritten,
 * the new value takes effect the next time the SM goes to that address. If the address is
 * written in the same clock the SM moves to it, the SM gets the old word. Writing to
 * addresses the SM does not visit has no effect (a program can be loaded while SMs run). isa.md 3.2
 */

`default_nettype none

module sm (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        en,

    // Config (from the PINCTRL / CLKDIV / EXECCTRL registers)
    input  wire [15:0] clkdiv_int,    // integer part of the tick period
    input  wire [7:0]  clkdiv_frac,   // fractional part (/256)
    input  wire [3:0]  out_base,      // first pin of the OUT group
    input  wire [4:0]  out_count,     // number of pins in the OUT group (0..16)
    input  wire [3:0]  set_base,      // first pin of the SET group
    input  wire [2:0]  set_count,     // number of pins in the SET group (0..7)
    input  wire        out_shiftdir,  // 0: right (LSB first), 1: left (MSB first)
    input  wire [5:0]  start_addr,    // address the PC waits at when en=0
    input  wire [3:0]  in_base,       // "pin 0" for IN and WAIT (relative)
    input  wire        in_shiftdir,   // 0: right (new bits from the top), 1: left (from the bottom)
    input  wire [3:0]  jmp_pin,       // pin that JMP PIN looks at (absolute)
    input  wire        wrap_en,       // 1: wrap_top -> wrap_bottom return is active
    input  wire [5:0]  wrap_top,      // last instruction of the loop
    input  wire [5:0]  wrap_bottom,   // address to return to
    input  wire [3:0]  side_base,     // first pin of side-set (s0)
    input  wire [1:0]  side_count,    // side-set pin count 0..2 (3: reserved = 0)
    input  wire        side_pindir,   // 1: side bits are written to pindirs
    input  wire        side_opt,      // 1: the top side bit is a per-instruction enable
    input  wire        release_on_disable, // 1: no pin is driven when en=0
    input  wire [23:0] cycle_cnt,     // shared counter in core: clocks since reset (IN 010)

    // Instruction memory
    output wire [5:0]  pc_o,          // current PC (for observation/test)
    output wire [5:0]  imem_addr,     // imem read address: next instruction
    input  wire [15:0] instr,         // imem[imem_addr] (combinational)

    // TX FIFO (host -> SM)
    input  wire [31:0] tx_data,
    input  wire        tx_empty,
    output wire        tx_pop,

    // RX FIFO (SM -> host)
    output wire [31:0] rx_data,
    input  wire        rx_full,
    output wire        rx_push,

    // Pins
    input  wire [15:0] pins_in,       // synchronized inputs
    output wire [15:0] pins_out,
    output wire [15:0] pins_mask,     // pins in this SM's groups
    output wire [15:0] pins_oe        // pindirs & mask: driven pins
);

  localparam [3:0] OP_JMP  = 4'h0,
                   OP_WAIT = 4'h1,
                   OP_IN   = 4'h2,
                   OP_OUT  = 4'h3,
                   OP_PULL = 4'h4,   // PULL and PUSH, distinguished by bit7
                   OP_SET  = 4'h7;

  // ---------------------------------------------------------------
  // Block 1: Clock divider -> tick
  // Average period = clkdiv_int + clkdiv_frac/256 clocks
  // ---------------------------------------------------------------
  reg  [16:0] div_cnt;
  reg  [7:0]  frac_acc;
  reg         div_extra;

  wire [16:0] div_limit = {1'b0, clkdiv_int} + {16'd0, div_extra};
  wire        tick      = (div_cnt >= div_limit);
  wire [8:0]  frac_sum  = {1'b0, frac_acc} + {1'b0, clkdiv_frac};

  always @(posedge clk) begin
    if (!rst_n || !en) begin
      div_cnt   <= 17'd1;
      frac_acc  <= 8'd0;
      div_extra <= 1'b0;
    end else if (tick) begin
      div_cnt   <= 17'd1;
      frac_acc  <= frac_sum[7:0];
      div_extra <= frac_sum[8];      // fraction overflowed: the next period is 1 clock longer
    end else begin
      div_cnt   <= div_cnt + 17'd1;
    end
  end

  // ---------------------------------------------------------------
  // Block 2: Decode (instruction fields)
  // instr_q = imem[pc]: read from imem one clock EARLIER (with imem_addr).
  // ---------------------------------------------------------------
  reg  [15:0] instr_q;

  wire [3:0] opcode   = instr_q[15:12];
  wire [2:0] dest     = instr_q[7:5];   // SET/OUT destination, IN source
  wire [4:0] imm5     = instr_q[4:0];   // SET: constant, OUT/IN: bit count
  wire [1:0] jmp_cond = instr_q[7:6];
  wire [5:0] jmp_addr = instr_q[5:0];
  wire       pp_push  = instr_q[7];     // PUSH/PULL select
  wire       pp_blk   = instr_q[6];
  wire       wait_pol = instr_q[7];
  wire [1:0] wait_src = instr_q[6:5];
  wire [3:0] wait_idx = instr_q[3:0];

  // Side-set field: side_bits = side_npin + side_o bits are taken from the top of [11:8].
  // All from flops (instr_q, EXECCTRL): ready early, not on the fetch path.
  wire       side_on   = (side_count == 2'd1) || (side_count == 2'd2);  // 0, 3: none
  wire [1:0] side_npin = side_on ? side_count : 2'd0;                   // side pin count
  wire       side_o    = side_on && side_opt;                            // is there an enable bit
  wire [2:0] side_bits = {1'b0, side_npin} + {2'b00, side_o};            // 0..3
  wire [3:0] delay     = instr_q[11:8] & (4'hF >> side_bits);            // remaining low bits

  // Value bits: from [10:9] if there is an enable bit, else from [11:10] (the top s1 or s0)
  wire [1:0] side_top2 = side_o ? instr_q[10:9] : instr_q[11:10];
  wire [1:0] side_data = (side_npin == 2'd2) ? side_top2                 // s1, s0
                                             : {1'b0, side_top2[1]};     // s0
  wire       side_req  = side_on && (!side_opt || instr_q[11]);         // should it touch the pins

  // Registers
  // Register'lar
  // ---------------------------------------------------------------
  reg [5:0]  pc;
  reg [31:0] x;
  reg [31:0] osr;
  reg [5:0]  osr_cnt;      // bits left in OSR (to be used later)
  reg [31:0] isr;          // input shift register
  reg [3:0]  delay_cnt;
  reg [15:0] pins;
  reg [15:0] pindirs;      // 1: drive, 0: release (all released at reset)

  // ---------------------------------------------------------------
  // WAIT condition
  // ---------------------------------------------------------------
  wire [3:0] wait_rel = in_base + wait_idx;             // 4 bits: wraps at 16
  wire       wait_lvl = wait_src[0] ? pins_in[wait_rel] : pins_in[wait_idx];
  wire       wait_ok  = wait_src[1] | (wait_lvl == wait_pol);   // 1x: reserved, does not wait

  // ---------------------------------------------------------------
  // Block 4: Stall, issue and execute condition
  //   issue: first tick of the instruction (delay done). Ignores stall -> side-set is here.
  //   exec : issue + no stall -> the instruction's own work is here.
  // ---------------------------------------------------------------
  wire is_pull = (opcode == OP_PULL) && !pp_push;
  wire is_push = (opcode == OP_PULL) &&  pp_push;
  wire is_wait = (opcode == OP_WAIT);

  wire stall = (is_pull && pp_blk && tx_empty)
            || (is_push && pp_blk && rx_full)
            || (is_wait && !wait_ok);
  wire issue = en && tick && (delay_cnt == 4'd0);
  wire exec  = issue && !stall;

  assign tx_pop  = exec && is_pull && !tx_empty;
  assign rx_push = exec && is_push;   // full + noblock: FIFO drops it, overflow is set
  assign rx_data = isr;

  // ---------------------------------------------------------------
  // Pin group masks
  // ---------------------------------------------------------------
  wire [15:0] out_ones = (out_count >= 5'd16) ? 16'hFFFF
                                              : ((16'd1 << out_count) - 16'd1);
  wire [15:0] out_mask = out_ones << out_base;
  wire [15:0] set_ones = (16'd1 << set_count) - 16'd1;
  wire [15:0] set_mask = set_ones << set_base;
  wire [15:0] side_ones = (side_npin == 2'd2) ? 16'h0003
                        : (side_npin == 2'd1) ? 16'h0001 : 16'h0000;
  wire [15:0] side_mask = side_ones << side_base;       // pins above 15 drop off (no wrap-around)
  wire [15:0] side_val  = {14'd0, side_data} << side_base;

  // SET: 5-bit constant, aligned to the group
  wire [15:0] set_val = {11'd0, imm5} << set_base;

  // OUT and IN: bit count (1..32, 0 -> 32)
  wire [5:0]  n_bits     = (imm5 == 5'd0) ? 6'd32 : {1'b0, imm5};
  wire [31:0] low_mask   = (n_bits == 6'd32) ? 32'hFFFF_FFFF
                                             : ((32'd1 << n_bits) - 32'd1);

  // OUT: take n bits from OSR
  wire [31:0] out_data    = out_shiftdir ? (osr >> (6'd32 - n_bits))   // top n bits
                                         : (osr & low_mask);           // low n bits
  wire [31:0] osr_shifted = out_shiftdir ? (osr << n_bits) : (osr >> n_bits);
  wire [15:0] out_val     = out_data[15:0] << out_base;

  // IN: take n bits from the source, shift into ISR
  reg  [31:0] in_src;
  always @(*) begin
    case (dest)
      3'b000:  in_src = {16'd0, pins_in >> in_base};   // pins from in_base
      3'b001:  in_src = x;
      3'b010:  in_src = {8'd0, cycle_cnt};             // counter value at this clock
      default: in_src = 32'd0;                         // 011: zeros (others: reserved)
    endcase
  end
  wire [31:0] in_bits     = in_src & low_mask;
  wire [31:0] isr_shifted = in_shiftdir
                          ? ((isr << n_bits) | in_bits)                       // enters from the bottom
                          : ((isr >> n_bits) | (in_bits << (6'd32 - n_bits))); // enters from the top

  // ---------------------------------------------------------------
  // JMP condition
  // ---------------------------------------------------------------
  reg jmp_taken;
  always @(*) begin
    case (jmp_cond)
      2'b00:   jmp_taken = 1'b1;               // always
      2'b01:   jmp_taken = (x != 32'd0);       // x--
      2'b10:   jmp_taken = (x == 32'd0);       // !x
      default: jmp_taken = pins_in[jmp_pin];   // pin
    endcase
  end

  // ---------------------------------------------------------------
  // Fetch: PC and instr_q
  //   nxt: address to go to if no jump (pc+1 or wrap_bottom). Computed only
  //        from flops (pc, EXECCTRL); prepared in PARALLEL with the jump decision.
  //   seq_pc: the value PC takes if this instruction executes. The late
  //        jump decision only enters this last 2:1 mux (the critical path does not grow).
  //   imem_addr: start_addr when the SM is disabled, seq_pc when running.
  //   instr_q is loaded only when PC changes (execute) or the SM is disabled;
  //   during stall/delay it stays fixed together with PC. So stall enters only the
  //   last 2:1 mux, not the imem address path.
  //   instr_q has no reset: when the SM is disabled it is filled with imem[start_addr] every clock.
  // ---------------------------------------------------------------
  wire       at_wrap = wrap_en && (pc == wrap_top);
  wire [5:0] nxt     = at_wrap ? wrap_bottom : pc + 6'd1;
  wire [5:0] seq_pc  = (opcode == OP_JMP && jmp_taken) ? jmp_addr : nxt;
  assign imem_addr   = en ? seq_pc : start_addr;

  always @(posedge clk) begin
    if (!en || exec)
      instr_q <= instr;
  end

  always @(posedge clk) begin
    if (!rst_n)
      pc <= 6'd0;
    else if (!en)
      pc <= start_addr;
    else if (exec)
      pc <= seq_pc;
  end

  // ---------------------------------------------------------------
  // Pin writes: first the instruction itself (exec), then side-set (issue).
  // If both write the same pin, side-set wins (last assignment).
  // When en=0, exec and issue are 0: pins/pindirs do not change.
  // ---------------------------------------------------------------
  reg [15:0] pins_nx, pindirs_nx;
  always @(*) begin
    pins_nx    = pins;
    pindirs_nx = pindirs;

    if (exec) begin
      case (opcode)
        OP_SET: begin
          if (dest == 3'b000) pins_nx    = (pins    & ~set_mask) | (set_val & set_mask);
          if (dest == 3'b100) pindirs_nx = (pindirs & ~set_mask) | (set_val & set_mask);
        end
        OP_OUT: begin
          if (dest == 3'b000) pins_nx    = (pins    & ~out_mask) | (out_val & out_mask);
          if (dest == 3'b100) pindirs_nx = (pindirs & ~out_mask) | (out_val & out_mask);
        end
        default: ;
      endcase
    end

    if (issue && side_req) begin
      if (side_pindir) pindirs_nx = (pindirs_nx & ~side_mask) | (side_val & side_mask);
      else             pins_nx    = (pins_nx    & ~side_mask) | (side_val & side_mask);
    end
  end

  always @(posedge clk) begin
    if (!rst_n) begin
      pins    <= 16'd0;
      pindirs <= 16'd0;
    end else begin
      pins    <= pins_nx;
      pindirs <= pindirs_nx;
    end
  end

  // ---------------------------------------------------------------
  // Block 3 + 5: Delay counter and execute (except pins: above)
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (!rst_n) begin
      x         <= 32'd0;
      osr       <= 32'd0;
      osr_cnt   <= 6'd0;
      isr       <= 32'd0;
      delay_cnt <= 4'd0;
    end else if (!en) begin
      delay_cnt <= 4'd0;
    end else if (tick) begin
      if (delay_cnt != 4'd0) begin
        delay_cnt <= delay_cnt - 4'd1;       // waiting continues
      end else if (!stall) begin
        delay_cnt <= delay;                  // delay of this instruction (without side bits)
                                             // (PC: fetch block above)

        case (opcode)
          OP_SET: begin
            if (dest == 3'b001) x <= {27'd0, imm5};
          end

          OP_OUT: begin
            osr     <= osr_shifted;
            osr_cnt <= (osr_cnt > n_bits) ? (osr_cnt - n_bits) : 6'd0;
            if (dest == 3'b001) x <= out_data;
          end

          OP_IN: begin
            isr <= isr_shifted;
          end

          OP_PULL: begin
            if (is_pull) begin
              osr     <= tx_empty ? x : tx_data;
              osr_cnt <= 6'd32;
            end else begin
              isr     <= 32'd0;              // PUSH: ISR went to the FIFO, clear it
            end
          end

          OP_JMP: begin
            if (jmp_cond == 2'b01) x <= x - 32'd1;   // target: fetch block (seq_pc)
          end

          default: ;                         // WAIT (resolved by stall) and reserved: NOP
        endcase
      end
      // stall: nothing changes, retried on the next tick
    end
  end

  assign pc_o      = pc;
  assign pins_out  = pins;
  assign pins_mask = out_mask | set_mask | side_mask;
  assign pins_oe   = (release_on_disable && !en) ? 16'd0 : (pindirs & pins_mask);

endmodule
