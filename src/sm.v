/*
 * sm.v - Protocol emulator state machine (ISA v1 + wrap + side-set, next-PC prefetch)
 * SPDX-License-Identifier: Apache-2.0
 *
 * Instruction (16 bit): [15:12] opcode, [11:8] delay/side-set, [7:0] operand
 *   0x0 JMP   [7:6] kosul: 00 her zaman, 01 x!=0 (x--), 10 x==0, 11 pins_in[jmp_pin]
 *             [5:0] adres
 *   0x1 WAIT  [7] beklenen seviye, [6:5] kaynak: 00 mutlak pin, 01 in_base'e gore
 *             [3:0] pin no. Kosul saglanana kadar stall.
 *   0x2 IN    [7:5] kaynak: 000 pinler (in_base'ten), 001 x, 010 cycle sayaci,
 *             011 sifirlar
 *             [4:0] bit sayisi (0 = 32). Bitler ISR'a kayar.
 *   0x3 OUT   [7:5] hedef: 000 pinler, 001 x, 100 pindirs; [4:0] bit sayisi (0 = 32)
 *   0x4 PULL  [7]=0, [6] block: TX FIFO -> OSR (bos ve block=0 ise OSR <= x)
 *       PUSH  [7]=1, [6] block: ISR -> RX FIFO, ISR <= 0
 *             (dolu ve block=0 ise push yine verilir: FIFO veriyi atar, overflow kalkar)
 *   0x7 SET   [7:5] hedef: 000 pinler, 001 x, 100 pindirs; [4:0] sabit
 *   Diger opcode'lar: NOP (rezerve).
 *
 * Her instruction 1 tick + delay tick surer (stall haric).
 *
 * Wrap (EXECCTRL): wrap_en=1 iken wrap_top adresindeki instruction jump ETMEDEN
 * execute olursa sonraki PC pc+1 yerine wrap_bottom olur. Ekstra tick harcamaz.
 * Kosulu tutmayan (alinmayan) JMP de wrap eder; alinan JMP her zaman kazanir.
 * wrap_en=0 (reset) -> v1 davranisi.
 *
 * Side-set (EXECCTRL): delay alaninin [11:8] ustunden side_count + side_opt bit alinir,
 * delay kalan alt bitlerdir:
 *   side_count side_opt | [11] [10] [9] [8] | delay
 *       0        -      |  d3   d2  d1  d0  | 0-15 (v1)
 *       1        0      |  s0   d2  d1  d0  | 0-7
 *       2        0      |  s1   s0  d1  d0  | 0-3
 *       1        1      |  en   s0  d1  d0  | 0-3
 *       2        1      |  en   s1  s0  d0  | 0-1
 *   side_count = 3 rezerve: side-set yok (delay 4 bit). s0 -> side_base, s1 -> side_base+1
 *   (15'in ustundeki pinler gruba girmez). side_opt=1 iken en=0 olan instruction side
 *   pinlerine dokunmaz. side_pindir=1: side bitleri pins yerine pindirs'e yazilir (open drain).
 *   ZAMAN: side-set instruction ISSUE edildiginde uygulanir (en && tick && delay_cnt==0),
 *   stall'dan bagimsiz. "wait 1 pin SCL side 0" once SCL'yi birakir, sonra bekler.
 *   Stall boyunca her tick ayni deger tekrar yazilir (etkisiz).
 *   ONCELIK: ayni instruction OUT/SET ile bir side pinine de yazarsa side-set kazanir.
 *   Side pinleri pin maskesine eklenir (core.v'deki birlestirme onlari da gorur).
 *
 * release_on_disable (EXECCTRL): 1 iken SM kapaliyken hicbir pini surmez (pins_oe = 0).
 * pindirs korunur: SM yeniden acilinca pinler geri gelir. 0 (reset) -> v1 davranisi.
 *
 * Fetch (next-PC prefetch): imem, bir SONRAKI clock'ta gecerli olacak PC ile
 * okunur (imem_addr) ve sonuc instr_q flop'una yazilir. Boylece instr_q her
 * zaman imem[pc]'yi tutar ve decode/execute imem okumasini beklemez. Program
 * acisindan zamanlama v1 ile birebir aynidir (JMP aninda etki eder).
 * Kural: calisan SM, PC'sindeki word'un bir kopyasini tutar. O word yeniden
 * yazilirsa yeni deger SM o adrese bir sonraki gidisinde etkili olur. SM'in bir
 * adrese gectigi clock'ta o adres yazilirsa SM eski word'u alir. SM'in ugramadigi
 * adreslere yazmanin etkisi yoktur (calisan SM'ler varken program yuklenebilir). isa.md 3.2
 */

