/*
 * uart_tx.v - Hard-coded UART transmitter (Faz 0)
 * "Hello\r\n" stringini surekli gonderir. 8N1, LSB first.
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module uart_tx #(
    parameter integer CLK_HZ = 60_000_000,
    parameter integer BAUD   = 115_200
) (
    input  wire clk,
    input  wire rst_n,
    output wire tx
);

  // ---------------------------------------------------------------
  // Baud divider: 60 MHz / 115200 = 520.83 -> 521 (yuvarlanmis)
  // ---------------------------------------------------------------
  localparam integer DIV = (CLK_HZ + BAUD / 2) / BAUD;
  localparam integer CW  = $clog2(DIV);
  localparam [CW-1:0] DIV_M1 = DIV - 1;   // 520, baud_cnt ile ayni genislikte

  reg [CW-1:0] baud_cnt;   // bir bit suresi boyunca sayar
  reg [3:0]    bit_cnt;    // frame icindeki bit: 0..9
  reg [9:0]    shreg;      // {stop, data[7:0], start}
  reg [2:0]    char_idx;   // stringdeki karakter: 0..6
  reg          busy;       // frame gonderiliyor mu

  wire tick = (baud_cnt == DIV_M1);

  // ---------------------------------------------------------------
  // Karakter ROM'u: "Hello\r\n"
  // ---------------------------------------------------------------
  reg [7:0] ch;
  always @(*) begin
    case (char_idx)
      3'd0:    ch = "H";
      3'd1:    ch = "e";
      3'd2:    ch = "l";
      3'd3:    ch = "l";
      3'd4:    ch = "o";
      3'd5:    ch = 8'h0D;   // \r
      3'd6:    ch = 8'h0A;   // \n
      default: ch = 8'h00;
    endcase
  end

  // ---------------------------------------------------------------
  // Ana mantik
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (!rst_n) begin
      baud_cnt <= 0;
      bit_cnt  <= 0;
      shreg    <= 10'h3FF;   // hat idle'da 1
      char_idx <= 0;
      busy     <= 1'b0;
    end else if (!busy) begin
      // LOAD: siradaki karakteri frame olarak yukle
      shreg    <= {1'b1, ch, 1'b0};
      bit_cnt  <= 0;
      baud_cnt <= 0;
      busy     <= 1'b1;
    end else if (tick) begin
      // SHIFT: bir bit suresi doldu, siradaki bite gec
      baud_cnt <= 0;
      shreg    <= {1'b1, shreg[9:1]};
      if (bit_cnt == 4'd9) begin
        busy     <= 1'b0;
        char_idx <= (char_idx == 3'd6) ? 3'd0 : char_idx + 3'd1;
      end else begin
        bit_cnt  <= bit_cnt + 4'd1;
      end
    end else begin
      baud_cnt <= baud_cnt + 1'b1;
    end
  end

  assign tx = shreg[0];

endmodule
