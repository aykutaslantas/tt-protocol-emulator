/*
 * spi_slave.v - SPI slave (mode 0, MSB first), oversampling with the 60 MHz system clock
 * SCK/CS/MOSI are asynchronous inputs: they pass a 2-FF synchronizer, single clock domain.
 * Byte interface: rx_byte/rx_valid (received), tx_byte (next byte to send).
 *
 * tx_byte contract: spi_slave samples tx_byte at two moments:
 *   - in the cycle where frame_start is set (for the first byte of the packet)
 *   - in the cycle where rx_valid=1 (for the next byte)
 * host_ctrl must keep tx_byte ready in these cycles (it may be combinational).
 *
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module spi_slave (
    input  wire       clk,
    input  wire       rst_n,

    // SPI pins (asynchronous)
    input  wire       sck_i,
    input  wire       cs_n_i,
    input  wire       mosi_i,
    output wire       miso_o,

    // Byte interface (clk domain)
    output wire       frame_start,    // 1 cycle: CS fell, new packet
    output wire       frame_active,   // CS active (synchronized)
    output reg  [7:0] rx_byte,        // last received byte
    output reg        rx_valid,       // 1 cycle: rx_byte is new
    input  wire [7:0] tx_byte         // next byte to send
);

  // ---------------------------------------------------------------
  // Layer 1: Synchronization + edge detection
  // ---------------------------------------------------------------
  reg [2:0] sck_s;     // [0],[1]: synchronizer, [2]: previous value for edge detection
  reg [2:0] cs_s;
  reg [1:0] mosi_s;

  always @(posedge clk) begin
    if (!rst_n) begin
      sck_s  <= 3'b000;
      cs_s   <= 3'b111;              // CS is 1 when idle
      mosi_s <= 2'b00;
    end else begin
      sck_s  <= {sck_s[1:0], sck_i};
      cs_s   <= {cs_s[1:0], cs_n_i};
      mosi_s <= {mosi_s[0], mosi_i};
    end
  end

  wire sck_rise  = (sck_s[2:1] == 2'b01);   // was 0, now 1
  wire cs_active = !cs_s[1];
  wire cs_fall   = (cs_s[2:1] == 2'b10);    // was 1, now 0
  wire mosi_bit  = mosi_s[1];               // same delay as sck_s[1]

  assign frame_start  = cs_fall;
  assign frame_active = cs_active;

  // ---------------------------------------------------------------
  // Layer 2: bit <-> byte
  // ---------------------------------------------------------------
  reg [2:0] bit_cnt;
  reg [6:0] rx_shift;                // last 7 bits; the 8th bit goes directly to rx_byte
  reg [7:0] tx_shift;

  always @(posedge clk) begin
    if (!rst_n || !cs_active) begin
      bit_cnt  <= 3'd0;
      rx_shift <= 7'd0;
      rx_valid <= 1'b0;
      tx_shift <= 8'd0;              // MISO = 0 while CS is inactive
    end else begin
      rx_valid <= 1'b0;

      // MISO: tx_byte is loaded at packet start and at the end of each byte,
      // in between it shifts left by one bit on each SCK rising edge.
      if (cs_fall || rx_valid)
        tx_shift <= tx_byte;
      else if (sck_rise)
        tx_shift <= {tx_shift[6:0], 1'b0};

      // MOSI: one bit on each SCK rising edge, one byte every 8 bits
      if (sck_rise) begin
        rx_shift <= {rx_shift[5:0], mosi_bit};
        bit_cnt  <= bit_cnt + 3'd1;
        if (bit_cnt == 3'd7)
          rx_valid <= 1'b1;
      end
    end
  end

  always @(posedge clk) begin
    if (!rst_n)
      rx_byte <= 8'd0;
    else if (cs_active && sck_rise && bit_cnt == 3'd7)
      rx_byte <= {rx_shift[6:0], mosi_bit};
  end

  assign miso_o = tx_shift[7];       // directly the flop output

endmodule
