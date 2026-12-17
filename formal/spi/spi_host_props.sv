// spi_host_props.sv - spi_slave + host_ctrl: all completed TX_BYTES / TX_WORDS data
// is pushed to the FIFO, including the last byte of the frame (CS-hold). SymbiYosys.
// Pads, host rules (isa.md 3.7) and the synchronizer model are the same as in spi_slave_props.sv.
// The host can send any kind of frame (MOSI is free); the core-side inputs are free.
// The model decodes the first byte of a frame as a command:
//   0x1n (n<4) TX_BYTES: each following byte is one push to SM n (alignment by PINCTRL[16])
//   0x2n (n<4) TX_WORDS: every 4 bytes (MSB first) are one push to SM n
// Reset only on the first clock. src/ is not changed.
`default_nettype none

module spi_host_props (
    input wire         clk,
    // pads (host)
    input wire         sck_p,
    input wire         cs_n_p,
    input wire         mosi_p,
    // seen by the synchronizer
    input wire         sck_d,
    input wire         cs_n_d,
    input wire         mosi_d,
    // core -> host_ctrl (free)
    input wire [3:0]   tx_full,
    input wire [3:0]   tx_empty,
    input wire [3:0]   tx_overflow,
    input wire [127:0] rx_rdata,
    input wire [3:0]   rx_empty,
    input wire [3:0]   rx_full,
    input wire [3:0]   rx_overflow
);

  // ---------------- reset: first clock only ----------------
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;
  wire rst_n = f_past_valid;

  // ---------------- design: spi_slave -> host_ctrl ----------------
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

  // ---------------- pad history (same as spi_slave_props.sv) ----------------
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

  // ---------------- host rules (isa.md 3.7) ----------------
  always @(*) begin
    if (sck_p != sck_q)   assume (sck_run == 2'd2);   // SCK high and low >= 2 clocks
    if (cs_n_p)           assume (!sck_p);            // SCK low while CS_n is high
    if (sck_rise_p)       assume (cs_lo == 2'd2);     // >= 2 clocks from CS_n fall to the first SCK
    if (!cs_n_p && cs_q)  assume (cs_hi == 2'd2);     // CS_n high >= 2 clocks between frames
    if (mosi_p != mosi_q) assume (!sck_p);            // MOSI changes only while SCK is low
    // From the last SCK to the CS_n rise: NO rule
  end

  // ---------------- synchronizer: on time or one clock late ----------------
  always @(*) begin
    assume (sck_d  == sck_p  || sck_d  == sck_q);
    assume (cs_n_d == cs_n_p || cs_n_d == cs_q);
    assume (mosi_d == mosi_p || mosi_d == mosi_q);
  end

  // ---------------- reference model: bytes ----------------
  reg [2:0] m_cnt   = 3'd0;
  reg [6:0] m_shift = 7'd0;
  wire [7:0] m_b    = {m_shift, mosi_p};                     // completed byte (at m_done)
  wire       m_done = !cs_n_p && sck_rise_p && (m_cnt == 3'd7);

  // ---------------- reference model: frame and command ----------------
  reg        f_first = 1'b1;     // next byte is a command
  reg        f_txb   = 1'b0;     // this frame is TX_BYTES
  reg        f_txw   = 1'b0;     // this frame is TX_WORDS
  reg [1:0]  f_sm    = 2'd0;     // target SM
  reg [1:0]  f_wcnt  = 2'd0;     // TX_WORDS: which byte within the word
  reg [23:0] f_acc   = 24'd0;    // TX_WORDS: first 3 bytes of the word

  // ---------------- reference model: expected push ----------------
  reg        pend      = 1'b0;   // a push is expected
  reg        pend_isb  = 1'b0;   // 1: TX_BYTES (single byte), 0: TX_WORDS (full word)
  reg [31:0] pend_word = 32'd0;  // TX_WORDS: the word; TX_BYTES: low 8 bits are the byte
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
      f_first <= 1'b1;                                     // frame ended: next byte is a command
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

  // TX_BYTES alignment: shiftdir bit of the target SM, PINCTRL[16]
  wire        exp_dir  = cfg_pinctrl[pend_sm * 32 + 16];
  wire [31:0] exp_data = !pend_isb ? pend_word
                       : (exp_dir  ? {pend_word[7:0], 24'd0} : {24'd0, pend_word[7:0]});

  // ---------------- properties ----------------
  always @(*) begin
    if (f_past_valid) begin
      if (tx_push != 4'd0) begin
        assert (pend);                                     // no unexpected push
        assert (tx_push == (4'd1 << pend_sm));             // correct SM, single push
        assert (tx_push_data == exp_data);                 // correct data and alignment
      end
      assert (!(pend && age > 3'd4));                      // a push is not lost or delayed
    end
  end

  // ---------------- cover ----------------
  always @(*) begin
    if (f_past_valid) begin
      cover (tx_push != 4'd0 && pend_isb);                 // a push with TX_BYTES
      cover (rx_valid && !frame_active && pend && pend_isb);  // CS-hold: the last data byte,
                                                              // arrives while CS appears to have risen
    end
  end

endmodule
