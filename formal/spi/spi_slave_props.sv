// spi_slave_props.sv - spi_slave.v icin formal property'ler (SymbiYosys)
// Pad'ler (*_p) host'un surdugu pinler: isa.md 3.7'deki host kurallari assume edilir.
// *_d: cipin synchronizer'inin yakaladigi deger. Her pad degisikligi ya o clock'ta ya da
// bir clock gec yakalanir (metastability her iki yone cozulebilir), her sinyal icin bagimsiz.
// Pad seviyesindeki bir referans model her tamamlanan byte'i toplar; assert'ler:
//   - her rx_valid, modelin tamamladigi bir byte'a karsilik gelir ve degeri dogrudur
//   - tamamlanan her byte en gec 4 clock icinde rx_valid ile teslim edilir (kayip yok)
// Reset sadece ilk clock'ta (power-on). src/ degismez.
`default_nettype none

module spi_slave_props (
    input wire       clk,
    // pad'ler (host)
    input wire       sck_p,
    input wire       cs_n_p,
    input wire       mosi_p,
    // synchronizer'in gordugu
    input wire       sck_d,
    input wire       cs_n_d,
    input wire       mosi_d,
    input wire [7:0] tx_byte
);

  // ---------------- reset: sadece ilk clock ----------------
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;
  wire rst_n = f_past_valid;

  // ---------------- tasarim ----------------
  wire       miso, frame_start, frame_active, rx_valid;
  wire [7:0] rx_byte;

  spi_slave dut (
      .clk(clk), .rst_n(rst_n),
      .sck_i(sck_d), .cs_n_i(cs_n_d), .mosi_i(mosi_d), .miso_o(miso),
      .frame_start(frame_start), .frame_active(frame_active),
      .rx_byte(rx_byte), .rx_valid(rx_valid), .tx_byte(tx_byte)
  );

  // ---------------- pad gecmisi ----------------
  reg       sck_q   = 1'b0;     // bir onceki clock'taki pad degerleri
  reg       cs_q    = 1'b1;
  reg       mosi_q  = 1'b0;
  reg [1:0] sck_run = 2'd0;     // sck_q kac clock'tir ayni (2'de doyar)
  reg [1:0] cs_lo   = 2'd0;     // CS_n kac clock'tir low (2'de doyar)
  reg [1:0] cs_hi   = 2'd0;     // CS_n kac clock'tir high (2'de doyar)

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
    if (cs_n_p)           assume (!sck_p);            // CS_n high iken SCK low (mode 0 bosta)
    if (sck_rise_p)       assume (cs_lo == 2'd2);     // CS_n dususunden ilk SCK'ya >= 2 clock
    if (!cs_n_p && cs_q)  assume (cs_hi == 2'd2);     // frame'ler arasi CS_n high >= 2 clock
    if (mosi_p != mosi_q) assume (!sck_p);            // MOSI sadece SCK low iken degisir
    // Son SCK dususunden CS_n yukselisine: kural YOK (CS, SCK'nin dustugu clock'ta kalkabilir)
  end

  // ---------------- synchronizer: zamaninda ya da bir clock gec ----------------
  always @(*) begin
    assume (sck_d  == sck_p  || sck_d  == sck_q);
    assume (cs_n_d == cs_n_p || cs_n_d == cs_q);
    assume (mosi_d == mosi_p || mosi_d == mosi_q);
  end

  // ---------------- referans model: pad seviyesinde byte toplama ----------------
  reg [2:0] m_cnt   = 3'd0;     // frame icinde kacinci bit
  reg [6:0] m_shift = 7'd0;     // son 7 bit
  reg [7:0] m_byte  = 8'd0;     // son tamamlanan byte
  reg       pending = 1'b0;     // tamamlandi, henuz rx_valid ile teslim edilmedi
  reg [2:0] age     = 3'd0;     // pending kac clock'tir bekliyor

  wire m_done = !cs_n_p && sck_rise_p && (m_cnt == 3'd7);

  always @(posedge clk) begin
    if (cs_n_p)
      m_cnt <= 3'd0;                                  // frame bitti: yarim byte atilir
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

  // ---------------- property'ler ----------------
  always @(*) begin
    if (f_past_valid) begin
      if (rx_valid)
        assert (pending && rx_byte == m_byte);        // sahte rx_valid yok, deger dogru
      assert (!(pending && age > 3'd3));              // tamamlanan byte kaybolmaz, gecikmez
    end
  end

  // ---------------- cover ----------------
  reg got_byte = 1'b0;
  always @(posedge clk) if (f_past_valid && rx_valid) got_byte <= 1'b1;

  always @(*) begin
    if (f_past_valid) begin
      cover (rx_valid);                               // bir byte teslim edildi
      cover (rx_valid && !frame_active);              // CS-hold yarisi: son byte, CS kalkmis gorunurken
      cover (frame_start && got_byte);                // bir byte'tan sonra ikinci frame basliyor
    end
  end

endmodule
