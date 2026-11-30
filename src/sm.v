/*
 * sm.v - Protocol emulator state machine (ISA v1 + v2 registered input path)
 * SPDX-License-Identifier: Apache-2.0
 *
 * Instruction (16 bit): [15:12] opcode, [11:8] delay, [7:0] operand
 *   0x0 JMP   [7:6] kosul: 00 her zaman, 01 x!=0 (x--), 10 x==0, 11 pins_abs[jmp_pin]
 *             [5:0] adres
 *   0x1 WAIT  [7] beklenen seviye, [6:5] kaynak: 00 mutlak pin, 01 in_base'e gore
 *             [3:0] pin no. Kosul saglanana kadar stall.
 *   0x2 IN    [7:5] kaynak: 000 pinler (in_base'ten, 16'da sarar), 001 x, 011 sifirlar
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
 * Girisler: pins_in (project.v'de 2-FF senkron) SM icinde bir flop daha gecer
 * (pins_rel / pins_abs). Bir pin degisikligini IN/WAIT/JMP PIN 3 clock sonra gorur.
 */

`default_nettype none

module sm (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        en,

    // Config (PINCTRL / CLKDIV register'larindan)
    input  wire [15:0] clkdiv_int,    // tick periyodunun tam kismi
    input  wire [7:0]  clkdiv_frac,   // kesirli kisim (/256)
    input  wire [3:0]  out_base,      // OUT grubunun ilk pini
    input  wire [4:0]  out_count,     // OUT grubunda kac pin (0..16)
    input  wire [3:0]  set_base,      // SET grubunun ilk pini
    input  wire [2:0]  set_count,     // SET grubunda kac pin (0..5)
    input  wire        out_shiftdir,  // 0: saga (LSB once), 1: sola (MSB once)
    input  wire [5:0]  start_addr,    // en=0 iken PC'nin bekledigi adres
    input  wire [3:0]  in_base,       // IN ve WAIT(goreli) icin "pin 0"
    input  wire        in_shiftdir,   // 0: saga (yeni bitler ustten), 1: sola (alttan)
    input  wire [3:0]  jmp_pin,       // JMP PIN'in baktigi pin (mutlak)

    // Instruction memory
    output wire [5:0]  pc_o,
    input  wire [15:0] instr,

    // TX FIFO (host -> SM)
    input  wire [31:0] tx_data,
    input  wire        tx_empty,
    output wire        tx_pop,

    // RX FIFO (SM -> host)
    output wire [31:0] rx_data,
    input  wire        rx_full,
    output wire        rx_push,

    // Pinler
    input  wire [15:0] pins_in,       // senkronize edilmis girisler (2-FF, project.v)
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
  // ---------------------------------------------------------------
  wire [3:0] opcode   = instr[15:12];
  wire [3:0] delay    = instr[11:8];
  wire [2:0] dest     = instr[7:5];   // SET/OUT hedefi, IN kaynagi
  wire [4:0] imm5     = instr[4:0];   // SET: sabit, OUT/IN: bit sayisi
  wire [1:0] jmp_cond = instr[7:6];
  wire [5:0] jmp_addr = instr[5:0];
  wire       pp_push  = instr[7];     // PUSH/PULL secimi
  wire       pp_blk   = instr[6];
  wire       wait_pol = instr[7];
  wire [1:0] wait_src = instr[6:5];
  wire [3:0] wait_idx = instr[3:0];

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
  // Registered input path (ISA v2)
  //   pins_rel: in_base'e gore dondurulmus pinler -> IN pins, WAIT (goreli)
  //   pins_abs: ayni gecikmeyle mutlak pinler     -> WAIT (mutlak), JMP PIN
  // in_base kaydirmasi burada, flop'tan ONCE yapilir: IN yolundaki iki
  // shifter'dan biri kritik yoldan cikar. Bedeli: +1 clock giris gecikmesi.
  // Rotate: in_base + n > 16 ise 15'ten 0'a sarar (WAIT ile tutarli).
  // in_base = 0 iken sol shift 16 olur ve 16 bitte 0 verir: rotate yine dogru.
  // Reset'siz: project.v'deki senkronizer gibi 1 cycle'da oturur.
  // ---------------------------------------------------------------
  reg  [15:0] pins_rel;
  reg  [15:0] pins_abs;
  wire [15:0] pins_rot = (pins_in >> in_base) | (pins_in << (5'd16 - {1'b0, in_base}));

  always @(posedge clk) begin
    pins_rel <= pins_rot;
    pins_abs <= pins_in;
  end

  // ---------------------------------------------------------------
  // WAIT kosulu
  // ---------------------------------------------------------------
  wire       wait_lvl = wait_src[0] ? pins_rel[wait_idx] : pins_abs[wait_idx];
  wire       wait_ok  = wait_src[1] | (wait_lvl == wait_pol);   // 1x: rezerve, beklemez

  // ---------------------------------------------------------------
  // Blok 4: Stall ve execute kosulu
  // ---------------------------------------------------------------
  wire is_pull = (opcode == OP_PULL) && !pp_push;
  wire is_push = (opcode == OP_PULL) &&  pp_push;
  wire is_wait = (opcode == OP_WAIT);

  wire stall = (is_pull && pp_blk && tx_empty)
            || (is_push && pp_blk && rx_full)
            || (is_wait && !wait_ok);
  wire exec  = en && tick && (delay_cnt == 4'd0) && !stall;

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
      3'b000:  in_src = {16'd0, pins_rel};              // in_base'ten itibaren, 16'da sarar
      3'b001:  in_src = x;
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
      default: jmp_taken = pins_abs[jmp_pin];  // pin
    endcase
  end

  // ---------------------------------------------------------------
  // Blok 3 + 5: Delay sayaci ve execute
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (!rst_n) begin
      pc        <= 6'd0;
      x         <= 32'd0;
      osr       <= 32'd0;
      osr_cnt   <= 6'd0;
      isr       <= 32'd0;
      delay_cnt <= 4'd0;
      pins      <= 16'd0;
      pindirs   <= 16'd0;
    end else if (!en) begin
      pc        <= start_addr;
      delay_cnt <= 4'd0;
    end else if (tick) begin
      if (delay_cnt != 4'd0) begin
        delay_cnt <= delay_cnt - 4'd1;       // bekleme devam ediyor
      end else if (!stall) begin
        delay_cnt <= delay;                  // bu instruction'in delay'i
        pc        <= pc + 6'd1;              // varsayilan; JMP ezebilir

        case (opcode)
          OP_SET: begin
            case (dest)
              3'b000:  pins    <= (pins    & ~set_mask) | (set_val & set_mask);
              3'b001:  x       <= {27'd0, imm5};
              3'b100:  pindirs <= (pindirs & ~set_mask) | (set_val & set_mask);
              default: ;
            endcase
          end

          OP_OUT: begin
            osr     <= osr_shifted;
            osr_cnt <= (osr_cnt > n_bits) ? (osr_cnt - n_bits) : 6'd0;
            case (dest)
              3'b000:  pins    <= (pins    & ~out_mask) | (out_val & out_mask);
              3'b001:  x       <= out_data;
              3'b100:  pindirs <= (pindirs & ~out_mask) | (out_val & out_mask);
              default: ;
            endcase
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
            if (jmp_cond == 2'b01) x <= x - 32'd1;
            if (jmp_taken)         pc <= jmp_addr;
          end

          default: ;                         // WAIT (stall ile cozuldu) ve rezerve: NOP
        endcase
      end
      // stall: hicbir sey degismez, bir sonraki tick'te tekrar denenir
    end
  end

  assign pc_o      = pc;
  assign pins_out  = pins;
  assign pins_mask = out_mask | set_mask;
  assign pins_oe   = pindirs & (out_mask | set_mask);

endmodule
