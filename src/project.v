
/*
 * Copyright (c) 2026 Aykut Ismet Aslantas, Hayrunisa Iclek
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module tt_um_aykutaslantas_protoemu (
    input  wire [7:0] ui_in,    // Dedicated inputs
    output wire [7:0] uo_out,   // Dedicated outputs
    input  wire [7:0] uio_in,   // IOs: Input path
    output wire [7:0] uio_out,  // IOs: Output path
    output wire [7:0] uio_oe,   // IOs: Enable path (active high: 0=input, 1=output)
    input  wire       ena,      // always 1 when the design is powered, so you can ignore it
    input  wire       clk,      // clock
    input  wire       rst_n     // reset_n - low to reset
);

  wire uart_tx_o;

  uart_tx #(
      .CLK_HZ(60_000_000),
      .BAUD  (115_200)
  ) u_uart_tx (
      .clk  (clk),
      .rst_n(rst_n),
      .tx   (uart_tx_o)
  );

  // uo[0] = UART TX, diger output'lar 0
  assign uo_out  = {7'b0, uart_tx_o};
  assign uio_out = 8'b0;
  assign uio_oe  = 8'b0;   // tum bidir pinler input (high-Z)

  // Kullanilmayan input'lar
  wire _unused = &{ena, ui_in, uio_in, 1'b0};

endmodule
