/*
 * spi_slave.v - SPI slave (mode 0, MSB once), 60 MHz sistem clock'u ile oversampling
 * SCK/CS/MOSI asenkron girislerdir: 2-FF synchronizer'dan gecer, tek clock domain'i.
 * Byte arayuzu: rx_byte/rx_valid (alinan), tx_byte (gonderilecek siradaki byte).
 *
 * tx_byte sozlesmesi: spi_slave tx_byte'i iki anda ornekler:
 *   - frame_start oldugu cycle'da (paketin ilk byte'i icin)
 *   - rx_valid=1 oldugu cycle'da (bir sonraki byte icin)
 * host_ctrl bu cycle'larda tx_byte'i hazir tutmalidir (combinational olabilir).
 *
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module spi_slave (
    input  wire       clk,
    input  wire       rst_n,

    // SPI pinleri (asenkron)
    input  wire       sck_i,
    input  wire       cs_n_i,
    input  wire       mosi_i,
    output wire       miso_o,

    // Byte arayuzu (clk domain)
    output wire       frame_start,    // 1 cycle: CS dustu, yeni paket
    output wire       frame_active,   // CS aktif (senkronize)
    output reg  [7:0] rx_byte,        // son alinan byte
    output reg        rx_valid,       // 1 cycle: rx_byte yeni
    input  wire [7:0] tx_byte         // gonderilecek siradaki byte
);

  // ---------------------------------------------------------------
  // Katman 1: Senkronizasyon + kenar tespiti
  // ---------------------------------------------------------------
  reg [2:0] sck_s;     // [0],[1]: synchronizer, [2]: kenar tespiti icin onceki deger
  reg [2:0] cs_s;
  reg [1:0] mosi_s;

  always @(posedge clk) begin
    if (!rst_n) begin
      sck_s  <= 3'b000;
      cs_s   <= 3'b111;              // CS idle'da 1
      mosi_s <= 2'b00;
    end else begin
      sck_s  <= {sck_s[1:0], sck_i};
      cs_s   <= {cs_s[1:0], cs_n_i};
      mosi_s <= {mosi_s[0], mosi_i};
    end
  end

  wire sck_rise  = (sck_s[2:1] == 2'b01);   // once 0, simdi 1
  wire cs_active = !cs_s[1];
  wire cs_fall   = (cs_s[2:1] == 2'b10);    // once 1, simdi 0
  wire mosi_bit  = mosi_s[1];               // sck_s[1] ile ayni gecikmede

  assign frame_start  = cs_fall;
  assign frame_active = cs_active;

  // ---------------------------------------------------------------
  // Katman 2: bit <-> byte
  // ---------------------------------------------------------------
  reg [2:0] bit_cnt;
  reg [6:0] rx_shift;                // son 7 bit; 8. bit dogrudan rx_byte'a gider
  reg [7:0] tx_shift;

  always @(posedge clk) begin
    if (!rst_n || !cs_active) begin
      bit_cnt  <= 3'd0;
      rx_shift <= 7'd0;
      rx_valid <= 1'b0;
      tx_shift <= 8'd0;              // CS pasifken MISO = 0
    end else begin
      rx_valid <= 1'b0;

      // MISO: paket basinda ve her byte sonunda tx_byte yuklenir,
      // aradaki her SCK yukselen kenarinda bir bit sola kayar.
      if (cs_fall || rx_valid)
        tx_shift <= tx_byte;
      else if (sck_rise)
        tx_shift <= {tx_shift[6:0], 1'b0};

      // MOSI: her SCK yukselen kenarinda bir bit, 8 bitte bir byte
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

  assign miso_o = tx_shift[7];       // dogrudan flop cikisi

endmodule
