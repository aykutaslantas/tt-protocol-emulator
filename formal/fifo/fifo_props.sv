// fifo_props.sv - formal properties for fifo.v (SymbiYosys)
// Instantiates fifo and puts a differently written reference model next to it (no pointers,
// head element in the low bits, shift on pop) and asserts on every clock that both are the same.
// src/ is not changed.
`default_nettype none

module fifo_props #(
    parameter integer WIDTH = 8,     // data width does not change the proof result; small = fast
    parameter integer DEPTH = 4      // value on the chip
) (
    input wire             clk,
    input wire             rst_n,
    input wire             push,
    input wire [WIDTH-1:0] push_data,
    input wire             pop,
    input wire             clear_overflow
);

  // ---------------- design ----------------
  wire             full, empty, overflow;
  wire [WIDTH-1:0] pop_data;

  fifo #(.WIDTH(WIDTH), .DEPTH(DEPTH)) dut (
      .clk(clk), .rst_n(rst_n),
      .push(push), .push_data(push_data), .full(full),
      .pop(pop), .pop_data(pop_data), .empty(empty),
      .overflow(overflow), .clear_overflow(clear_overflow)
  );

  // ---------------- reset ----------------
  // Reset is forced on the first clock (assume). After that rst_n is also free: the solver can reset
  // at any time, the model is reset synchronously like the design.
  reg f_past_valid = 1'b0;
  always @(posedge clk) f_past_valid <= 1'b1;
  always @(*) if (!f_past_valid) assume(!rst_n);

  // ---------------- reference model ----------------
  localparam integer CW = $clog2(DEPTH + 1);           // 0..DEPTH

  reg [WIDTH*DEPTH-1:0] q;                               // q[WIDTH-1:0] = head element
  reg [CW-1:0]          m_count;
  reg                   m_ovf;

  wire m_full  = (m_count == DEPTH);
  wire m_empty = (m_count == 0);
  wire m_push  = push && !m_full;                        // write is rejected when full
  wire m_pop   = pop  && !m_empty;                       // read is ignored when empty

  // pop: shift; push: new element goes behind the last full slot (one lower if pop is in the same clock)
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
      if (push && m_full)       m_ovf <= 1'b1;           // set has priority over clear
      else if (clear_overflow)  m_ovf <= 1'b0;
    end
  end

  // ---------------- properties ----------------
  always @(*) begin
    if (f_past_valid) begin
      assert (empty    == m_empty);
      assert (full     == m_full);
      assert (overflow == m_ovf);
      if (!m_empty)
        assert (pop_data == q[WIDTH-1:0]);               // FWFT: next element is always at the output
    end
  end

  // ---------------- cover: shows the proof is not vacuous ----------------
  reg seen_pop = 1'b0;                                   // has at least one pop happened (pointer wrap)
  always @(posedge clk) if (!rst_n) seen_pop <= 1'b0; else if (m_pop) seen_pop <= 1'b1;

  always @(*) begin
    if (f_past_valid && rst_n) begin
      cover (full);                                      // FIFO can fill up
      cover (full && seen_pop);                          // fills again after a pop: pointers wrap
      cover (overflow);                                  // overflow can happen
      cover (m_count == 2 && push && pop);               // push + pop in the same clock
      cover (overflow && clear_overflow && push && full);// set and clear at the same time
    end
  end

endmodule
