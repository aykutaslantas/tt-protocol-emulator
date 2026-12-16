// sm_props.sv - sm.v side-set ve pin yazma kurallari icin formal property'ler (SymbiYosys)
// Program, config ve en serbest: solver her clock'ta istedigi instruction'i (imem cikisi)
// ve config'i verebilir. issue, exec, instr_q, pindirs ic sinyallerdir: sm.sby'deki
// "expose" komutu formal kopyada onlari port yapar (src/sm.v degismez).
// Kurallar (isa.md side-set tablosu, sm.v baslik yorumu):
//   1. issue + side-set: bir sonraki clock'ta side pinleri (ya da pindirs) beklenen
//      degerde; stall olsa da, ayni instruction SET/OUT ile ayni pine yazsa da
//   2. issue yoksa pins ve pindirs degismez
//   3. stall'da (issue, exec yok) side pinleri disinda hicbir sey degismez
//   4. release_on_disable && !en: hicbir pin surulmez
// Beklenen side-set degeri sm.v'den bagimsiz cozulur. Reset sadece ilk clock'ta.
`default_nettype none

module sm_props (
    input wire        clk,
    input wire        en,
    // config (serbest)
    input wire [15:0] clkdiv_int,
    input wire [7:0]  clkdiv_frac,
    input wire [3:0]  out_base,
    input wire [4:0]  out_count,
    input wire [3:0]  set_base,
    input wire [2:0]  set_count,
    input wire        out_shiftdir,
    input wire [5:0]  start_addr,
    input wire [3:0]  in_base,
    input wire        in_shiftdir,
    input wire [3:0]  jmp_pin,
    input wire        wrap_en,
    input wire [5:0]  wrap_top,
    input wire [5:0]  wrap_bottom,
    input wire [3:0]  side_base,
    input wire [1:0]  side_count,
    input wire        side_pindir,
    input wire        side_opt,
    input wire        release_on_disable,
    input wire [23:0] cycle_cnt,
    // program ve cevre (serbest)
    input wire [15:0] instr,
    input wire [31:0] tx_data,
    input wire        tx_empty,
    input wire        rx_full,
    input wire [15:0] pins_in
);

  // ---------------- reset: sadece ilk clock ----------------
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;
  wire rst_n = f_past_valid;

  // ---------------- tasarim ----------------
  wire [5:0]  pc_o, imem_addr;
  wire        tx_pop, rx_push;
  wire [31:0] rx_data;
  wire [15:0] pins_out, pins_mask, pins_oe;
  wire        issue, exec;            // expose ile acilan ic sinyaller
  wire [15:0] instr_q, pindirs;

  sm dut (
      .clk(clk), .rst_n(rst_n), .en(en),
      .clkdiv_int(clkdiv_int), .clkdiv_frac(clkdiv_frac),
      .out_base(out_base), .out_count(out_count),
      .set_base(set_base), .set_count(set_count),
      .out_shiftdir(out_shiftdir), .start_addr(start_addr),
      .in_base(in_base), .in_shiftdir(in_shiftdir), .jmp_pin(jmp_pin),
      .wrap_en(wrap_en), .wrap_top(wrap_top), .wrap_bottom(wrap_bottom),
      .side_base(side_base), .side_count(side_count),
      .side_pindir(side_pindir), .side_opt(side_opt),
      .release_on_disable(release_on_disable), .cycle_cnt(cycle_cnt),
      .pc_o(pc_o), .imem_addr(imem_addr), .instr(instr),
      .tx_data(tx_data), .tx_empty(tx_empty), .tx_pop(tx_pop),
      .rx_data(rx_data), .rx_full(rx_full), .rx_push(rx_push),
      .pins_in(pins_in), .pins_out(pins_out), .pins_mask(pins_mask), .pins_oe(pins_oe),
      .issue(issue), .exec(exec), .instr_q(instr_q), .pindirs(pindirs)
  );

  // ---------------- beklenen side-set: isa.md tablosundan, sm.v'den bagimsiz ----------------
  //   side_count side_opt | [11] [10] [9]
  //       1        0      |  s0
  //       2        0      |  s1   s0
  //       1        1      |  en   s0
  //       2        1      |  en   s1   s0
  //   side_count 0 ve 3: side-set yok
  wire [1:0] n_side = (side_count == 2'd1 || side_count == 2'd2) ? side_count : 2'd0;
  wire [3:0] fld    = instr_q[11:8];
  wire       e_req  = (n_side != 2'd0) && (!side_opt || fld[3]);

  reg e_s0, e_s1;
  always @(*) begin
    e_s0 = 1'b0;
    e_s1 = 1'b0;
    case ({side_opt, n_side})
      3'b0_01: e_s0 = fld[3];
      3'b0_10: begin e_s1 = fld[3]; e_s0 = fld[2]; end
      3'b1_01: e_s0 = fld[2];
      3'b1_10: begin e_s1 = fld[2]; e_s0 = fld[1]; end
      default: ;
    endcase
  end

  // s0 -> side_base, s1 -> side_base+1; 15'in ustu gruba girmez (sarma yok)
  wire [15:0] e_m0   = 16'd1 << side_base;
  wire [15:0] e_m1   = (n_side == 2'd2 && side_base != 4'd15) ? (16'd1 << (side_base + 4'd1))
                                                              : 16'd0;
  wire [15:0] e_mask = e_m0 | e_m1;
  wire [15:0] e_val  = (e_s0 ? e_m0 : 16'd0) | (e_s1 ? e_m1 : 16'd0);

  // ---------------- bu clock'ta olani kaydet, sonrakinde kontrol et ----------------
  reg        p_side   = 1'b0;     // issue + side-set oldu
  reg        p_pindir = 1'b0;
  reg [15:0] p_mask   = 16'd0;
  reg [15:0] p_val    = 16'd0;
  reg        p_quiet  = 1'b0;     // issue yok
  reg        p_stall  = 1'b0;     // issue var, exec yok
  reg [15:0] p_pins   = 16'd0;
  reg [15:0] p_dirs   = 16'd0;
  reg [15:0] p_pmask  = 16'd0;    // stall'da pins'te degisebilecek bitler
  reg [15:0] p_dmask  = 16'd0;    // stall'da pindirs'te degisebilecek bitler

  always @(posedge clk) begin
    p_side   <= rst_n && issue && e_req;
    p_pindir <= side_pindir;
    p_mask   <= e_mask;
    p_val    <= e_val;
    p_quiet  <= rst_n && !issue;
    p_stall  <= rst_n && issue && !exec;
    p_pins   <= pins_out;
    p_dirs   <= pindirs;
    p_pmask  <= (e_req && !side_pindir) ? e_mask : 16'd0;
    p_dmask  <= (e_req &&  side_pindir) ? e_mask : 16'd0;
  end

  // ---------------- property'ler ----------------
  always @(*) begin
    if (f_past_valid) begin
      // 1. side-set issue'da uygulanir, stall'dan bagimsiz, SET/OUT'a karsi kazanir
      if (p_side)
        assert (((p_pindir ? pindirs : pins_out) & p_mask) == (p_val & p_mask));
      // 2. issue yoksa hicbir pin degismez
      if (p_quiet)
        assert (pins_out == p_pins && pindirs == p_dirs);
      // 3. stall: sadece side-set pinleri degisebilir
      if (p_stall)
        assert (((pins_out ^ p_pins) & ~p_pmask) == 16'd0 &&
                ((pindirs  ^ p_dirs) & ~p_dmask) == 16'd0);
    end
    // 4. release_on_disable: kapali SM hicbir pini surmez
    if (release_on_disable && !en)
      assert (pins_oe == 16'd0);
  end

  // ---------------- cover ----------------
  always @(*) begin
    if (f_past_valid) begin
      cover (issue && e_req && !exec);                                  // side-set stall'da
      cover (issue && e_req && !exec && side_pindir &&
             instr_q[15:12] == 4'h1);                                   // open drain: wait ... side
      cover (issue && exec && e_req && !side_pindir &&
             instr_q[15:12] == 4'h7 && instr_q[7:5] == 3'b000 &&
             set_count != 3'd0 && set_base == side_base);               // SET ile ayni pin
    end
  end

endmodule
