/*
 * core.v - NSM adet state machine + paylasilan instruction memory + TX FIFO'lar
 * Pin birlestirme: her pinin degerini, o pini grubunda tutan en buyuk numarali SM belirler.
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module core #(
    parameter integer NSM = 4
) (
    input  wire              clk,
    input  wire              rst_n,

    // Instruction memory yazma (spi_host)
    input  wire              imem_we,
    input  wire [5:0]        imem_waddr,
    input  wire [15:0]       imem_wdata,

    // TX FIFO'lar: tek veri bus'i, tx_push hangi FIFO'ya yazilacagini secer
    input  wire [NSM-1:0]    tx_push,
    input  wire [31:0]       tx_push_data,
    output wire [NSM-1:0]    tx_full,
    output wire [NSM-1:0]    tx_empty,
    output wire [NSM-1:0]    tx_overflow,
    input  wire [NSM-1:0]    tx_clear_ovf,

    // Kontrol ve config (SM i: [i*32 +: 32])
    input  wire [NSM-1:0]    sm_en,
    input  wire [NSM*32-1:0] cfg_clkdiv,    // [31:16] int, [15:8] frac
    input  wire [NSM*32-1:0] cfg_pinctrl,   // [3:0] out_base, [8:4] out_count,
                                            // [12:9] set_base, [15:13] set_count,
                                            // [16] shiftdir, [22:17] start_addr

    // Pinler
    output reg  [15:0]       pins_out,
    output reg  [15:0]       pins_driven
);

  // ISA v0: JMP adres alani 6 bit -> memory 64 word ile sabit
  localparam integer AW = 6;

  wire [NSM*AW-1:0] pcs;
  wire [NSM*16-1:0] instrs;
  wire [NSM*16-1:0] sm_pins;
  wire [NSM*16-1:0] sm_masks;

  // ---------------------------------------------------------------
  // Paylasilan instruction memory
  // ---------------------------------------------------------------
  imem #(
      .WORDS (64),
      .WIDTH (16),
      .NPORTS(NSM)
  ) u_imem (
      .clk  (clk),
      .we   (imem_we),
      .waddr(imem_waddr),
      .wdata(imem_wdata),
      .raddr(pcs),
      .rdata(instrs)
  );

  // ---------------------------------------------------------------
  // Her SM icin: bir TX FIFO + bir SM
  // ---------------------------------------------------------------
  genvar i;
  generate
    for (i = 0; i < NSM; i = i + 1) begin : g_sm
      wire [31:0] clkdiv  = cfg_clkdiv [i*32 +: 32];
      wire [31:0] pinctrl = cfg_pinctrl[i*32 +: 32];

      wire [31:0] fifo_data;
      wire        fifo_empty;
      wire        fifo_pop;

      fifo #(
          .WIDTH(32),
          .DEPTH(4)
      ) u_txf (
          .clk           (clk),
          .rst_n         (rst_n),
          .push          (tx_push[i]),
          .push_data     (tx_push_data),
          .full          (tx_full[i]),
          .pop           (fifo_pop),
          .pop_data      (fifo_data),
          .empty         (fifo_empty),
          .overflow      (tx_overflow[i]),
          .clear_overflow(tx_clear_ovf[i])
      );

      sm u_sm (
          .clk         (clk),
          .rst_n       (rst_n),
          .en          (sm_en[i]),
          .clkdiv_int  (clkdiv[31:16]),
          .clkdiv_frac (clkdiv[15:8]),
          .out_base    (pinctrl[3:0]),
          .out_count   (pinctrl[8:4]),
          .set_base    (pinctrl[12:9]),
          .set_count   (pinctrl[15:13]),
          .out_shiftdir(pinctrl[16]),
          .start_addr  (pinctrl[22:17]),
          .pc_o        (pcs[i*AW +: AW]),
          .instr       (instrs[i*16 +: 16]),
          .tx_data     (fifo_data),
          .tx_empty    (fifo_empty),
          .tx_pop      (fifo_pop),
          .pins_out    (sm_pins [i*16 +: 16]),
          .pins_mask   (sm_masks[i*16 +: 16])
      );
	assign tx_empty[i] = fifo_empty;
    end
  endgenerate

  // ---------------------------------------------------------------
  // Pin birlestirme: dongu kucukten buyuge gider, sonraki (buyuk numarali)
  // SM ayni pini isterse oncekinin degerini ezer.
  // ---------------------------------------------------------------
  integer k;
  always @(*) begin
    pins_out    = 16'd0;
    pins_driven = 16'd0;
    for (k = 0; k < NSM; k = k + 1) begin
      pins_out    = (pins_out & ~sm_masks[k*16 +: 16])
                  | (sm_pins[k*16 +: 16] & sm_masks[k*16 +: 16]);
      pins_driven = pins_driven | sm_masks[k*16 +: 16];
    end
  end

endmodule
