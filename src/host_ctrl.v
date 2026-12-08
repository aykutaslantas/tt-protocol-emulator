/*
 * host_ctrl.v - spi_slave'den gelen byte akisini komutlara cevirir, core'u yonetir.
 *
 * Frame = CS low araligi. Frame'in ilk byte'i komuttur:
 *   0x01 IMEM_WRITE : addr, sonra (hi, lo) ciftleri; her lo'da yazar, adres++
 *   0x02 REG_WRITE  : reg, b3 b2 b1 b0 (MSB once); 4. byte'ta atomik yazma
 *   0x03 REG_READ   : reg, 4 dummy byte; MISO'dan b3 b2 b1 b0 (anlik goruntu)
 *   0x1n TX_BYTES   : her byte SM n FIFO'suna bir word (shiftdir'e gore hizali)
 *   0x2n TX_WORDS   : her 4 byte (MSB once) SM n FIFO'suna bir word
 *   0x3n RX_READ    : dummy byte'lar; MISO'dan SM n RX FIFO'sunun word'leri (MSB once),
 *                     veri komuttan hemen sonraki byte'ta baslar. FIFO bossa word 0 doner
 *                     ve pop yapilmaz. Pop, word'un son byte'i (b0) gonderilmek uzere
 *                     spi_slave'e verildiginde yapilir (commit point). Frame sonunda sadece
 *                     bakilan (peek) sonraki word pop edilmez. Frame bir word'un ortasinda
 *                     biterse o word pop edilmis ama b0'i gonderilmemis olur: host her
 *                     zaman komut + 4n byte okumali (isa.md 7.3).
 *   diger           : frame'in geri kalani yok sayilir
 *
 * Frame sonu: CS'in kalktigi (frame_active=0) cycle'da son byte'in rx_valid'i de
 * gelebilir (host CS'i son SCK'dan hemen sonra kaldirirsa). Bu durumda once byte
 * islenir, sonra state S_CMD'ye doner (FSM'de frame sonu blogu rx_valid'den sonra).
 *
 * Register map:
 *   0x00     CTRL        [NSM-1:0] sm_en
 *   0x01     STATUS      [3:0] tx_full, [7:4] tx_empty, [11:8] tx_overflow,
 *                        [15:12] rx_empty, [19:16] rx_full, [23:20] rx_overflow
 *                        (yazma, W1C: [11:8] ve [23:20]'de 1 olan bitlerin overflow'u temizlenir)
 *   0x10+2n  SMn_CLKDIV
 *   0x11+2n  SMn_PINCTRL
 *   0x18+n   SMn_EXECCTRL [5:0] wrap_bottom, [11:6] wrap_top, [12] wrap_en,
 *                        [16:13] side_base, [18:17] side_count, [19] side_pindir,
 *                        [20] side_opt, [21] release_on_disable
 *                        (diger bitler rezerve: yazma etkisiz, okuma 0. Reset 0 = v1 davranisi)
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

    // core: RX FIFO'lar (SM -> host)
    output reg  [NSM-1:0]    rx_pop,
    output reg  [NSM-1:0]    rx_clear_ovf,
    input  wire [NSM*32-1:0] rx_rdata,     // FWFT: her FIFO'nun bastaki word'u
    input  wire [NSM-1:0]    rx_empty,
    input  wire [NSM-1:0]    rx_full,
    input  wire [NSM-1:0]    rx_overflow,

    // core: kontrol ve config
    output reg  [NSM-1:0]    sm_en,
    output reg  [NSM*32-1:0] cfg_clkdiv,
    output reg  [NSM*32-1:0] cfg_pinctrl,
    output wire [NSM*32-1:0] cfg_execctrl  // SM basina 32 bit port; sadece alt EXEC_W bit flop
);

  // EXECCTRL'de implemente edilen bit sayisi: wrap [12:0] + side-set [21:13].
  // Sadece bu kadar flop vardir; portun ust bitleri sabit 0 (synthesis siler).
  localparam integer EXEC_W = 22;

  // NSM'in 3 ve 4 bitlik halleri: adres alanlariyla ayni genislikte karsilastirma
  // (Verilator WIDTHEXPAND). NSM <= 4 oldugu icin deger degismez.
  /* verilator lint_off WIDTHTRUNC */  // NSM <= 4: 3 bite sigar
  localparam [2:0] NSM_3 = NSM;
  localparam [3:0] NSM_4 = NSM;
  /* verilator lint_on WIDTHTRUNC */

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
                   S_IGNORE    = 4'd10,
                   S_RXR       = 4'd11;

  // Kontrol register'lari (reset'li)
  reg [3:0] state;
  reg [1:0] cnt;          // WR_DATA, TXW ve RXR icin byte sayaci (0..3)
  reg [7:0] reg_addr;     // REG_WRITE hedef adresi
  reg [1:0] sm_sel;       // TX_BYTES / TX_WORDS / RX_READ hedef SM'i
  reg [5:0] imem_addr;    // IMEM_WRITE adres sayaci
  reg       word_ok;      // RX_READ: gonderilen word gercek mi (bakarken FIFO dolu muydu)
  reg [NSM*EXEC_W-1:0] exec_q;   // EXECCTRL: SM basina EXEC_W bit

  // Veri register'lari (reset'siz)
  reg [7:0]  imem_hi;     // instruction'in ust byte'i, lo gelene kadar bekler
  reg [23:0] acc;         // 32-bit kelimenin ilk 3 byte'i
  reg [23:0] rd_shadow;   // REG_READ / RX_READ anlik goruntusu: b2 b1 b0 (b3 dogrudan gider)

  // 4. byte geldigi anda tam kelime
  wire [31:0] word = {acc, rx_byte};

  // EXECCTRL portu: her SM'in EXEC_W biti, ust bitler 0
  genvar g;
  generate
    for (g = 0; g < NSM; g = g + 1) begin : g_exec
      assign cfg_execctrl[g*32 +: 32] = {{(32-EXEC_W){1'b0}}, exec_q[g*EXEC_W +: EXEC_W]};
    end
  endgenerate

  // ---------------------------------------------------------------
  // 2. Register okuma (kombinasyonel). Adres = o an gelen byte.
  // ---------------------------------------------------------------
  reg [31:0] status;
  always @(*) begin
    status             = 32'd0;
    status[0 +: NSM]   = tx_full;
    status[4 +: NSM]   = tx_empty;
    status[8 +: NSM]   = tx_overflow;
    status[12 +: NSM]  = rx_empty;
    status[16 +: NSM]  = rx_full;
    status[20 +: NSM]  = rx_overflow;
  end

  // 0x10..0x17: CLKDIV/PINCTRL. NSM=4 iken [3:1] < 4 kosulu 0x18.. adreslerini disarida birakir.
  wire rd_is_cfg  = (rx_byte[7:4]  == 4'h1)     && (rx_byte[3:1]  < NSM_3);
  wire wr_is_cfg  = (reg_addr[7:4] == 4'h1)     && (reg_addr[3:1] < NSM_3);
  // 0x18..0x1B: EXECCTRL
  wire rd_is_exec = (rx_byte[7:3]  == 5'b00011) && (rx_byte[2:0]  < NSM_3);
  wire wr_is_exec = (reg_addr[7:3] == 5'b00011) && (reg_addr[2:0] < NSM_3);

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
    else if (rd_is_exec)
      rd_val[EXEC_W-1:0] = exec_q[rx_byte[1:0]*EXEC_W +: EXEC_W];
  end

  // RX_READ: hangi SM? Komut byte'inda sm_sel henuz yazilmadi -> rx_byte'tan al
  wire        is_rx_cmd  = (rx_byte[7:4] == 4'h3) && (rx_byte[3:0] < NSM_4);
  wire [1:0]  rx_sel     = (state == S_CMD) ? rx_byte[1:0] : sm_sel;
  wire        rx_head_ok = !rx_empty[rx_sel];
  wire [31:0] rx_word    = rx_head_ok ? rx_rdata[rx_sel*32 +: 32] : 32'd0;  // bossa 0

  // ---------------------------------------------------------------
  // 3. MISO'ya gidecek byte (kombinasyonel)
  //    spi_slave bunu rx_valid cycle'inda alir ve SONRAKI byte'ta gonderir.
  // ---------------------------------------------------------------
  always @(*) begin
    case (state)
      // RX_READ: ilk word'un b3'u, sadece komut byte'inin rx_valid cycle'inda. Frame
      // basinda (cs_fall) rx_byte onceki frame'in son byte'idir: orada MISO 0 kalir.
      S_CMD:     tx_byte = (rx_valid && is_rx_cmd) ? rx_word[31:24] : 8'h00;
      S_RD_ADDR: tx_byte = rd_val[31:24];      // adres su an geliyor -> b3 hemen hazir
      S_RD_DATA: tx_byte = rd_shadow[23:16];   // b2, b1, b0, sonra 0
      S_RXR:     tx_byte = (cnt == 2'd0) ? rx_word[31:24]       // yeni word'e bak (peek)
                                         : rd_shadow[23:16];    // b2, b1, b0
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
      rx_pop       <= {NSM{1'b0}};
      rx_clear_ovf <= {NSM{1'b0}};
      word_ok      <= 1'b0;
      sm_en        <= {NSM{1'b0}};
      cfg_clkdiv   <= {NSM*32{1'b0}};
      cfg_pinctrl  <= {NSM*32{1'b0}};
      exec_q       <= {NSM*EXEC_W{1'b0}};
    end else begin
      // Pulse'lar: varsayilan 0, sadece ilgili cycle'da 1
      imem_we      <= 1'b0;
      tx_push      <= {NSM{1'b0}};
      tx_clear_ovf <= {NSM{1'b0}};
      rx_pop       <= {NSM{1'b0}};
      rx_clear_ovf <= {NSM{1'b0}};

      if (rx_valid) begin
        case (state)
          S_CMD: begin
            cnt    <= 2'd0;
            sm_sel <= rx_byte[1:0];
            casez (rx_byte)
              8'h01:   state <= S_IMEM_ADDR;
              8'h02:   state <= S_WR_ADDR;
              8'h03:   state <= S_RD_ADDR;
              8'h1?:   state <= (rx_byte[3:0] < NSM_4) ? S_TXB : S_IGNORE;
              8'h2?:   state <= (rx_byte[3:0] < NSM_4) ? S_TXW : S_IGNORE;
              8'h3?:   if (is_rx_cmd) begin
                         state   <= S_RXR;
                         cnt     <= 2'd1;          // ilk word'un b3'u bu byte'ta verildi
                         word_ok <= rx_head_ok;
                       end else
                         state   <= S_IGNORE;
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
              else if (reg_addr == 8'h01) begin
                tx_clear_ovf <= word[8 +: NSM];
                rx_clear_ovf <= word[20 +: NSM];
              end
              else if (wr_is_cfg) begin
                if (reg_addr[0]) cfg_pinctrl[reg_addr[3:1]*32 +: 32] <= word;
                else             cfg_clkdiv [reg_addr[3:1]*32 +: 32] <= word;
              end
              else if (wr_is_exec)
                exec_q[reg_addr[1:0]*EXEC_W +: EXEC_W] <= word[EXEC_W-1:0];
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

          // --- RX_READ ---
          // cnt 0: yeni word'e bak (peek), 1-2: kaydir, 3: son byte verildi -> pop (commit)
          S_RXR: begin
            cnt <= cnt + 2'd1;
            if (cnt == 2'd0) word_ok <= rx_head_ok;
            if (cnt == 2'd3) rx_pop[sm_sel] <= word_ok;
          end

          default: ;                           // S_RD_DATA, S_IGNORE
        endcase
      end

      // Frame sonu (CS high): bir sonraki ilk byte yine komut.
      // Bu blok rx_valid'den SONRA olmali: CS, son byte'in rx_valid'i ile ayni cycle'da
      // kalkabilir. O zaman once yukarida byte islenir (commit), sonra burada state
      // sifirlanir (ayni register'a son nonblocking atama kazanir).
      if (!frame_active) begin
        state <= S_CMD;
        cnt   <= 2'd0;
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
        S_RD_ADDR: rd_shadow  <= rd_val[23:0];                 // anlik goruntu (b2 b1 b0)
        S_RD_DATA: rd_shadow  <= {rd_shadow[15:0], 8'h00};     // bir byte kaydir
        S_CMD:     if (is_rx_cmd) rd_shadow <= rx_word[23:0];   // RX_READ: ilk word
        S_RXR:     rd_shadow  <= (cnt == 2'd0) ? rx_word[23:0]              // yeni word
                                               : {rd_shadow[15:0], 8'h00};  // kaydir
        default: ;
      endcase
    end
  end

endmodule

`default_nettype wire
