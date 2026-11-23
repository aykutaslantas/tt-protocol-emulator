/*
 * imem.v - Instruction memory: 1 yazma portu, NPORTS combinational okuma portu
 * Okuma portlari duzlestirilmis bus: port i = raddr[i*AW +: AW], rdata[i*WIDTH +: WIDTH]
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module imem #(
    parameter integer WORDS  = 64,
    parameter integer WIDTH  = 16,
    parameter integer NPORTS = 4,
    parameter integer AW     = $clog2(WORDS)    // adres genisligi (degistirme)
) (
    input  wire                    clk,

    // Yazma portu (spi_host)
    input  wire                    we,
    input  wire [AW-1:0]           waddr,
    input  wire [WIDTH-1:0]        wdata,

    // Okuma portlari (SM'ler)
    input  wire [NPORTS*AW-1:0]    raddr,
    output wire [NPORTS*WIDTH-1:0] rdata
);

  reg [WIDTH-1:0] mem [0:WORDS-1];    // reset yok: SM'ler program yuklenene kadar kapali

  // Yazma: senkron
  always @(posedge clk) begin
    if (we)
      mem[waddr] <= wdata;
  end

  // Okuma: combinational, her port icin ayri bir kopya
  genvar i;
  generate
    for (i = 0; i < NPORTS; i = i + 1) begin : g_rd
      assign rdata[i*WIDTH +: WIDTH] = mem[raddr[i*AW +: AW]];
    end
  endgenerate

endmodule
