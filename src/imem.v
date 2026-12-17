/*
 * imem.v - Instruction memory: 1 write port, NPORTS combinational read ports
 * Read ports form a flattened bus: port i = raddr[i*AW +: AW], rdata[i*WIDTH +: WIDTH]
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module imem #(
    parameter integer WORDS  = 64,
    parameter integer WIDTH  = 16,
    parameter integer NPORTS = 4,
    parameter integer AW     = $clog2(WORDS)    // address width (do not change)
) (
    input  wire                    clk,

    // Write port (spi_host)
    input  wire                    we,
    input  wire [AW-1:0]           waddr,
    input  wire [WIDTH-1:0]        wdata,

    // Read ports (SMs)
    input  wire [NPORTS*AW-1:0]    raddr,
    output wire [NPORTS*WIDTH-1:0] rdata
);

  reg [WIDTH-1:0] mem [0:WORDS-1];    // no reset: SMs are disabled until a program is loaded

  // Write: synchronous
  always @(posedge clk) begin
    if (we)
      mem[waddr] <= wdata;
  end

  // Read: combinational, a separate copy for each port
  genvar i;
  generate
    for (i = 0; i < NPORTS; i = i + 1) begin : g_rd
      assign rdata[i*WIDTH +: WIDTH] = mem[raddr[i*AW +: AW]];
    end
  endgenerate

endmodule
