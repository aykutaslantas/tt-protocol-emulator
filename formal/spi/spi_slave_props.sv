// spi_slave_props.sv - formal properties for spi_slave.v (SymbiYosys)
// Pads (*_p) are the pins driven by the host: the host rules in isa.md 3.7 are assumed.
// *_d: the value captured by the chip's synchronizer. Every pad change is captured either in that clock or
// one clock late (metastability can resolve either way), independently for each signal.
// A pad-level reference model collects every completed byte; the asserts:
//   - every rx_valid matches a byte completed by the model and its value is correct
//   - every completed byte is delivered with rx_valid within 4 clocks (no loss)
// Reset only on the first clock (power-on). src/ is not changed.
`default_nettype none

module spi_slave_props (
    input wire       clk,
    // pads (host)
    input wire       sck_p,
    input wire       cs_n_p,
    input wire       mosi_p,
    // seen by the synchronizer
    input wire       sck_d,
    input wire       cs_n_d,
    input wire       mosi_d,
    input wire [7:0] tx_byte
);

  // ---------------- reset: first clock only ----------------
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;
  wire rst_n = f_past_valid;

  // ---------------- design ----------------
  wire       miso, frame_start, frame_active, rx_valid;
  wire [7:0] rx_byte;

  spi_slave dut (
      .clk(clk), .rst_n(rst_n),
      .sck_i(sck_d), .cs_n_i(cs_n_d), .mosi_i(mosi_d), .miso_o(miso),
      .frame_start(frame_start), .frame_active(frame_active),
      .rx_byte(rx_byte), .rx_valid(rx_valid), .tx_byte(tx_byte)
  );

  // ---------------- pad history ----------------
  reg       sck_q   = 1'b0;     // pad values on the previous clock
  reg       cs_q    = 1'b1;
  reg       mosi_q  = 1'b0;
  reg [1:0] sck_run = 2'd0;     // for how many clocks sck_q has been the same (saturates at 2)
  reg [1:0] cs_lo   = 2'd0;     // for how many clocks CS_n has been low (saturates at 2)
  reg [1:0] cs_hi   = 2'd0;     // for how many clocks CS_n has been high (saturates at 2)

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
    if (cs_n_p)           assume (!sck_p);            // SCK low while CS_n is high (mode 0 idle)
    if (sck_rise_p)       assume (cs_lo == 2'd2);     // >= 2 clocks from CS_n fall to the first SCK
    if (!cs_n_p && cs_q)  assume (cs_hi == 2'd2);     // CS_n high >= 2 clocks between frames
    if (mosi_p != mosi_q) assume (!sck_p);            // MOSI changes only while SCK is low
    // From the last SCK fall to the CS_n rise: NO rule (CS can rise in the clock where SCK falls)
  end

  // ---------------- synchronizer: on time or one clock late ----------------
  always @(*) begin
    assume (sck_d  == sck_p  || sck_d  == sck_q);
    assume (cs_n_d == cs_n_p || cs_n_d == cs_q);
    assume (mosi_d == mosi_p || mosi_d == mosi_q);
  end

  // ---------------- reference model: byte collection at pad level ----------------
  reg [2:0] m_cnt   = 3'd0;     // which bit within the frame
  reg [6:0] m_shift = 7'd0;     // last 7 bits
  reg [7:0] m_byte  = 8'd0;     // last completed byte
  reg       pending = 1'b0;     // completed, not yet delivered with rx_valid
  reg [2:0] age     = 3'd0;     // for how many clocks pending has been waiting

  wire m_done = !cs_n_p && sck_rise_p && (m_cnt == 3'd7);

  always @(posedge clk) begin
    if (cs_n_p)
      m_cnt <= 3'd0;                                  // frame ended: a half byte is discarded
    else if (sck_rise_p) begin
      m_cnt   <= m_cnt + 3'd1;
      m_shift <= {m_shift[5:0], mosi_p};
    end

    if (m_done) begin
      m_byte  <= {m_shift, mosi_p};
      pending <= 1'b1;
      age     <= 3'd0;
    end else if (rx_valid)
      pending <= 1'b0;
    else if (pending && age != 3'd7)
      age <= age + 3'd1;
  end

  // ---------------- properties ----------------
  always @(*) begin
    if (f_past_valid) begin
      if (rx_valid)
        assert (pending && rx_byte == m_byte);        // no spurious rx_valid, value is correct
      assert (!(pending && age > 3'd3));              // a completed byte is not lost or delayed
    end
  end

  // ---------------- cover ----------------
  reg got_byte = 1'b0;
  always @(posedge clk) if (f_past_valid && rx_valid) got_byte <= 1'b1;

  always @(*) begin
    if (f_past_valid) begin
      cover (rx_valid);                               // a byte was delivered
      cover (rx_valid && !frame_active);              // CS-hold case: last byte, arrives while CS appears to have risen
      cover (frame_start && got_byte);                // a second frame starts after a byte
    end
  end

endmodule
