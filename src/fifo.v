/*
 * fifo.v - Synchronous FIFO, first-word fall-through (FWFT)
 * pop_data always shows the next word when the FIFO is not empty.
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module fifo #(
    parameter integer WIDTH = 32,
    parameter integer DEPTH = 4       // power of 2, at least 2
) (
    input  wire             clk,
    input  wire             rst_n,

    // Write side
    input  wire             push,
    input  wire [WIDTH-1:0] push_data,
    output wire             full,

    // Read side
    input  wire             pop,
    output wire [WIDTH-1:0] pop_data,
    output wire             empty,

    // Status
    output reg              overflow,        // sticky: a write hit a full FIFO
    input  wire             clear_overflow
);

  localparam integer AW = $clog2(DEPTH);

  reg [WIDTH-1:0] mem [0:DEPTH-1];   // data: no reset
  reg [AW-1:0]    wr_ptr;
  reg [AW-1:0]    rd_ptr;
  reg [AW:0]      count;             // 0..DEPTH (1 extra bit)
  /* verilator lint_off WIDTHTRUNC */  // DEPTH fits in AW+1 bits (by definition)
  localparam [AW:0] DEPTH_C = DEPTH; // same width as count (Verilator WIDTHEXPAND)
  /* verilator lint_on WIDTHTRUNC */

  assign empty    = (count == 0);
  assign full     = (count == DEPTH_C);
  assign pop_data = mem[rd_ptr];     // FWFT: next word is always at the output

  wire do_push = push && !full;      // write is rejected when full
  wire do_pop  = pop  && !empty;     // read is ignored when empty

  // ---------------------------------------------------------------
  // Data path: no reset (data in empty slots is never used)
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (do_push)
      mem[wr_ptr] <= push_data;
  end

  // ---------------------------------------------------------------
  // Control: pointers, counter, overflow
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (!rst_n) begin
      wr_ptr   <= 0;
      rd_ptr   <= 0;
      count    <= 0;
      overflow <= 1'b0;
    end else begin
      if (do_push) wr_ptr <= wr_ptr + 1'b1;   // DEPTH is a power of 2: wraps to 0 by itself
      if (do_pop)  rd_ptr <= rd_ptr + 1'b1;

      case ({do_push, do_pop})
        2'b10:   count <= count + 1'b1;       // write only
        2'b01:   count <= count - 1'b1;       // read only
        default: ;                            // both at once or neither
      endcase

      if (push && full)
        overflow <= 1'b1;                     // set has priority over clear
      else if (clear_overflow)
        overflow <= 1'b0;
    end
  end

endmodule
