/*
 * host_ctrl.v - turns the byte stream from spi_slave into commands, controls the core.
 *
 * Frame = CS low interval. The first byte of a frame is the command:
 *   0x01 IMEM_WRITE : addr, then (hi, lo) pairs; writes on each lo, addr++
 *   0x02 REG_WRITE  : reg, b3 b2 b1 b0 (MSB first); atomic write on the 4th byte
 *   0x03 REG_READ   : reg, 4 dummy bytes; b3 b2 b1 b0 on MISO (snapshot)
 *   0x1n TX_BYTES   : each byte is one word into the FIFO of SM n (aligned by shiftdir)
 *   0x2n TX_WORDS   : every 4 bytes (MSB first) are one word into the FIFO of SM n
 *   0x3n RX_READ    : dummy bytes; words of the RX FIFO of SM n on MISO (MSB first),
 *                     data starts in the byte right after the command. If the FIFO is empty, word 0 is returned
 *                     and no pop is done. The pop happens when the last byte (b0) of the word is given
 *                     to spi_slave for sending (commit point). At frame end, only the next word that was
 *                     peeked is not popped. If a frame ends in the middle of a word,
 *                     that word is popped but its b0 was not sent: the host must always
 *                     read command + 4n bytes (isa.md 7.3).
 *   other           : the rest of the frame is ignored
 *
 * Frame end: in the cycle where CS rises (frame_active=0), the rx_valid of the last byte
 * may also arrive (if the host raises CS right after the last SCK). In this case the byte
 * is processed first, then the state returns to S_CMD (the frame-end block in the FSM comes after rx_valid).
 *
 * Register map:
 *   0x00     CTRL        [NSM-1:0] sm_en
 *   0x01     STATUS      [3:0] tx_full, [7:4] tx_empty, [11:8] tx_overflow,
 *                        [15:12] rx_empty, [19:16] rx_full, [23:20] rx_overflow
 *                        (write, W1C: writing 1 to bits in [11:8] and [23:20] clears the overflow)
 *   0x10+2n  SMn_CLKDIV
 *   0x11+2n  SMn_PINCTRL
 *   0x18+n   SMn_EXECCTRL [5:0] wrap_bottom, [11:6] wrap_top, [12] wrap_en,
 *                        [16:13] side_base, [18:17] side_count, [19] side_pindir,
 *                        [20] side_opt, [21] release_on_disable
 *                        (other bits reserved: writes have no effect, reads give 0. Reset 0 = v1 behavior)
 *
 * SPDX-License-Identifier: Apache-2.0
 */

