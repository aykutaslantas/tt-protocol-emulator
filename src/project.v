/*
 * Copyright (c) 2026 Aykut Ismet Aslantas, Hayrunisa Iclek
 * SPDX-License-Identifier: Apache-2.0
 *
 * Protocol Emulator: 4 programmable state machines (PIO-like), managed over SPI.
 *
 *   RP2350 --SPI--> spi_slave --byte--> host_ctrl <--> core (4 SM + imem + TX/RX FIFO) <--> pins
 *
 * Pins:
 *   ui_in[4]  SPI CS_n      ui_in[5]  SPI SCK      ui_in[6]  SPI MOSI
 *   uo_out[7] SPI MISO      uo_out[6:0] SM pin 0..6 (output)
 *   uio[7:0]  SM pin 8..15  (output + input; direction: uio_oe = pins_driven, all inputs during reset)
 *   The SM pin 7 output is not connected to a physical pin (uo_out[7] is used for MISO).
 *
 * SM inputs (pins_in, 2-FF synchronized, 2 cycles latency):
 *   [3:0] = ui_in[3:0], [7] = ui_in[7], [6:4] = 0, [15:8] = uio_in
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

  localparam integer NSM = 4;

  // ---------------------------------------------------------------
  // Reset synchronizer: rst_n comes asynchronously from the RP2350.
  // Release (0->1) is aligned to the clock, all modules wake up in the same cycle.
  // ---------------------------------------------------------------
  reg rst_ff1, rst_ff2;
  always @(posedge clk) begin
    rst_ff1 <= rst_n;     // stage 1: may be metastable
    rst_ff2 <= rst_ff1;   // stage 2: a full cycle to settle
  end
  wire rst_n_s = rst_ff2;

  // ---------------------------------------------------------------
  // Input synchronizer: the pins read by the SMs are also asynchronous.
  // Synchronized ONCE at the chip input, all SMs see the same pins_in.
  // SPI pins (ui_in[6:4]) are not here: spi_slave has its own synchronizer.
  // No reset: the value settles by itself in 2 cycles.
  // ---------------------------------------------------------------
  wire [15:0] pins_raw = {uio_in, ui_in[7], 3'b000, ui_in[3:0]};
  reg  [15:0] pins_ff1, pins_ff2;
  always @(posedge clk) begin
    pins_ff1 <= pins_raw;
    pins_ff2 <= pins_ff1;
  end
  wire [15:0] pins_in = pins_ff2;

  // ---------------------------------------------------------------
  // Interconnect wires
  // ---------------------------------------------------------------
  // spi_slave <-> host_ctrl
  wire             frame_start;
  wire             frame_active;
  wire [7:0]       rx_byte;
  wire             rx_valid;
  wire [7:0]       tx_byte;
  wire             miso;

  // host_ctrl <-> core
  wire             imem_we;
  wire [5:0]       imem_waddr;
  wire [15:0]      imem_wdata;
  wire [NSM-1:0]   tx_push;
  wire [31:0]      tx_push_data;
  wire [NSM-1:0]   tx_clear_ovf;
  wire [NSM-1:0]   tx_full;
  wire [NSM-1:0]   tx_empty;
  wire [NSM-1:0]   tx_overflow;
  wire [NSM-1:0]   rx_pop;
  wire [NSM*32-1:0] rx_rdata;
  wire [NSM-1:0]   rx_empty;
  wire [NSM-1:0]   rx_full;
  wire [NSM-1:0]   rx_overflow;
  wire [NSM-1:0]   rx_clear_ovf;
  wire [NSM-1:0]   sm_en;
  wire [NSM*32-1:0] cfg_clkdiv;
  wire [NSM*32-1:0] cfg_pinctrl;
  wire [NSM*32-1:0] cfg_execctrl;

  // core -> pins
  wire [15:0]      pins_out;
  wire [15:0]      pins_driven;

  // ---------------------------------------------------------------
  // Modules
  // ---------------------------------------------------------------
  spi_slave u_spi (
      .clk         (clk),
      .rst_n       (rst_n_s),
      .sck_i       (ui_in[5]),
      .cs_n_i      (ui_in[4]),
      .mosi_i      (ui_in[6]),
      .miso_o      (miso),
      .frame_start (frame_start),
      .frame_active(frame_active),
      .rx_byte     (rx_byte),
      .rx_valid    (rx_valid),
      .tx_byte     (tx_byte)
  );

  host_ctrl #(
      .NSM(NSM)
  ) u_host (
      .clk         (clk),
      .rst_n       (rst_n_s),
      .frame_active(frame_active),
      .rx_byte     (rx_byte),
      .rx_valid    (rx_valid),
      .tx_byte     (tx_byte),
      .imem_we     (imem_we),
      .imem_waddr  (imem_waddr),
      .imem_wdata  (imem_wdata),
      .tx_push     (tx_push),
      .tx_push_data(tx_push_data),
      .tx_clear_ovf(tx_clear_ovf),
      .tx_full     (tx_full),
      .tx_empty    (tx_empty),
      .tx_overflow (tx_overflow),
      .rx_pop      (rx_pop),
      .rx_clear_ovf(rx_clear_ovf),
      .rx_rdata    (rx_rdata),
      .rx_empty    (rx_empty),
      .rx_full     (rx_full),
      .rx_overflow (rx_overflow),
      .sm_en       (sm_en),
      .cfg_clkdiv  (cfg_clkdiv),
      .cfg_pinctrl (cfg_pinctrl),
      .cfg_execctrl(cfg_execctrl)
  );

  core #(
      .NSM(NSM)
  ) u_core (
      .clk         (clk),
      .rst_n       (rst_n_s),
      .imem_we     (imem_we),
      .imem_waddr  (imem_waddr),
      .imem_wdata  (imem_wdata),
      .tx_push     (tx_push),
      .tx_push_data(tx_push_data),
      .tx_full     (tx_full),
      .tx_empty    (tx_empty),
      .tx_overflow (tx_overflow),
      .tx_clear_ovf(tx_clear_ovf),
      .rx_pop      (rx_pop),
      .rx_rdata    (rx_rdata),
      .rx_full     (rx_full),
      .rx_empty    (rx_empty),
      .rx_overflow (rx_overflow),
      .rx_clear_ovf(rx_clear_ovf),
      .sm_en       (sm_en),
      .cfg_clkdiv  (cfg_clkdiv),
      .cfg_pinctrl (cfg_pinctrl),
      .cfg_execctrl(cfg_execctrl),
      .pins_in     (pins_in),
      .pins_out    (pins_out),
      .pins_driven (pins_driven)
  );

  // ---------------------------------------------------------------
  // Pins
  // ---------------------------------------------------------------
  assign uo_out  = {miso, pins_out[6:0]};
  assign uio_out = pins_out[15:8];

  // Combinational disable with raw rst_n: as soon as reset arrives (without waiting for the clock)
  // all uio pins become high-Z. On the board the RP2350 may also drive the same pins.
  assign uio_oe  = rst_n ? pins_driven[15:8] : 8'h00;

  // Unused signals
  wire _unused = &{ena, frame_start, pins_out[7], pins_driven[7:0], 1'b0};

endmodule
