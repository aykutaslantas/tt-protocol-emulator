/*
 * core.v - NSM adet state machine + paylasilan instruction memory + TX/RX FIFO'lar (ISA v1 + wrap + side-set)
 *
 *   - Her SM'in bir TX FIFO'su (host -> SM) ve bir RX FIFO'su (SM -> host) var.
 *   - Tum SM'ler ayni pins_in'i gorur (senkronizasyon project.v'de yapilir).
 *   - Pin birlestirme: bir pinin degerini, o pini SUREN (pins_oe = 1) en buyuk
 *     numarali SM belirler. Kimse surmuyorsa pin degeri 0, pins_driven 0.
 *   - pins_out ve pins_driven flop'tan cikar (registered output).
 *
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module core #(
    parameter integer NSM = 4
) (
    input  wire              clk,
    input  wire              rst_n,

    // Instruction memory yazma (host_ctrl)
    input  wire              imem_we,
    input  wire [5:0]        imem_waddr,
    input  wire [15:0]       imem_wdata,

    // TX FIFO'lar (host -> SM): tek veri bus'i, tx_push hangi FIFO'ya yazilacagini secer
    input  wire [NSM-1:0]    tx_push,
    input  wire [31:0]       tx_push_data,
    output wire [NSM-1:0]    tx_full,
    output wire [NSM-1:0]    tx_empty,
    output wire [NSM-1:0]    tx_overflow,
    input  wire [NSM-1:0]    tx_clear_ovf,

    // RX FIFO'lar (SM -> host): FWFT, SM i'nin siradaki word'u rx_rdata[i*32 +: 32]
    input  wire [NSM-1:0]    rx_pop,
    output wire [NSM*32-1:0] rx_rdata,
    output wire [NSM-1:0]    rx_full,
    output wire [NSM-1:0]    rx_empty,
    output wire [NSM-1:0]    rx_overflow,
    input  wire [NSM-1:0]    rx_clear_ovf,

    // Kontrol ve config (SM i: [i*32 +: 32])
    input  wire [NSM-1:0]    sm_en,
    input  wire [NSM*32-1:0] cfg_clkdiv,    // [31:16] int, [15:8] frac
    input  wire [NSM*32-1:0] cfg_pinctrl,   // [3:0] out_base, [8:4] out_count,
                                            // [12:9] set_base, [15:13] set_count,
                                            // [16] out_shiftdir, [22:17] start_addr,
                                            // [26:23] in_base, [30:27] jmp_pin,
                                            // [31] in_shiftdir
    input  wire [NSM*32-1:0] cfg_execctrl,  // [5:0] wrap_bottom, [11:6] wrap_top,
                                            // [12] wrap_en, [16:13] side_base,
                                            // [18:17] side_count, [19] side_pindir,
                                            // [20] side_opt, [21] release_on_disable
                                            // (diger bitler rezerve)

    // Pinler
    input  wire [15:0]       pins_in,       // senkronize edilmis girisler (project.v)
    output reg  [15:0]       pins_out,      // registered
    output reg  [15:0]       pins_driven    // registered: 1 = bu pin suruluyor
);

  // JMP adres alani 6 bit -> memory 64 word ile sabit
  localparam integer AW = 6;

  wire [NSM*AW-1:0] pcs; // SM'lerin imem okuma adresleri (imem_addr, PC degil)
  wire [NSM*16-1:0] instrs;
  wire [NSM*16-1:0] sm_pins;
  wire [NSM*16-1:0] sm_oes;

  // Ortak cycle sayaci (IN kaynagi 010): reset'ten beri gecen clock sayisi, 24 bitte
  // sarar (40 MHz'de 0.42 s). Butun SM'ler ayni degeri gorur: SM'ler arasi olaylar
  // ayni zaman ekseninde olculur. sm_en'den bagimsiz calisir.
  reg [23:0] cycle_cnt;
  always @(posedge clk) begin
    if (!rst_n) cycle_cnt <= 24'd0;
    else        cycle_cnt <= cycle_cnt + 24'd1;
  end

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
  // Her SM icin: TX FIFO + SM + RX FIFO
  // ---------------------------------------------------------------
  genvar i;
  generate
    for (i = 0; i < NSM; i = i + 1) begin : g_sm
      // Bilerek kullanilmayan bitler: clkdiv[7:0] (CLKDIV'in alt byte'i, readback icin
      // saklaniyor), execctrl[31:22] (rezerve, host_ctrl'den sabit 0).
      /* verilator lint_off UNUSEDSIGNAL */
      wire [31:0] clkdiv   = cfg_clkdiv  [i*32 +: 32];
      wire [31:0] pinctrl  = cfg_pinctrl [i*32 +: 32];
      wire [31:0] execctrl = cfg_execctrl[i*32 +: 32];
      /* verilator lint_on UNUSEDSIGNAL */

      // TX FIFO -> SM
      wire [31:0] txf_data;
      wire        txf_empty;
      wire        txf_pop;

      // SM -> RX FIFO
      wire [31:0] rxf_data;
      wire        rxf_push;
      wire        rxf_full;

      fifo #(
          .WIDTH(32),
          .DEPTH(4)
      ) u_txf (
          .clk           (clk),
          .rst_n         (rst_n),
          .push          (tx_push[i]),
          .push_data     (tx_push_data),
          .full          (tx_full[i]),
          .pop           (txf_pop),
          .pop_data      (txf_data),
          .empty         (txf_empty),
          .overflow      (tx_overflow[i]),
          .clear_overflow(tx_clear_ovf[i])
      );
      assign tx_empty[i] = txf_empty;

      fifo #(
          .WIDTH(32),
          .DEPTH(4)
      ) u_rxf (
          .clk           (clk),
          .rst_n         (rst_n),
          .push          (rxf_push),
          .push_data     (rxf_data),
          .full          (rxf_full),
          .pop           (rx_pop[i]),
          .pop_data      (rx_rdata[i*32 +: 32]),
          .empty         (rx_empty[i]),
          .overflow      (rx_overflow[i]),
          .clear_overflow(rx_clear_ovf[i])
      );
      assign rx_full[i] = rxf_full;

      // pc_o (gozlem/test) ve pins_mask (SM icinde kullaniliyor) core'da bos birakilir.
      /* verilator lint_off PINCONNECTEMPTY */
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
          .in_base     (pinctrl[26:23]),
          .in_shiftdir (pinctrl[31]),
          .jmp_pin     (pinctrl[30:27]),
          .wrap_bottom (execctrl[5:0]),
          .wrap_top    (execctrl[11:6]),
          .wrap_en     (execctrl[12]),
          .side_base   (execctrl[16:13]),
          .side_count  (execctrl[18:17]),
          .side_pindir (execctrl[19]),
          .side_opt    (execctrl[20]),
          .release_on_disable(execctrl[21]),
          .cycle_cnt   (cycle_cnt),
          .pc_o        (),                    // sadece gozlem icin, core'da kullanilmiyor
          .imem_addr   (pcs[i*AW +: AW]),     // prefetch: bir sonraki instruction'in adresi
          .instr       (instrs[i*16 +: 16]),
          .tx_data     (txf_data),
          .tx_empty    (txf_empty),
          .tx_pop      (txf_pop),
          .rx_data     (rxf_data),
          .rx_full     (rxf_full),
          .rx_push     (rxf_push),
          .pins_in     (pins_in),
          .pins_out    (sm_pins[i*16 +: 16]),
          .pins_mask   (),                    // core'da kullanilmiyor (pins_oe yeterli)
          .pins_oe     (sm_oes [i*16 +: 16])
      );
      /* verilator lint_on PINCONNECTEMPTY */
    end
  endgenerate

  // ---------------------------------------------------------------
  // Pin birlestirme (kombinasyonel): dongu kucukten buyuge gider; bir pini
  // suren sonraki (buyuk numarali) SM, oncekinin degerini ezer.
  // Pini grubunda tutup SURMEYEN SM (pindirs = 0) hicbir seyi ezmez.
  // ---------------------------------------------------------------
  reg [15:0] merged_val;
  reg [15:0] merged_oe;
  integer k;
  always @(*) begin
    merged_val = 16'd0;
    merged_oe  = 16'd0;
    for (k = 0; k < NSM; k = k + 1) begin
      merged_val = (merged_val & ~sm_oes[k*16 +: 16])
                 | (sm_pins[k*16 +: 16] & sm_oes[k*16 +: 16]);
      merged_oe  = merged_oe | sm_oes[k*16 +: 16];
    end
  end

  // ---------------------------------------------------------------
  // Registered output: pad'lere giden degerler flop'tan cikar
  // (glitch yok, pad'e giden yol kisa ve her build'de ayni)
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (!rst_n) begin
      pins_out    <= 16'd0;
      pins_driven <= 16'd0;
    end else begin
      pins_out    <= merged_val;
      pins_driven <= merged_oe;
    end
  end

endmodule

`default_nettype wire
