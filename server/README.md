# server/

Code for the LoRaLarm server side: base units/gateways, network server and integration layers.

See also the knowledge base for the ChirpStack/Mosquitto setup on the "lora" box, for the reference architecture.

| Directory | Contents |
|---|---|
| `chirpstack/` | ChirpStack payload codecs (`codecs/`), captured uplink fixtures (`fixtures/`), the Node-RED → ChirpStack/InfluxDB/Python migration spec |
| `deploy/` | Deployment artifacts: `loralarm.service`, env template, install/deploy scripts; `README.md` (Debian LXC flow) and `loralarm-service-deployment-guide.md` (dedicated host via git checkout) |
| `houses/` | Per-instance house templates (`stugen/`, `hamn/`, `villa/`): applications, defaults, devices and users for one installation; see `houses/README.md` |
| `node-red/` | Legacy Node-RED flows (migration source) |
| `python/` | The loralarm Python service (ChirpStack MQTT → notifications, SQLite event store, web dashboard); see `python/README.md` and `python/ARCHITECTURE.md` |
