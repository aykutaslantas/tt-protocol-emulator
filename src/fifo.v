/*
 * fifo.v - Senkron FIFO, first-word fall-through (FWFT)
 * pop_data, FIFO bos degilken her zaman siradaki word'u gosterir.
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module fifo #(
    parameter integer WIDTH = 32,
    parameter integer DEPTH = 4       // 2'nin kuvveti, en az 2
) (
    input  wire             clk,
    input  wire             rst_n,

    // Yazma tarafi
    input  wire             push,
    input  wire [WIDTH-1:0] push_data,
    output wire             full,

    // Okuma tarafi
    input  wire             pop,
    output wire [WIDTH-1:0] pop_data,
    output wire             empty,

    // Durum
    output reg              overflow,        // sticky: dolu FIFO'ya yazildi
    input  wire             clear_overflow
);

  localparam integer AW = $clog2(DEPTH);

  reg [WIDTH-1:0] mem [0:DEPTH-1];   // veri: reset yok
  reg [AW-1:0]    wr_ptr;
  reg [AW-1:0]    rd_ptr;
  reg [AW:0]      count;             // 0..DEPTH (1 bit fazla)
  /* verilator lint_off WIDTHTRUNC */  // DEPTH, AW+1 bite sigar (tanim geregi)
  localparam [AW:0] DEPTH_C = DEPTH; // count ile ayni genislikte (Verilator WIDTHEXPAND)
  /* verilator lint_on WIDTHTRUNC */

  assign empty    = (count == 0);
  assign full     = (count == DEPTH_C);
  assign pop_data = mem[rd_ptr];     // FWFT: siradaki word hep cikista

  wire do_push = push && !full;      // doluyken yazma reddedilir
  wire do_pop  = pop  && !empty;     // bosken okuma yok sayilir

  // ---------------------------------------------------------------
  // Veri yolu: reset'siz (bos kutulardaki veri hic kullanilmaz)
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (do_push)
      mem[wr_ptr] <= push_data;
  end

  // ---------------------------------------------------------------
  // Kontrol: isaretciler, sayac, overflow
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (!rst_n) begin
      wr_ptr   <= 0;
      rd_ptr   <= 0;
      count    <= 0;
      overflow <= 1'b0;
    end else begin
      if (do_push) wr_ptr <= wr_ptr + 1'b1;   // DEPTH 2'nin kuvveti: kendiliginden 0'a doner
      if (do_pop)  rd_ptr <= rd_ptr + 1'b1;

      case ({do_push, do_pop})
        2'b10:   count <= count + 1'b1;       // sadece yazma
        2'b01:   count <= count - 1'b1;       // sadece okuma
        default: ;                            // ikisi birden ya da hicbiri
      endcase

      if (push && full)
        overflow <= 1'b1;                     // set, clear'dan oncelikli
      else if (clear_overflow)
        overflow <= 1'b0;
    end
  end

endmodule
