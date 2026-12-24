module clk_div #(
    parameter integer DIV = 4
) (
    input  wire clk,
    input  wire rst_n,
    output reg  clk_out
);
    reg [31:0] cnt;
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n) begin
            cnt     <= 32'd0;
            clk_out <= 1'b0;
        end else if (cnt == (DIV / 2) - 1) begin
            cnt     <= 32'd0;
            clk_out <= ~clk_out;
        end else begin
            cnt <= cnt + 32'd1;
        end
    end
endmodule
