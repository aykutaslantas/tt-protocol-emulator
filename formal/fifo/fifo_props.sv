// fifo_props.sv - fifo.v icin formal property'ler (SymbiYosys)
// fifo'yu instantiate eder; yanina farkli yazilmis bir referans model koyar (pointer yok,
// bas eleman alt bitlerde, pop'ta kaydirma) ve her clock'ta ikisinin ayni oldugunu assert eder.
// src/ degismez.
`default_nettype none

module fifo_props #(
    parameter integer WIDTH = 8,     // veri genisligi kanitin sonucunu degistirmez; kucuk = hizli
    parameter integer DEPTH = 4      // cipteki deger
) (
    input wire             clk,
    input wire             rst_n,
    input wire             push,
    input wire [WIDTH-1:0] push_data,
    input wire             pop,
    input wire             clear_overflow
);

  // ---------------- tasarim ----------------
  wire             full, empty, overflow;
  wire [WIDTH-1:0] pop_data;

  fifo #(.WIDTH(WIDTH), .DEPTH(DEPTH)) dut (
      .clk(clk), .rst_n(rst_n),
      .push(push), .push_data(push_data), .full(full),
      .pop(pop), .pop_data(pop_data), .empty(empty),
      .overflow(overflow), .clear_overflow(clear_overflow)
  );

  // ---------------- reset ----------------
  // Ilk clock'ta reset zorunlu (assume). Sonrasinda rst_n de serbest: solver istedigi
  // anda reset verebilir, model de tasarim gibi senkron resetlenir.
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;
  always @(*) if (!f_past_valid) assume(!rst_n);

  // ---------------- referans model ----------------
  localparam integer CW = $clog2(DEPTH + 1);           // 0..DEPTH

  reg [WIDTH*DEPTH-1:0] q;                               // q[WIDTH-1:0] = bas eleman
  reg [CW-1:0]          m_count;
  reg                   m_ovf;

  wire m_full  = (m_count == DEPTH);
  wire m_empty = (m_count == 0);
  wire m_push  = push && !m_full;                        // doluyken yazma reddedilir
  wire m_pop   = pop  && !m_empty;                       // bosken okuma yok sayilir

  // pop: kaydir; push: yeni eleman son dolu yerin arkasina (pop ayni clock'taysa bir asagi)
  wire [WIDTH*DEPTH-1:0] q_shift = m_pop ? (q >> WIDTH) : q;
  wire [CW-1:0]          wpos    = m_count - m_pop;
  wire [WIDTH*DEPTH-1:0] wmask   = {{(WIDTH*(DEPTH-1)){1'b0}}, {WIDTH{1'b1}}} << (WIDTH * wpos);
  wire [WIDTH*DEPTH-1:0] wval    = {{(WIDTH*(DEPTH-1)){1'b0}}, push_data}     << (WIDTH * wpos);

  always @(posedge clk) begin
    if (!rst_n) begin
      m_count <= 0;
      m_ovf   <= 1'b0;
    end else begin
      q       <= m_push ? ((q_shift & ~wmask) | wval) : q_shift;
      m_count <= m_count + m_push - m_pop;
      if (push && m_full)       m_ovf <= 1'b1;           // set, clear'dan oncelikli
      else if (clear_overflow)  m_ovf <= 1'b0;
    end
  end

  // ---------------- property'ler ----------------
  always @(*) begin
    if (f_past_valid) begin
      assert (empty    == m_empty);
      assert (full     == m_full);
      assert (overflow == m_ovf);
      if (!m_empty)
        assert (pop_data == q[WIDTH-1:0]);               // FWFT: siradaki eleman hep cikista
    end
  end

  // ---------------- cover: kanitin bos gecmedigini gosterir ----------------
  reg seen_pop = 1'b0;                                   // en az bir pop oldu mu (pointer sarmasi)
  always @(posedge clk) if (!rst_n) seen_pop <= 1'b0; else if (m_pop) seen_pop <= 1'b1;

  always @(*) begin
    if (f_past_valid && rst_n) begin
      cover (full);                                      // FIFO dolabiliyor
      cover (full && seen_pop);                          // pop'tan sonra tekrar doluyor: pointer'lar sariyor
      cover (overflow);                                  // overflow olabiliyor
      cover (m_count == 2 && push && pop);               // ayni clock'ta push + pop
      cover (overflow && clear_overflow && push && full);// set ve clear ayni anda
    end
  end

endmodule
