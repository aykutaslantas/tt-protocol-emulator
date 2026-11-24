/*
 * host_ctrl.v - spi_slave'den gelen byte akisini komutlara cevirir, core'u yonetir.
 *
 * Frame = CS low araligi. Frame'in ilk byte'i komuttur:
 *   0x01 IMEM_WRITE : addr, sonra (hi, lo) ciftleri; her lo'da yazar, adres++
 *   0x02 REG_WRITE  : reg, b3 b2 b1 b0 (MSB once); 4. byte'ta atomik yazma
 *   0x03 REG_READ   : reg, 4 dummy byte; MISO'dan b3 b2 b1 b0 (anlik goruntu)
 *   0x1n TX_BYTES   : her byte SM n FIFO'suna bir word (shiftdir'e gore hizali)
 *   0x2n TX_WORDS   : her 4 byte (MSB once) SM n FIFO'suna bir word
 *   diger           : frame'in geri kalani yok sayilir
 *
 * Register map:
 *   0x00     CTRL        [NSM-1:0] sm_en
 *   0x01     STATUS      [3:0] tx_full, [7:4] tx_empty, [11:8] tx_overflow
 *                        (yazma: [11:8]'de 1 olan bitlerin overflow'u temizlenir)
 *   0x10+2n  SMn_CLKDIV
 *   0x11+2n  SMn_PINCTRL
 *
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module host_ctrl #(
    parameter integer NSM = 4          // en fazla 4 (STATUS alanlari 4'er bit)
) (
    input  wire              clk,
    input  wire              rst_n,

    // spi_slave tarafi
    input  wire              frame_active,
    input  wire [7:0]        rx_byte,
    input  wire              rx_valid,
    output reg  [7:0]        tx_byte,      // kombinasyonel: spi_slave rx_valid cycle'inda ornekler

    // core: instruction memory
    output reg               imem_we,
    output reg  [5:0]        imem_waddr,
    output reg  [15:0]       imem_wdata,

    // core: TX FIFO'lar
    output reg  [NSM-1:0]    tx_push,
    output reg  [31:0]       tx_push_data,
    output reg  [NSM-1:0]    tx_clear_ovf,
    input  wire [NSM-1:0]    tx_full,
    input  wire [NSM-1:0]    tx_empty,
    input  wire [NSM-1:0]    tx_overflow,

    // core: kontrol ve config
    output reg  [NSM-1:0]    sm_en,
    output reg  [NSM*32-1:0] cfg_clkdiv,
    output reg  [NSM*32-1:0] cfg_pinctrl
);

  // ---------------------------------------------------------------
  // 1. State'ler: "frame'in neresindeyim?"
  // ---------------------------------------------------------------
  localparam [3:0] S_CMD       = 4'd0,
                   S_IMEM_ADDR = 4'd1,
                   S_IMEM_HI   = 4'd2,
                   S_IMEM_LO   = 4'd3,
                   S_WR_ADDR   = 4'd4,
                   S_WR_DATA   = 4'd5,
                   S_RD_ADDR   = 4'd6,
                   S_RD_DATA   = 4'd7,
                   S_TXB       = 4'd8,
                   S_TXW       = 4'd9,
                   S_IGNORE    = 4'd10;

  // Kontrol register'lari (reset'li)
  reg [3:0] state;
  reg [1:0] cnt;          // WR_DATA ve TXW icin byte sayaci (0..3)
  reg [7:0] reg_addr;     // REG_WRITE hedef adresi
  reg [1:0] sm_sel;       // TX_BYTES / TX_WORDS hedef SM'i
  reg [5:0] imem_addr;    // IMEM_WRITE adres sayaci

  // Veri register'lari (reset'siz)
  reg [7:0]  imem_hi;     // instruction'in ust byte'i, lo gelene kadar bekler
  reg [23:0] acc;         // 32-bit kelimenin ilk 3 byte'i
  reg [31:0] rd_shadow;   // REG_READ anlik goruntusu

  // 4. byte geldigi anda tam kelime
  wire [31:0] word = {acc, rx_byte};

  // ---------------------------------------------------------------
  // 2. Register okuma (kombinasyonel). Adres = o an gelen byte.
  // ---------------------------------------------------------------
  reg [31:0] status;
  always @(*) begin
    status             = 32'd0;
    status[0 +: NSM]   = tx_full;
    status[4 +: NSM]   = tx_empty;
    status[8 +: NSM]   = tx_overflow;
  end

  wire rd_is_cfg = (rx_byte[7:4]  == 4'h1) && (rx_byte[3:1]  < NSM);
  wire wr_is_cfg = (reg_addr[7:4] == 4'h1) && (reg_addr[3:1] < NSM);

  reg [31:0] rd_val;
  always @(*) begin
    rd_val = 32'd0;
    if (rx_byte == 8'h00)
      rd_val[0 +: NSM] = sm_en;
    else if (rx_byte == 8'h01)
      rd_val = status;
    else if (rd_is_cfg)
      rd_val = rx_byte[0] ? cfg_pinctrl[rx_byte[3:1]*32 +: 32]
                          : cfg_clkdiv [rx_byte[3:1]*32 +: 32];
  end

  // ---------------------------------------------------------------
  // 3. MISO'ya gidecek byte (kombinasyonel)
  //    spi_slave bunu rx_valid cycle'inda alir ve SONRAKI byte'ta gonderir.
  // ---------------------------------------------------------------
  always @(*) begin
    case (state)
      S_RD_ADDR: tx_byte = rd_val[31:24];      // adres su an geliyor -> b3 hemen hazir
      S_RD_DATA: tx_byte = rd_shadow[23:16];   // b2, b1, b0, sonra 0
      default:   tx_byte = 8'h00;
    endcase
  end

  // TX_BYTES hizalamasi icin hedef SM'in shiftdir biti (PINCTRL[16])
  wire shiftdir_sel = cfg_pinctrl[sm_sel*32 + 16];

  // ---------------------------------------------------------------
  // 4. FSM ve kontrol register'lari
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (!rst_n) begin
      state        <= S_CMD;
      cnt          <= 2'd0;
      reg_addr     <= 8'd0;
      sm_sel       <= 2'd0;
      imem_addr    <= 6'd0;
      imem_we      <= 1'b0;
      imem_waddr   <= 6'd0;
      tx_push      <= {NSM{1'b0}};
      tx_clear_ovf <= {NSM{1'b0}};
      sm_en        <= {NSM{1'b0}};
      cfg_clkdiv   <= {NSM*32{1'b0}};
      cfg_pinctrl  <= {NSM*32{1'b0}};
    end else begin
      // Pulse'lar: varsayilan 0, sadece ilgili cycle'da 1
      imem_we      <= 1'b0;
      tx_push      <= {NSM{1'b0}};
      tx_clear_ovf <= {NSM{1'b0}};

      if (!frame_active) begin
        // CS high: frame bitti, bir sonraki ilk byte yine komut
        state <= S_CMD;
        cnt   <= 2'd0;
      end else if (rx_valid) begin
        case (state)
          S_CMD: begin
            cnt    <= 2'd0;
            sm_sel <= rx_byte[1:0];
            casez (rx_byte)
              8'h01:   state <= S_IMEM_ADDR;
              8'h02:   state <= S_WR_ADDR;
              8'h03:   state <= S_RD_ADDR;
              8'h1?:   state <= (rx_byte[3:0] < NSM) ? S_TXB : S_IGNORE;
              8'h2?:   state <= (rx_byte[3:0] < NSM) ? S_TXW : S_IGNORE;
              default: state <= S_IGNORE;
            endcase
          end

          // --- IMEM_WRITE ---
          S_IMEM_ADDR: begin
            imem_addr <= rx_byte[5:0];
            state     <= S_IMEM_HI;
          end
          S_IMEM_HI: state <= S_IMEM_LO;
          S_IMEM_LO: begin
            imem_we    <= 1'b1;
            imem_waddr <= imem_addr;
            imem_addr  <= imem_addr + 6'd1;
            state      <= S_IMEM_HI;
          end

          // --- REG_WRITE ---
          S_WR_ADDR: begin
            reg_addr <= rx_byte;
            state    <= S_WR_DATA;
          end
          S_WR_DATA: begin
            cnt <= cnt + 2'd1;
            if (cnt == 2'd3) begin
              state <= S_IGNORE;               // fazladan byte gelirse yok say
              if (reg_addr == 8'h00)
                sm_en <= word[NSM-1:0];
              else if (reg_addr == 8'h01)
                tx_clear_ovf <= word[8 +: NSM];
              else if (wr_is_cfg) begin
                if (reg_addr[0]) cfg_pinctrl[reg_addr[3:1]*32 +: 32] <= word;
                else             cfg_clkdiv [reg_addr[3:1]*32 +: 32] <= word;
              end
            end
          end

          // --- REG_READ --- (veri yolu asagida)
          S_RD_ADDR: state <= S_RD_DATA;

          // --- TX_BYTES / TX_WORDS ---
          S_TXB: tx_push[sm_sel] <= 1'b1;
          S_TXW: begin
            cnt <= cnt + 2'd1;
            if (cnt == 2'd3) tx_push[sm_sel] <= 1'b1;
          end

          default: ;                           // S_RD_DATA, S_IGNORE
        endcase
      end
    end
  end

  // ---------------------------------------------------------------
  // 5. Veri yolu (reset yok: gecerli olduklari an kontrol tarafi belirler)
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (rx_valid) begin
      case (state)
        S_IMEM_HI: imem_hi    <= rx_byte;
        S_IMEM_LO: imem_wdata <= {imem_hi, rx_byte};
        S_WR_DATA: acc        <= {acc[15:0], rx_byte};
        S_TXW: begin
          acc <= {acc[15:0], rx_byte};
          if (cnt == 2'd3) tx_push_data <= word;
        end
        S_TXB:     tx_push_data <= shiftdir_sel ? {rx_byte, 24'd0} : {24'd0, rx_byte};
        S_RD_ADDR: rd_shadow  <= rd_val;                       // anlik goruntu
        S_RD_DATA: rd_shadow  <= {rd_shadow[23:0], 8'h00};     // bir byte kaydir
        default: ;
      endcase
    end
  end

endmodule

`default_nettype wire
