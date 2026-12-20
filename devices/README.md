# devices/

Firmware for the LoRaLarm sensor/alarm nodes. Each directory is one firmware line. The node
hardware is RAKwireless WisBlock: a RAK3172 or RAK4631-R core module, RAK1901/1902/1903/1904/1906
sensors and a RAK19003 or RAK19007 base board with a switch input on `WB_IO1`.

| Directory | Status | What it is |
|---|---|---|
| [`rui3_sensor2/`](rui3_sensor2/) | **Current — use this for new nodes** | Modular RUI3 firmware for RAK3172 and RAK4631-R, Cayenne LPP payload. Start at its [README](rui3_sensor2/README.md): build, settings, AT-command provisioning |
| [`rui3_sensor/`](rui3_sensor/) | **Legacy** (v33) — do not flash on new nodes | The previous monolithic RUI3 sketch. Kept only for nodes already running v33 in the field |
| [`arduino_rak4631/`](arduino_rak4631/) | Older Arduino sketch | Alarm node for RAK4631 + RAK19007 (LIS3DH on slot C), plain Arduino rather than RUI3. No README; the version history is in the header of `arduino_rak4631.ino` |

The two RUI3 lines share the Cayenne LPP channel map, the downlinks and almost all AT commands
(`rui3_sensor2` adds `ATC+BATMODE`), so the server codecs need no change when a node moves from v33
to `rui3_sensor2`. You can tell them apart on channel 7: version byte `33` is v33, `103` is
`rui3_sensor2`.
