-- Registers a BLE receive callback that echoes data back, then waits
frame.bluetooth.receive_callback(function(data)
    frame.bluetooth.send(data)
end)
-- Callbacks run between Lua instructions, not inside frame.sleep()
for _ = 1, 500 do frame.sleep(0.01) end
