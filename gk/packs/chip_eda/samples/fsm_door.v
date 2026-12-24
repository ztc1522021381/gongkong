module fsm_door (
    input  wire clk,
    input  wire rst_n,
    input  wire door_locked,
    input  wire start_cmd,
    input  wire stop_cmd,
    output reg  motor_on
);
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            motor_on <= 1'b0;
        else if (!door_locked || stop_cmd)
            motor_on <= 1'b0;
        else if (start_cmd)
            motor_on <= 1'b1;
    end
endmodule