`default_nettype none

module sm (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        en,

    // Config (PINCTRL / CLKDIV / EXECCTRL register'larindan)
    input  wire [15:0] clkdiv_int,    // tick periyodunun tam kismi
    input  wire [7:0]  clkdiv_frac,   // kesirli kisim (/256)
    input  wire [3:0]  out_base,      // OUT grubunun ilk pini
    input  wire [4:0]  out_count,     // OUT grubunda kac pin (0..16)
    input  wire [3:0]  set_base,      // SET grubunun ilk pini
    input  wire [2:0]  set_count,     // SET grubunda kac pin (0..7)
    input  wire        out_shiftdir,  // 0: saga (LSB once), 1: sola (MSB once)
    input  wire [5:0]  start_addr,    // en=0 iken PC'nin bekledigi adres
    input  wire [3:0]  in_base,       // IN ve WAIT(goreli) icin "pin 0"
    input  wire        in_shiftdir,   // 0: saga (yeni bitler ustten), 1: sola (alttan)
    input  wire [3:0]  jmp_pin,       // JMP PIN'in baktigi pin (mutlak)
    input  wire        wrap_en,       // 1: wrap_top -> wrap_bottom donusu aktif
    input  wire [5:0]  wrap_top,      // dongunun son instruction'i
    input  wire [5:0]  wrap_bottom,   // donulecek adres
    input  wire [3:0]  side_base,     // side-set'in ilk pini (s0)
    input  wire [1:0]  side_count,    // side-set pin sayisi 0..2 (3: rezerve = 0)
    input  wire        side_pindir,   // 1: side bitleri pindirs'e yazilir
    input  wire        side_opt,      // 1: en ustteki side biti instruction basina enable
    input  wire        release_on_disable, // 1: en=0 iken hicbir pin surulmez
    input  wire [23:0] cycle_cnt,     // core'daki ortak sayac: reset'ten beri clock (IN 010)

    // Instruction memory
    output wire [5:0]  pc_o,          // o anki PC (gozlem/test icin)
    output wire [5:0]  imem_addr,     // imem okuma adresi: bir sonraki instruction
    input  wire [15:0] instr,         // imem[imem_addr] (combinational)

    // TX FIFO (host -> SM)
    input  wire [31:0] tx_data,
    input  wire        tx_empty,
    output wire        tx_pop,

    // RX FIFO (SM -> host)
    output wire [31:0] rx_data,
    input  wire        rx_full,
    output wire        rx_push,

    // Pinler
    input  wire [15:0] pins_in,       // senkronize edilmis girisler
    output wire [15:0] pins_out,
    output wire [15:0] pins_mask,     // bu SM'in gruplarindaki pinler
    output wire [15:0] pins_oe        // pindirs & mask: suren pinler
);

  localparam [3:0] OP_JMP  = 4'h0,
                   OP_WAIT = 4'h1,
                   OP_IN   = 4'h2,
                   OP_OUT  = 4'h3,
                   OP_PULL = 4'h4,   // PULL ve PUSH, bit7 ile ayrilir
                   OP_SET  = 4'h7;

  // ---------------------------------------------------------------
  // Blok 1: Clock divider -> tick
  // Ortalama periyot = clkdiv_int + clkdiv_frac/256 clock
  // ---------------------------------------------------------------
  reg  [16:0] div_cnt;
  reg  [7:0]  frac_acc;
  reg         div_extra;

  wire [16:0] div_limit = {1'b0, clkdiv_int} + {16'd0, div_extra};
  wire        tick      = (div_cnt >= div_limit);
  wire [8:0]  frac_sum  = {1'b0, frac_acc} + {1'b0, clkdiv_frac};

  always @(posedge clk) begin
    if (!rst_n || !en) begin
      div_cnt   <= 17'd1;
      frac_acc  <= 8'd0;
      div_extra <= 1'b0;
    end else if (tick) begin
      div_cnt   <= 17'd1;
      frac_acc  <= frac_sum[7:0];
      div_extra <= frac_sum[8];      // kesir tasti: siradaki periyot 1 clock uzun
    end else begin
      div_cnt   <= div_cnt + 17'd1;
    end
  end

  // ---------------------------------------------------------------
  // Blok 2: Decode (instruction alanlari)
  // instr_q = imem[pc]: imem'den bir clock ONCE (imem_addr ile) okunmus hali.
  // ---------------------------------------------------------------
  reg  [15:0] instr_q;

  wire [3:0] opcode   = instr_q[15:12];
  wire [2:0] dest     = instr_q[7:5];   // SET/OUT hedefi, IN kaynagi
  wire [4:0] imm5     = instr_q[4:0];   // SET: sabit, OUT/IN: bit sayisi
  wire [1:0] jmp_cond = instr_q[7:6];
  wire [5:0] jmp_addr = instr_q[5:0];
  wire       pp_push  = instr_q[7];     // PUSH/PULL secimi
  wire       pp_blk   = instr_q[6];
  wire       wait_pol = instr_q[7];
  wire [1:0] wait_src = instr_q[6:5];
  wire [3:0] wait_idx = instr_q[3:0];

  // Side-set alani: [11:8]'in ustunden side_bits = side_npin + side_o bit alinir.
  // Hepsi flop'lardan (instr_q, EXECCTRL): erken hazir, fetch yoluna girmez.
  wire       side_on   = (side_count == 2'd1) || (side_count == 2'd2);  // 0, 3: yok
  wire [1:0] side_npin = side_on ? side_count : 2'd0;                   // side pin sayisi
  wire       side_o    = side_on && side_opt;                            // enable biti var mi
  wire [2:0] side_bits = {1'b0, side_npin} + {2'b00, side_o};            // 0..3
  wire [3:0] delay     = instr_q[11:8] & (4'hF >> side_bits);            // kalan alt bitler

  // Deger bitleri: enable biti varsa [10:9]'dan, yoksa [11:10]'dan (ustteki s1 ya da s0)
  wire [1:0] side_top2 = side_o ? instr_q[10:9] : instr_q[11:10];
  wire [1:0] side_data = (side_npin == 2'd2) ? side_top2                 // s1, s0
                                             : {1'b0, side_top2[1]};     // s0
  wire       side_req  = side_on && (!side_opt || instr_q[11]);         // pinlere dokunsun mu

  // ---------------------------------------------------------------
  // Register'lar
  // ---------------------------------------------------------------
  reg [5:0]  pc;
  reg [31:0] x;
  reg [31:0] osr;
  reg [5:0]  osr_cnt;      // OSR'de kalan bit (ileride kullanilacak)
  reg [31:0] isr;          // input shift register
  reg [3:0]  delay_cnt;
  reg [15:0] pins;
  reg [15:0] pindirs;      // 1: sur, 0: birak (reset'te hepsi birakilir)

  // ---------------------------------------------------------------
  // WAIT kosulu
  // ---------------------------------------------------------------
  wire [3:0] wait_rel = in_base + wait_idx;             // 4 bit: 16'da sarar
  wire       wait_lvl = wait_src[0] ? pins_in[wait_rel] : pins_in[wait_idx];
  wire       wait_ok  = wait_src[1] | (wait_lvl == wait_pol);   // 1x: rezerve, beklemez

  // ---------------------------------------------------------------
  // Blok 4: Stall, issue ve execute kosulu
  //   issue: instruction'in ilk tick'i (delay bitti). Stall'a bakmaz -> side-set burada.
  //   exec : issue + stall yok -> instruction'in kendi isi burada.
  // ---------------------------------------------------------------
  wire is_pull = (opcode == OP_PULL) && !pp_push;
  wire is_push = (opcode == OP_PULL) &&  pp_push;
  wire is_wait = (opcode == OP_WAIT);

  wire stall = (is_pull && pp_blk && tx_empty)
            || (is_push && pp_blk && rx_full)
            || (is_wait && !wait_ok);
  wire issue = en && tick && (delay_cnt == 4'd0);
  wire exec  = issue && !stall;

  assign tx_pop  = exec && is_pull && !tx_empty;
  assign rx_push = exec && is_push;   // dolu + noblock: FIFO atar, overflow kalkar
  assign rx_data = isr;

  // ---------------------------------------------------------------
  // Pin grubu maskeleri
  // ---------------------------------------------------------------
  wire [15:0] out_ones = (out_count >= 5'd16) ? 16'hFFFF
                                              : ((16'd1 << out_count) - 16'd1);
  wire [15:0] out_mask = out_ones << out_base;
  wire [15:0] set_ones = (16'd1 << set_count) - 16'd1;
  wire [15:0] set_mask = set_ones << set_base;
  wire [15:0] side_ones = (side_npin == 2'd2) ? 16'h0003
                        : (side_npin == 2'd1) ? 16'h0001 : 16'h0000;
  wire [15:0] side_mask = side_ones << side_base;       // 15'in ustu duser (sarma yok)
  wire [15:0] side_val  = {14'd0, side_data} << side_base;

  // SET: 5-bit sabit, gruba hizalanmis
  wire [15:0] set_val = {11'd0, imm5} << set_base;

  // OUT ve IN: bit sayisi (1..32, 0 -> 32)
  wire [5:0]  n_bits     = (imm5 == 5'd0) ? 6'd32 : {1'b0, imm5};
  wire [31:0] low_mask   = (n_bits == 6'd32) ? 32'hFFFF_FFFF
                                             : ((32'd1 << n_bits) - 32'd1);

  // OUT: OSR'den n bit al
  wire [31:0] out_data    = out_shiftdir ? (osr >> (6'd32 - n_bits))   // ust n bit
                                         : (osr & low_mask);           // alt n bit
  wire [31:0] osr_shifted = out_shiftdir ? (osr << n_bits) : (osr >> n_bits);
  wire [15:0] out_val     = out_data[15:0] << out_base;

  // IN: kaynaktan n bit al, ISR'a kaydir
  reg  [31:0] in_src;
  always @(*) begin
    case (dest)
      3'b000:  in_src = {16'd0, pins_in >> in_base};   // in_base'ten itibaren pinler
      3'b001:  in_src = x;
      3'b010:  in_src = {8'd0, cycle_cnt};             // bu clock'taki sayac degeri
      default: in_src = 32'd0;                         // 011: sifirlar (diger: rezerve)
    endcase
  end
  wire [31:0] in_bits     = in_src & low_mask;
  wire [31:0] isr_shifted = in_shiftdir
                          ? ((isr << n_bits) | in_bits)                       // alttan girer
                          : ((isr >> n_bits) | (in_bits << (6'd32 - n_bits))); // ustten girer

  // ---------------------------------------------------------------
  // JMP kosulu
  // ---------------------------------------------------------------
  reg jmp_taken;
  always @(*) begin
    case (jmp_cond)
      2'b00:   jmp_taken = 1'b1;               // her zaman
      2'b01:   jmp_taken = (x != 32'd0);       // x--
      2'b10:   jmp_taken = (x == 32'd0);       // !x
      default: jmp_taken = pins_in[jmp_pin];   // pin
    endcase
  end

  // ---------------------------------------------------------------
  // Fetch: PC ve instr_q
  //   nxt: jump olmazsa gidilecek adres (pc+1 ya da wrap_bottom). Sadece
  //        flop'lardan (pc, EXECCTRL) hesaplanir; jump karari ile PARALEL hazirlanir.
  //   seq_pc: bu instruction execute olursa PC'nin alacagi deger. Gec gelen
  //        jump karari sadece bu son 2:1 mux'a girer (critical path uzamaz).
  //   imem_addr: SM kapaliyken start_addr, calisirken seq_pc.
  //   instr_q sadece PC degistiginde (execute) ya da SM kapaliyken yuklenir;
  //   stall/delay sirasinda PC ile birlikte sabit kalir. Boylece stall, imem
  //   adres yoluna degil sadece son 2:1 mux'a girer.
  //   instr_q reset'siz: SM kapaliyken her clock imem[start_addr] ile dolar.
  // ---------------------------------------------------------------
  wire       at_wrap = wrap_en && (pc == wrap_top);
  wire [5:0] nxt     = at_wrap ? wrap_bottom : pc + 6'd1;
  wire [5:0] seq_pc  = (opcode == OP_JMP && jmp_taken) ? jmp_addr : nxt;
  assign imem_addr   = en ? seq_pc : start_addr;

  always @(posedge clk) begin
    if (!en || exec)
      instr_q <= instr;
  end

  always @(posedge clk) begin
    if (!rst_n)
      pc <= 6'd0;
    else if (!en)
      pc <= start_addr;
    else if (exec)
      pc <= seq_pc;
  end

  // ---------------------------------------------------------------
  // Pin yazmalari: once instruction'in kendisi (exec), sonra side-set (issue).
  // Ikisi ayni pine yazarsa side-set kazanir (son atama).
  // en=0 iken exec ve issue 0: pins/pindirs degismez.
  // ---------------------------------------------------------------
  reg [15:0] pins_nx, pindirs_nx;
  always @(*) begin
    pins_nx    = pins;
    pindirs_nx = pindirs;

    if (exec) begin
      case (opcode)
        OP_SET: begin
          if (dest == 3'b000) pins_nx    = (pins    & ~set_mask) | (set_val & set_mask);
          if (dest == 3'b100) pindirs_nx = (pindirs & ~set_mask) | (set_val & set_mask);
        end
        OP_OUT: begin
          if (dest == 3'b000) pins_nx    = (pins    & ~out_mask) | (out_val & out_mask);
          if (dest == 3'b100) pindirs_nx = (pindirs & ~out_mask) | (out_val & out_mask);
        end
        default: ;
      endcase
    end

    if (issue && side_req) begin
      if (side_pindir) pindirs_nx = (pindirs_nx & ~side_mask) | (side_val & side_mask);
      else             pins_nx    = (pins_nx    & ~side_mask) | (side_val & side_mask);
    end
  end

  always @(posedge clk) begin
    if (!rst_n) begin
      pins    <= 16'd0;
      pindirs <= 16'd0;
    end else begin
      pins    <= pins_nx;
      pindirs <= pindirs_nx;
    end
  end

  // ---------------------------------------------------------------
  // Blok 3 + 5: Delay sayaci ve execute (pinler haric: yukarida)
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (!rst_n) begin
      x         <= 32'd0;
      osr       <= 32'd0;
      osr_cnt   <= 6'd0;
      isr       <= 32'd0;
      delay_cnt <= 4'd0;
    end else if (!en) begin
      delay_cnt <= 4'd0;
    end else if (tick) begin
      if (delay_cnt != 4'd0) begin
        delay_cnt <= delay_cnt - 4'd1;       // bekleme devam ediyor
      end else if (!stall) begin
        delay_cnt <= delay;                  // bu instruction'in delay'i (side bitleri haric)
                                             // (PC: yukaridaki fetch blogu)

        case (opcode)
          OP_SET: begin
            if (dest == 3'b001) x <= {27'd0, imm5};
          end

          OP_OUT: begin
            osr     <= osr_shifted;
            osr_cnt <= (osr_cnt > n_bits) ? (osr_cnt - n_bits) : 6'd0;
            if (dest == 3'b001) x <= out_data;
          end

          OP_IN: begin
            isr <= isr_shifted;
          end

          OP_PULL: begin
            if (is_pull) begin
              osr     <= tx_empty ? x : tx_data;
              osr_cnt <= 6'd32;
            end else begin
              isr     <= 32'd0;              // PUSH: ISR FIFO'ya gitti, temizle
            end
          end

          OP_JMP: begin
            if (jmp_cond == 2'b01) x <= x - 32'd1;   // hedef: fetch blogu (seq_pc)
          end

          default: ;                         // WAIT (stall ile cozuldu) ve rezerve: NOP
        endcase
      end
      // stall: hicbir sey degismez, bir sonraki tick'te tekrar denenir
    end
  end

  assign pc_o      = pc;
  assign pins_out  = pins;
  assign pins_mask = out_mask | set_mask | side_mask;
  assign pins_oe   = (release_on_disable && !en) ? 16'd0 : (pindirs & pins_mask);

endmodule