`default_nettype none

module host_ctrl #(
    parameter integer NSM = 4          // at most 4 (STATUS fields are 4 bits each)
) (
    input  wire              clk,
    input  wire              rst_n,

    // spi_slave side
    input  wire              frame_active,
    input  wire [7:0]        rx_byte,
    input  wire              rx_valid,
    output reg  [7:0]        tx_byte,      // combinational: sampled by spi_slave in the rx_valid cycle

    // core: instruction memory
    output reg               imem_we,
    output reg  [5:0]        imem_waddr,
    output reg  [15:0]       imem_wdata,

    // core: TX FIFOs
    output reg  [NSM-1:0]    tx_push,
    output reg  [31:0]       tx_push_data,
    output reg  [NSM-1:0]    tx_clear_ovf,
    input  wire [NSM-1:0]    tx_full,
    input  wire [NSM-1:0]    tx_empty,
    input  wire [NSM-1:0]    tx_overflow,

    // core: RX FIFOs (SM -> host)
    output reg  [NSM-1:0]    rx_pop,
    output reg  [NSM-1:0]    rx_clear_ovf,
    input  wire [NSM*32-1:0] rx_rdata,     // FWFT: head word of each FIFO
    input  wire [NSM-1:0]    rx_empty,
    input  wire [NSM-1:0]    rx_full,
    input  wire [NSM-1:0]    rx_overflow,

    // core: control and config
    output reg  [NSM-1:0]    sm_en,
    output reg  [NSM*32-1:0] cfg_clkdiv,
    output reg  [NSM*32-1:0] cfg_pinctrl,
    output wire [NSM*32-1:0] cfg_execctrl  // 32-bit port per SM; only the low EXEC_W bits are flops
);

  // Number of implemented EXECCTRL bits: wrap [12:0] + side-set [21:13].
  // Only this many flops exist; upper bits of the port are constant 0 (synthesis removes them).
  localparam integer EXEC_W = 22;

  // 3- and 4-bit forms of NSM: comparison at the same width as the address fields
  // (Verilator WIDTHEXPAND). The value does not change since NSM <= 4.
  /* verilator lint_off WIDTHTRUNC */  // NSM <= 4: fits in 3 bits
  localparam [2:0] NSM_3 = NSM;
  localparam [3:0] NSM_4 = NSM;
  /* verilator lint_on WIDTHTRUNC */

  // ---------------------------------------------------------------
  // 1. States: "where am I in the frame?"
  // ---------------------------------------------------------------
  localparam [3:0] S_CMD       = 4'd0,
                   S_IMEM_ADDR = 4'd1,
                   S_IMEM_HI   = 4'd2,
                   S_IMEM_LO   = 4'd3,
                   S_WR_ADDR   = 4'd4,
                   S_WR_DATA   = 4'd5,
                   S_RD_ADDR   = 4'd6,
                   S_RD_DATA   = 4'd7,
                   S_TXB       = 4'd8,
                   S_TXW       = 4'd9,
                   S_IGNORE    = 4'd10,
                   S_RXR       = 4'd11;

  // Control registers (with reset)
  reg [3:0] state;
  reg [1:0] cnt;          // byte counter for WR_DATA, TXW and RXR (0..3)
  reg [7:0] reg_addr;     // REG_WRITE target address
  reg [1:0] sm_sel;       // target SM of TX_BYTES / TX_WORDS / RX_READ
  reg [5:0] imem_addr;    // IMEM_WRITE address counter
  reg       word_ok;      // RX_READ: is the word being sent real (was the FIFO non-empty when peeked)
  reg [NSM*EXEC_W-1:0] exec_q;   // EXECCTRL: EXEC_W bits per SM

  // Data registers (no reset)
  reg [7:0]  imem_hi;     // upper byte of the instruction, waits until lo arrives
  reg [23:0] acc;         // first 3 bytes of the 32-bit word
  reg [23:0] rd_shadow;   // REG_READ / RX_READ snapshot: b2 b1 b0 (b3 goes out directly)

  // full word as soon as the 4th byte arrives
  wire [31:0] word = {acc, rx_byte};

  // EXECCTRL port: EXEC_W bits of each SM, upper bits 0
  genvar g;
  generate
    for (g = 0; g < NSM; g = g + 1) begin : g_exec
      assign cfg_execctrl[g*32 +: 32] = {{(32-EXEC_W){1'b0}}, exec_q[g*EXEC_W +: EXEC_W]};
    end
  endgenerate

  // ---------------------------------------------------------------
  // 2. Register read (combinational). Address = the byte arriving now.
  // ---------------------------------------------------------------
  reg [31:0] status;
  always @(*) begin
    status             = 32'd0;
    status[0 +: NSM]   = tx_full;
    status[4 +: NSM]   = tx_empty;
    status[8 +: NSM]   = tx_overflow;
    status[12 +: NSM]  = rx_empty;
    status[16 +: NSM]  = rx_full;
    status[20 +: NSM]  = rx_overflow;
  end

  // 0x10..0x17: CLKDIV/PINCTRL. With NSM=4 the [3:1] < 4 condition excludes addresses 0x18..
  wire rd_is_cfg  = (rx_byte[7:4]  == 4'h1)     && (rx_byte[3:1]  < NSM_3);
  wire wr_is_cfg  = (reg_addr[7:4] == 4'h1)     && (reg_addr[3:1] < NSM_3);
  // 0x18..0x1B: EXECCTRL
  wire rd_is_exec = (rx_byte[7:3]  == 5'b00011) && (rx_byte[2:0]  < NSM_3);
  wire wr_is_exec = (reg_addr[7:3] == 5'b00011) && (reg_addr[2:0] < NSM_3);

  reg [31:0] rd_val;
  always @(*) begin
    rd_val = 32'd0;
    if (rx_byte == 8'h00)
      rd_val[0 +: NSM] = sm_en;
    else if (rx_byte == 8'h01)
      rd_val = status;
    else if (rd_is_cfg)
      rd_val = rx_byte[0] ? cfg_pinctrl[rx_byte[3:1]*32 +: 32]
                          : cfg_clkdiv [rx_byte[3:1]*32 +: 32];
    else if (rd_is_exec)
      rd_val[EXEC_W-1:0] = exec_q[rx_byte[1:0]*EXEC_W +: EXEC_W];
  end

  // RX_READ: which SM? sm_sel is not written yet in the command byte -> take it from rx_byte
  wire        is_rx_cmd  = (rx_byte[7:4] == 4'h3) && (rx_byte[3:0] < NSM_4);
  wire [1:0]  rx_sel     = (state == S_CMD) ? rx_byte[1:0] : sm_sel;
  wire        rx_head_ok = !rx_empty[rx_sel];
  wire [31:0] rx_word    = rx_head_ok ? rx_rdata[rx_sel*32 +: 32] : 32'd0;  // 0 if empty

  // ---------------------------------------------------------------
  // 3. Byte going to MISO (combinational)
  //    spi_slave takes it in the rx_valid cycle and sends it in the NEXT byte.
  // ---------------------------------------------------------------
  always @(*) begin
    case (state)
      // RX_READ: b3 of the first word, only in the rx_valid cycle of the command byte. At frame
      // start (cs_fall) rx_byte is the last byte of the previous frame: MISO stays 0 there.
      S_CMD:     tx_byte = (rx_valid && is_rx_cmd) ? rx_word[31:24] : 8'h00;
      S_RD_ADDR: tx_byte = rd_val[31:24];      // address is arriving now -> b3 is ready immediately
      S_RD_DATA: tx_byte = rd_shadow[23:16];   // b2, b1, b0, then 0
      S_RXR:     tx_byte = (cnt == 2'd0) ? rx_word[31:24]       // peek at the new word
                                         : rd_shadow[23:16];    // b2, b1, b0
      default:   tx_byte = 8'h00;
    endcase
  end

  // shiftdir bit of the target SM (PINCTRL[16]) for TX_BYTES alignment
  wire shiftdir_sel = cfg_pinctrl[sm_sel*32 + 16];

  // ---------------------------------------------------------------
  // 4. FSM and control registers
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (!rst_n) begin
      state        <= S_CMD;
      cnt          <= 2'd0;
      reg_addr     <= 8'd0;
      sm_sel       <= 2'd0;
      imem_addr    <= 6'd0;
      imem_we      <= 1'b0;
      imem_waddr   <= 6'd0;
      tx_push      <= {NSM{1'b0}};
      tx_clear_ovf <= {NSM{1'b0}};
      rx_pop       <= {NSM{1'b0}};
      rx_clear_ovf <= {NSM{1'b0}};
      word_ok      <= 1'b0;
      sm_en        <= {NSM{1'b0}};
      cfg_clkdiv   <= {NSM*32{1'b0}};
      cfg_pinctrl  <= {NSM*32{1'b0}};
      exec_q       <= {NSM*EXEC_W{1'b0}};
    end else begin
      // Pulses: default 0, 1 only in the relevant cycle
      imem_we      <= 1'b0;
      tx_push      <= {NSM{1'b0}};
      tx_clear_ovf <= {NSM{1'b0}};
      rx_pop       <= {NSM{1'b0}};
      rx_clear_ovf <= {NSM{1'b0}};

      if (rx_valid) begin
        case (state)
          S_CMD: begin
            cnt    <= 2'd0;
            sm_sel <= rx_byte[1:0];
            casez (rx_byte)
              8'h01:   state <= S_IMEM_ADDR;
              8'h02:   state <= S_WR_ADDR;
              8'h03:   state <= S_RD_ADDR;
              8'h1?:   state <= (rx_byte[3:0] < NSM_4) ? S_TXB : S_IGNORE;
              8'h2?:   state <= (rx_byte[3:0] < NSM_4) ? S_TXW : S_IGNORE;
              8'h3?:   if (is_rx_cmd) begin
                         state   <= S_RXR;
                         cnt     <= 2'd1;          // b3 of the first word was given in this byte
                         word_ok <= rx_head_ok;
                       end else
                         state   <= S_IGNORE;
              default: state <= S_IGNORE;
            endcase
          end

          // --- IMEM_WRITE ---
          S_IMEM_ADDR: begin
            imem_addr <= rx_byte[5:0];
            state     <= S_IMEM_HI;
          end
          S_IMEM_HI: state <= S_IMEM_LO;
          S_IMEM_LO: begin
            imem_we    <= 1'b1;
            imem_waddr <= imem_addr;
            imem_addr  <= imem_addr + 6'd1;
            state      <= S_IMEM_HI;
          end

          // --- REG_WRITE ---
          S_WR_ADDR: begin
            reg_addr <= rx_byte;
            state    <= S_WR_DATA;
          end
          S_WR_DATA: begin
            cnt <= cnt + 2'd1;
            if (cnt == 2'd3) begin
              state <= S_IGNORE;               // extra bytes are ignored
              if (reg_addr == 8'h00)
                sm_en <= word[NSM-1:0];
              else if (reg_addr == 8'h01) begin
                tx_clear_ovf <= word[8 +: NSM];
                rx_clear_ovf <= word[20 +: NSM];
              end
              else if (wr_is_cfg) begin
                if (reg_addr[0]) cfg_pinctrl[reg_addr[3:1]*32 +: 32] <= word;
                else             cfg_clkdiv [reg_addr[3:1]*32 +: 32] <= word;
              end
              else if (wr_is_exec)
                exec_q[reg_addr[1:0]*EXEC_W +: EXEC_W] <= word[EXEC_W-1:0];
            end
          end

          // --- REG_READ --- (data path below)
          S_RD_ADDR: state <= S_RD_DATA;

          // --- TX_BYTES / TX_WORDS ---
          S_TXB: tx_push[sm_sel] <= 1'b1;
          S_TXW: begin
            cnt <= cnt + 2'd1;
            if (cnt == 2'd3) tx_push[sm_sel] <= 1'b1;
          end

          // --- RX_READ ---
          // cnt 0: peek at new word, 1-2: shift, 3: last byte given -> pop (commit)
          S_RXR: begin
            cnt <= cnt + 2'd1;
            if (cnt == 2'd0) word_ok <= rx_head_ok;
            if (cnt == 2'd3) rx_pop[sm_sel] <= word_ok;
          end

          default: ;                           // S_RD_DATA, S_IGNORE
        endcase
      end

      // End of frame (CS high): the next first byte is a command again.
      // This block must come AFTER rx_valid: CS can rise in the same cycle as the last byte's rx_valid.
      // In that case the byte is processed above first (commit), then here the state
      // is reset (the last nonblocking assignment to the same register wins).
      if (!frame_active) begin
        state <= S_CMD;
        cnt   <= 2'd0;
      end
    end
  end

  // ---------------------------------------------------------------
  // 5. Data path (no reset: the control side decides when they are valid)
  // ---------------------------------------------------------------
  always @(posedge clk) begin
    if (rx_valid) begin
      case (state)
        S_IMEM_HI: imem_hi    <= rx_byte;
        S_IMEM_LO: imem_wdata <= {imem_hi, rx_byte};
        S_WR_DATA: acc        <= {acc[15:0], rx_byte};
        S_TXW: begin
          acc <= {acc[15:0], rx_byte};
          if (cnt == 2'd3) tx_push_data <= word;
        end
        S_TXB:     tx_push_data <= shiftdir_sel ? {rx_byte, 24'd0} : {24'd0, rx_byte};
        S_RD_ADDR: rd_shadow  <= rd_val[23:0];                 // snapshot (b2 b1 b0)
        S_RD_DATA: rd_shadow  <= {rd_shadow[15:0], 8'h00};     // shift one byte
        S_CMD:     if (is_rx_cmd) rd_shadow <= rx_word[23:0];   // RX_READ: first word
        S_RXR:     rd_shadow  <= (cnt == 2'd0) ? rx_word[23:0]              // new word
                                               : {rd_shadow[15:0], 8'h00};  // shift
        default: ;
      endcase
    end
  end

endmodule

`default_nettype wire
