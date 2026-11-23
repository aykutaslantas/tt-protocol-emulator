/*
 * sm.v - Protocol emulator state machine (ISA v0)
 * Instruction'lar: JMP, OUT, PULL, SET. Diger opcode'lar NOP.
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module sm (
    input  wire        clk,
    input  wire        rst_n,
    input  wire        en,

    // Config (ileride SPI'dan yazilan register'lara baglanacak)
    input  wire [15:0] clkdiv_int,    // tick periyodunun tam kismi
    input  wire [7:0]  clkdiv_frac,   // kesirli kisim (/256)
    input  wire [3:0]  out_base,      // OUT grubunun ilk pini
    input  wire [4:0]  out_count,     // OUT grubunda kac pin (0..16)
    input  wire [3:0]  set_base,      // SET grubunun ilk pini
    input  wire [2:0]  set_count,     // SET grubunda kac pin (0..5)
    input  wire        out_shiftdir,  // 0: saga (LSB once), 1: sola (MSB once)
    input  wire [5:0]  start_addr,    // en=0 iken PC'nin bekledigi adres

    // Instruction memory
    output wire [5:0]  pc_o,
    input  wire [15:0] instr,

    // TX FIFO
    input  wire [31:0] tx_data,
    input  wire        tx_empty,
    output wire        tx_pop,

    // Pinler
    output wire [15:0] pins_out,
    output wire [15:0] pins_mask
);

  localparam [3:0] OP_JMP  = 4'h0,
                   OP_OUT  = 4'h3,
                   OP_PULL = 4'h4,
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
  wire [2:0] dest     = instr[7:5];   // SET/OUT hedefi
  wire [4:0] imm5     = instr[4:0];   // SET: sabit, OUT: bit sayisi
  wire [1:0] jmp_cond = instr[7:6];
  wire [5:0] jmp_addr = instr[5:0];
  wire       pull_blk = instr[6];

  // ---------------------------------------------------------------
  // Register'lar
  // ---------------------------------------------------------------
  reg [5:0]  pc;
  reg [31:0] x;
  reg [31:0] osr;
  reg [5:0]  osr_cnt;      // OSR'de kalan bit (ileride kullanilacak)
  reg [3:0]  delay_cnt;
  reg [15:0] pins;

  // ---------------------------------------------------------------
  // Blok 4: Stall ve execute kosulu
  // ---------------------------------------------------------------
  wire is_pull = (opcode == OP_PULL) && !instr[7];
  wire stall   = is_pull && pull_blk && tx_empty;
  wire exec    = en && tick && (delay_cnt == 4'd0) && !stall;

  assign tx_pop = exec && is_pull && !tx_empty;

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

  // OUT: OSR'den n bit al (n = 1..32, 0 -> 32)
  wire [5:0]  out_n      = (imm5 == 5'd0) ? 6'd32 : {1'b0, imm5};
  wire [31:0] low_mask   = (out_n == 6'd32) ? 32'hFFFF_FFFF
                                            : ((32'd1 << out_n) - 32'd1);
  wire [31:0] out_data   = out_shiftdir ? (osr >> (6'd32 - out_n))   // ust n bit
                                        : (osr & low_mask);          // alt n bit
  wire [31:0] osr_shifted = out_shiftdir ? (osr << out_n) : (osr >> out_n);
  wire [15:0] out_val    = out_data[15:0] << out_base;

  // ---------------------------------------------------------------
  // JMP kosulu
  // ---------------------------------------------------------------
  reg jmp_taken;
  always @(*) begin
    case (jmp_cond)
      2'b00:   jmp_taken = 1'b1;             // her zaman
      2'b01:   jmp_taken = (x != 32'd0);     // x--
      2'b10:   jmp_taken = (x == 32'd0);     // !x
      default: jmp_taken = 1'b0;             // rezerve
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
      delay_cnt <= 4'd0;
      pins      <= 16'd0;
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
              3'b000:  pins <= (pins & ~set_mask) | (set_val & set_mask);
              3'b001:  x    <= {27'd0, imm5};
              default: ;
            endcase
          end

          OP_OUT: begin
            osr     <= osr_shifted;
            osr_cnt <= (osr_cnt > out_n) ? (osr_cnt - out_n) : 6'd0;
            case (dest)
              3'b000:  pins <= (pins & ~out_mask) | (out_val & out_mask);
              3'b001:  x    <= out_data;
              default: ;
            endcase
          end

          OP_PULL: begin
            if (is_pull) begin               // bit7=1 (PUSH) henuz yok -> NOP
              osr     <= tx_empty ? x : tx_data;
              osr_cnt <= 6'd32;
            end
          end

          OP_JMP: begin
            if (jmp_cond == 2'b01) x <= x - 32'd1;
            if (jmp_taken)         pc <= jmp_addr;
          end

          default: ;                         // rezerve opcode'lar: NOP
        endcase
      end
      // stall: hicbir sey degismez, bir sonraki tick'te tekrar denenir
    end
  end

  assign pc_o     = pc;
  assign pins_out = pins;
  assign pins_mask = out_mask | set_mask;

endmodule
