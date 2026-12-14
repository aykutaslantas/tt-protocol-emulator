// spi_host_props.sv - spi_slave + host_ctrl: tamamlanan her TX_BYTES / TX_WORDS verisi
// FIFO'ya push edilir, frame'in son byte'i dahil (CS-hold). SymbiYosys.
// Pad'ler, host kurallari (isa.md 3.7) ve synchronizer modeli spi_slave_props.sv ile ayni.
// Host her turlu frame'i gonderebilir (MOSI serbest); core tarafi girisleri serbest.
// Model frame'in ilk byte'ini komut olarak cozer:
//   0x1n (n<4) TX_BYTES: sonraki her byte SM n'e bir push (hizalama PINCTRL[16]'ya gore)
//   0x2n (n<4) TX_WORDS: her 4 byte (MSB once) SM n'e bir push
// Reset sadece ilk clock'ta. src/ degismez.
`default_nettype none

module spi_host_props (
    input wire         clk,
    // pad'ler (host)
    input wire         sck_p,
    input wire         cs_n_p,
    input wire         mosi_p,
    // synchronizer'in gordugu
    input wire         sck_d,
    input wire         cs_n_d,
    input wire         mosi_d,
    // core -> host_ctrl (serbest)
    input wire [3:0]   tx_full,
    input wire [3:0]   tx_empty,
    input wire [3:0]   tx_overflow,
    input wire [127:0] rx_rdata,
    input wire [3:0]   rx_empty,
    input wire [3:0]   rx_full,
    input wire [3:0]   rx_overflow
);

  // ---------------- reset: sadece ilk clock ----------------
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;
  wire rst_n = f_past_valid;

  // ---------------- tasarim: spi_slave -> host_ctrl ----------------
  wire        miso, frame_start, frame_active, rx_valid;
  wire [7:0]  rx_byte, tx_byte;

  spi_slave u_spi (
      .clk(clk), .rst_n(rst_n),
      .sck_i(sck_d), .cs_n_i(cs_n_d), .mosi_i(mosi_d), .miso_o(miso),
      .frame_start(frame_start), .frame_active(frame_active),
      .rx_byte(rx_byte), .rx_valid(rx_valid), .tx_byte(tx_byte)
  );

  wire         imem_we;
  wire [5:0]   imem_waddr;
  wire [15:0]  imem_wdata;
  wire [3:0]   tx_push, tx_clear_ovf, rx_pop, rx_clear_ovf, sm_en;
  wire [31:0]  tx_push_data;
  wire [127:0] cfg_clkdiv, cfg_pinctrl, cfg_execctrl;

  host_ctrl #(.NSM(4)) u_host (
      .clk(clk), .rst_n(rst_n),
      .frame_active(frame_active), .rx_byte(rx_byte), .rx_valid(rx_valid), .tx_byte(tx_byte),
      .imem_we(imem_we), .imem_waddr(imem_waddr), .imem_wdata(imem_wdata),
      .tx_push(tx_push), .tx_push_data(tx_push_data), .tx_clear_ovf(tx_clear_ovf),
      .tx_full(tx_full), .tx_empty(tx_empty), .tx_overflow(tx_overflow),
      .rx_pop(rx_pop), .rx_clear_ovf(rx_clear_ovf), .rx_rdata(rx_rdata),
      .rx_empty(rx_empty), .rx_full(rx_full), .rx_overflow(rx_overflow),
      .sm_en(sm_en), .cfg_clkdiv(cfg_clkdiv), .cfg_pinctrl(cfg_pinctrl),
      .cfg_execctrl(cfg_execctrl)
  );

  // ---------------- pad gecmisi (spi_slave_props.sv ile ayni) ----------------
  reg       sck_q   = 1'b0;
  reg       cs_q    = 1'b1;
  reg       mosi_q  = 1'b0;
  reg [1:0] sck_run = 2'd0;
  reg [1:0] cs_lo   = 2'd0;
  reg [1:0] cs_hi   = 2'd0;

  always @(posedge clk) begin
    sck_q   <= sck_p;
    cs_q    <= cs_n_p;
    mosi_q  <= mosi_p;
    sck_run <= (sck_p != sck_q) ? 2'd1 : ((sck_run == 2'd2) ? 2'd2 : sck_run + 2'd1);
    cs_lo   <= cs_n_p  ? 2'd0 : ((cs_lo == 2'd2) ? 2'd2 : cs_lo + 2'd1);
    cs_hi   <= !cs_n_p ? 2'd0 : ((cs_hi == 2'd2) ? 2'd2 : cs_hi + 2'd1);
  end

  wire sck_rise_p = sck_p && !sck_q;

  // ---------------- host kurallari (isa.md 3.7) ----------------
  always @(*) begin
    if (sck_p != sck_q)   assume (sck_run == 2'd2);   // SCK high ve low >= 2 clock
    if (cs_n_p)           assume (!sck_p);            // CS_n high iken SCK low
    if (sck_rise_p)       assume (cs_lo == 2'd2);     // CS_n dususunden ilk SCK'ya >= 2 clock
    if (!cs_n_p && cs_q)  assume (cs_hi == 2'd2);     // frame'ler arasi CS_n high >= 2 clock
    if (mosi_p != mosi_q) assume (!sck_p);            // MOSI sadece SCK low iken degisir
    // Son SCK'dan CS_n yukselisine: kural YOK
  end

  // ---------------- synchronizer: zamaninda ya da bir clock gec ----------------
  always @(*) begin
    assume (sck_d  == sck_p  || sck_d  == sck_q);
    assume (cs_n_d == cs_n_p || cs_n_d == cs_q);
    assume (mosi_d == mosi_p || mosi_d == mosi_q);
  end

  // ---------------- referans model: byte'lar ----------------
  reg [2:0] m_cnt   = 3'd0;
  reg [6:0] m_shift = 7'd0;
  wire [7:0] m_b    = {m_shift, mosi_p};                     // tamamlanan byte (m_done'da)
  wire       m_done = !cs_n_p && sck_rise_p && (m_cnt == 3'd7);

  // ---------------- referans model: frame ve komut ----------------
  reg        f_first = 1'b1;     // siradaki byte komut
  reg        f_txb   = 1'b0;     // bu frame TX_BYTES
  reg        f_txw   = 1'b0;     // bu frame TX_WORDS
  reg [1:0]  f_sm    = 2'd0;     // hedef SM
  reg [1:0]  f_wcnt  = 2'd0;     // TX_WORDS: word icinde kacinci byte
  reg [23:0] f_acc   = 24'd0;    // TX_WORDS: word'un ilk 3 byte'i

  // ---------------- referans model: beklenen push ----------------
  reg        pend      = 1'b0;   // bir push bekleniyor
  reg        pend_isb  = 1'b0;   // 1: TX_BYTES (tek byte), 0: TX_WORDS (tam word)
  reg [31:0] pend_word = 32'd0;  // TX_WORDS: word; TX_BYTES: alt 8 bit byte
  reg [1:0]  pend_sm   = 2'd0;
  reg [2:0]  age       = 3'd0;

  wire is_txb_cmd = (m_b[7:4] == 4'h1) && (m_b[3:2] == 2'b00);
  wire is_txw_cmd = (m_b[7:4] == 4'h2) && (m_b[3:2] == 2'b00);
  wire push_b     = m_done && !f_first && f_txb;
  wire push_w     = m_done && !f_first && f_txw && (f_wcnt == 2'd3);

  always @(posedge clk) begin
    if (cs_n_p)
      m_cnt <= 3'd0;
    else if (sck_rise_p) begin
      m_cnt   <= m_cnt + 3'd1;
      m_shift <= {m_shift[5:0], mosi_p};
    end

    if (cs_n_p)
      f_first <= 1'b1;                                     // frame bitti: siradaki byte komut
    else if (m_done) begin
      if (f_first) begin
        f_first <= 1'b0;
        f_txb   <= is_txb_cmd;
        f_txw   <= is_txw_cmd;
        f_sm    <= m_b[1:0];
        f_wcnt  <= 2'd0;
      end else if (f_txw) begin
        f_wcnt  <= f_wcnt + 2'd1;
        f_acc   <= {f_acc[15:0], m_b};
      end
    end

    if (push_b || push_w) begin
      pend      <= 1'b1;
      pend_isb  <= push_b;
      pend_word <= push_b ? {24'd0, m_b} : {f_acc, m_b};
      pend_sm   <= f_sm;
      age       <= 3'd0;
    end else if (tx_push != 4'd0)
      pend <= 1'b0;
    else if (pend && age != 3'd7)
      age <= age + 3'd1;
  end

  // TX_BYTES hizalamasi: hedef SM'in PINCTRL[16] (shiftdir) biti
  wire        exp_dir  = cfg_pinctrl[pend_sm * 32 + 16];
  wire [31:0] exp_data = !pend_isb ? pend_word
                       : (exp_dir  ? {pend_word[7:0], 24'd0} : {24'd0, pend_word[7:0]});

  // ---------------- property'ler ----------------
  always @(*) begin
    if (f_past_valid) begin
      if (tx_push != 4'd0) begin
        assert (pend);                                     // beklenmeyen push yok
        assert (tx_push == (4'd1 << pend_sm));             // dogru SM, tek push
        assert (tx_push_data == exp_data);                 // dogru veri ve hizalama
      end
      assert (!(pend && age > 3'd4));                      // push kaybolmaz, gecikmez
    end
  end

  // ---------------- cover ----------------
  always @(*) begin
    if (f_past_valid) begin
      cover (tx_push != 4'd0 && pend_isb);                 // TX_BYTES ile bir push
      cover (rx_valid && !frame_active && pend && pend_isb);  // CS-hold: son data byte'i,
                                                              // CS kalkmis gorunurken geliyor
    end
  end

endmodule
