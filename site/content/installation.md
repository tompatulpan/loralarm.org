---
title: "Installation"
---

*Senast uppdaterad 2026-12-20. Kommandona är skrivna för Ubuntu Server 26.04 LTS och fungerar även på 24.04 LTS. Testat i VM – en mini-PC eller Raspberry Pi går lika bra.*

## Så hänger delarna ihop

```
LoRa-enhet → gateway → ChirpStack → Mosquitto → loralarm-tjänsten → mobilen
```

| Komponent | Roll |
|---|---|
| [ChirpStack](https://www.chirpstack.io/) v4 | LoRaWAN-nätverksserver: tar emot uplinks, avkodar payloaden och publicerar den på MQTT |
| [Mosquitto](https://mosquitto.org/) | MQTT-broker som ChirpStack och loralarm-tjänsten kommunicerar via |
| [loralarm-tjänsten](https://github.com/tompatulpan/loralarm.org/tree/main/server/python) | Utvärderar larmregler, loggar händelser i SQLite, skickar notiser och tar emot downlinks |
| [ntfy](https://ntfy.sh/) | Pushnotiser till Android och dator |
| [Pushover](https://pushover.net/) | Pushnotiser till iPhone – proprietär programvara (ntfy på iOS går via ntfy.sh och kan vara mindre pålitlig) |

Allt installeras på samma maskin. Vill du inte drifta egen nätverksserver går det att använda [The Things Stack](https://www.thethingsnetwork.org/) i stället för steg 2–4. Hostad ChirpStack är ett tredje alternativ: leverantörer som [ChirpCloud](https://chirpcloud.co.uk/) driver managed ChirpStack v4 med MQTT-integration, så steg 2–4 flyttar till leverantören och loralarm-tjänsten (steg 5) prenumererar på deras MQTT-flöde från din egen maskin. Kontrollera att abonnemanget inkluderar MQTT-åtkomst med JSON-payload och tillåter downlinks.

Den här guiden är under arbete och inte en komplett härdad installation – se säkerhetsnoteringarna nedan som allmänna utgångspunkter, inte en färdig checklista.

## Automatisk installation (bash)

De flesta stegen nedan kan köras automatiskt på en ny Ubuntu 24.04/26.04- eller Debian 12/13-värd eller LXC-container.

### Innan du kör skriptet (manuellt)

1. **En ny maskin** – Ubuntu 24.04/26.04 eller Debian 12/13, med internetåtkomst (skriptet behöver apt-källorna, GitHub och PyPI) och root- eller sudo-åtkomst.
2. **Valfri härdning** – på en maskin du behåller, skapa först en egen administratör med SSH-nycklar (steg 1 nedan). Hoppa över det på en tillfällig LXC som du administrerar från konsolen; skriptet körs som root i båda fallen, och tjänsten kör sedan som den oprivilegierade användaren `loralarm` som skriptet skapar – inte som din administratör och inte som root.
3. **Tre beslut** (standard inom parentes):
   - `WEB_HOST` – var webbappen lyssnar (`127.0.0.1`, för en Cloudflare Tunnel på samma värd). Kör med `WEB_HOST=<lan-ip>` om tunneln körs på en annan maskin eller du vill ha direkt LAN-åtkomst. Vanlig HTTP är ok på ditt eget betrodda LAN – lägg till HTTPS senare med tunneln i steg 8 när du vill ha push eller åtkomst utifrån; på obetrodda nät, använd tunneln eller VPN från början.
   - `GATEWAY_REGION` – regionsprefixet för gateway-bryggans MQTT-ämnen (`eu868`). Det måste matcha dina enhetsprofilers region (t.ex. `us915_0` för US915); gatewayns paket når bara ChirpStack när prefixen matchar.
   - `SKIP_NTFY=1` – utelämna ntfy (standard: ntfy installeras).
4. **Ha redo till stegen efter skriptet** – enheternas DevEUI/AppKey, ett Pushover-konto med nycklar och domännamnen för HTTPS-tunneln.

```bash
sudo apt update && sudo apt install -y git
sudo git clone https://github.com/tompatulpan/loralarm.org.git /opt/loralarm/loralarm.org
sudo bash /opt/loralarm/loralarm.org/server/deploy/setup.sh
```

Skriptet är idempotent (säkert att köra om) och sköter: grundpaket, ChirpStacks och ntfys apt-källor, PostgreSQL-rollen och databasen med genererat lösenord (sparas i `/etc/loralarm/setup-secrets.env`, 600 root), ChirpStacks MQTT/JSON-konfiguration, gateway-bryggans regionsprefixade MQTT-ämnen (`GATEWAY_REGION`, standard `eu868` – måste matcha dina enhetsprofilers region), användaren `loralarm`, Python-venv, konfigureringsmallar i `/etc/loralarm/` och en färdig systemd-enhet. Två portval att känna till: ChirpStacks webbgränssnitt flyttas till port **8081** (loralarms webbapp använder 8080), och loralarms webbapp lyssnar som standard på `127.0.0.1`, vilket passar en Cloudflare Tunnel på samma värd.

Det som kräver dina uppgifter kan inte automatiseras – skriptet skriver ut en checklista i slutet: ChirpStacks adminlösenord, applikation/enhet/profil och codec, din egen `devices.json`, token och VAPID-nycklar, gatewayn och HTTPS-tunneln. De manuella stegen nedan är referensen både för vad skriptet gör och för de delar det inte kan göra. Validerat på en ny Debian 13 LXC-container med nuvarande skript (full installation plus omkörning, 2026-12-20; Ubuntu 24.04/26.04 återstår att testa). Om något fallerar på din plattform är de manuella stegen reservvägen.

## 1. Servern

```bash
# som root
apt update && apt upgrade -y
adduser lora                  # välj eget användarnamn
usermod -aG sudo lora
reboot
```

Logga sedan in som den nya användaren.

Kör du `setup.sh` behövs steget inte – skriptet körs direkt som root på den nya värden. Användaren och omstarten ovan är för den manuella vägen nedan och för grundhärdning (egen sudo-användare i stället för root-inloggning).

## 2. ChirpStack och Mosquitto

Kortversion av ChirpStacks [snabbstart för Debian/Ubuntu](https://www.chirpstack.io/docs/getting-started/debian-ubuntu.html):

```bash
sudo apt install mosquitto mosquitto-clients redis-server redis-tools postgresql gpg curl
```

```bash
sudo -u postgres psql
```

```sql
create role chirpstack with login password 'chirpstack';
create database chirpstack with owner chirpstack;
\c chirpstack
create extension pg_trgm;
\q
```

```bash
sudo mkdir -p /etc/apt/keyrings/
sudo sh -c 'curl -fsSL https://artifacts.chirpstack.io/packages/chirpstack.key \
    | gpg --dearmor > /etc/apt/keyrings/chirpstack.gpg'
```

`/etc/apt/sources.list.d/chirpstack.sources`:

```
Types: deb
URIs: https://artifacts.chirpstack.io/packages/4.x/deb
Suites: stable
Components: main
Signed-By: /etc/apt/keyrings/chirpstack.gpg
```

```bash
sudo apt update
sudo apt install chirpstack chirpstack-gateway-bridge
```

Peka ChirpStack mot Mosquitto. I v4 heter sektionen `[integration]` (singular). Flytta också webbgränssnittet från standardporten 8080, som loralarms webbapp använder (steg 8):

```toml
# /etc/chirpstack/chirpstack.toml
[api]
  bind = "0.0.0.0:8081"

[integration]
  enabled = ["mqtt"]

  [integration.mqtt]
    server = "tcp://localhost:1883/"
    json = true
```

```bash
sudo systemctl enable --now mosquitto chirpstack
sudo systemctl restart chirpstack   # läser in den ändrade konfigurationen om tjänsten redan kördes
sudo journalctl -u chirpstack -f
```

Öppna `http://<serverns-ip>:8081` och logga in med `admin` / `admin` – byt lösenord direkt.

Använd ett starkt lösenord för databasrollen `chirpstack` också (inte `chirpstack` som i exemplet ovan), och nå webbgränssnittet via VPN:t/tunneln eller HTTPS i stället för okrypterad HTTP på ett obetrott nät.

Byter du databaslösenordet måste du också uppdatera `dsn` under `[postgresql]` i `/etc/chirpstack/chirpstack.toml` till `postgres://chirpstack:<lösenord>@localhost/chirpstack?sslmode=disable` – annars når ChirpStack inte databasen. (`setup.sh` gör båda automatiskt: genererar ett starkt lösenord i `/etc/loralarm/setup-secrets.env` och skriver in det i DSN:en.)

## 3. Gateway

Två vanliga uppsättningar:

**A. Gatewayn skickar UDP till servern** (vanligast med fabriksfirmware):

```toml
# /etc/chirpstack-gateway-bridge/chirpstack-gateway-bridge.toml
[backend]
  type = "semtech_udp"
  [backend.semtech_udp]
    udp_bind = "0.0.0.0:1700"

[integration.mqtt]
  event_topic_template = "eu868/gateway/{{ .GatewayID }}/event/{{ .EventType }}"
  command_topic_template = "eu868/gateway/{{ .GatewayID }}/command/#"
```

Ställ in gatewayn på serverns IP-adress och port 1700 (Semtech UDP packet forwarder). (`setup.sh` sätter ämnesmallarna ovan automatiskt från `GATEWAY_REGION`, standard `eu868`.)

**B. Gatewayn kör MQTT-forwarder själv** (t.ex. en gateway med ChirpStack Gateway OS): peka den mot serverns Mosquitto med samma `eu868/gateway/#`-topics. Mosquitto 2 tar som standard bara emot lokala anslutningar, så ge gatewayn en egen lyssnare med inloggning, helst på VPN-adressen (behåll den lokala lyssnaren öppen för ChirpStack och loralarm-tjänsten):

```
# /etc/mosquitto/conf.d/gateway.conf
per_listener_settings true

listener 1883 localhost       # både IPv4- och IPv6-loopback (ChirpStack ansluter till tcp://localhost:1883)
allow_anonymous true

listener 1883 10.8.0.1          # serverns VPN-adress
allow_anonymous false
password_file /etc/mosquitto/passwd
acl_file /etc/mosquitto/gateway.acl
```

```bash
sudo mosquitto_passwd -c /etc/mosquitto/passwd gateway
sudo systemctl restart mosquitto
```

Starta WireGuard före Mosquitto – annars kan VPN-lyssnaren inte binda sin adress.

Skriv ACL:en för användaren `gateway` utifrån `server/deploy/mosquitto.acl.example` (blocket `user gateway` sist i filen).

Kontrollera att det kommer in paket:

```bash
mosquitto_sub -t 'eu868/gateway/#' -v
```

### Säkerhet: skydda länken från gatewayn

LoRaWAN-payloaden är krypterad end-to-end mellan enhet och ChirpStack, men länken från
gatewayn till servern är det inte: Semtech UDP (port 1700) och okrypterad MQTT skickar
metadata och inkapslade paket i klartext. Rekommenderad uppsättning:

- **Kör ett VPN från gatewayn till servern.** Många gateways kan agera VPN-klient
  (WireGuard eller OpenVPN). Tunneliera gateway-trafiken till servern och skicka UDP 1700
  eller MQTT endast inuti tunneln – då behöver ingen gateway-port vara öppen mot internet
  eller betrodd på LAN:et.
- **Exponera inte ChirpStack, Mosquitto eller port 1700 direkt mot internet.** Om VPN inte
  är möjligt: använd MQTT över TLS med användarnamn och lösenord som minimum, och sätt
  brandväggsregler så att bara gatewayn och tjänsten når portarna.
- **Begränsa command-topic:en.** Downlinks kan ändra enhetsinställningar, så bara
  loralarm-tjänsten (och du) får publicera till `.../command/#` – se ACL-exemplet i
  `server/deploy/mosquitto.acl.example`.
- **Härda värdarna:** SSH-nycklar i stället för lösenord, automatiska säkerhetsuppdateringar
  och ändra standarduppgifterna på gatewayn.

Ett VPN ger också en privat adressplan för gatewayna, vilket gör brandväggsreglerna och
ACL:erna ovan mycket enklare.

## 4. Applikation, enhet och codec

Skapa i ChirpStack: *tenant* → *application* → *device-profile* → *device* (OTAA, med DevEUI och AppKey från enheten).

Device-profilens namn används av loralarm-tjänsten som enhetens `family` (steg 5), så stava det exakt, t.ex. `Dragino Switch LDS02`.

Codecen översätter payloaden till mätvärden. Färdiga codecs för de testade enheterna ligger i [server/chirpstack/codecs](https://github.com/tompatulpan/loralarm.org/tree/main/server/chirpstack/codecs) – klistra in dem i device-profilen under *Codec*. Se även [testade enheter](/testadeenheter/).

```bash
# följ en enhets uplinks live
mosquitto_sub -t 'application/+/device/+/event/up' -v
```

## 5. loralarm-tjänsten

```bash
sudo useradd -r -d /opt/loralarm -s /usr/sbin/nologin loralarm
sudo git clone https://github.com/tompatulpan/loralarm.org.git /opt/loralarm/loralarm.org
sudo chown -R loralarm:loralarm /opt/loralarm
sudo -H -u loralarm git config --global --add safe.directory /opt/loralarm/loralarm.org

cd /opt/loralarm/loralarm.org/server/python
sudo -u loralarm python3 -m venv .venv
sudo -u loralarm .venv/bin/pip install -r requirements.txt -r requirements-web.txt
```

Konfigurationen är en JSON-fil med en post per enhet – utgå från `devices.example.json`:

```json
"devices": {
  "0102030405060708": {
    "name": "Dörr 1",
    "family": "Dragino Switch LDS02",
    "ntfy_topic": "larm-demo"
  }
}
```

Token och nycklar läggs i `/etc/loralarm/loralarm.env` (mall: `server/deploy/loralarm.env.example`), aldrig i git.

Se till att `/etc/loralarm/loralarm.env` bara kan läsas av root och gruppen `loralarm` (`chmod 640`, ägare `root:loralarm`). För `mqtt.pass` räcker `600` med ägare `loralarm` (så skapar `setup.sh` den) – tjänsten kör som `loralarm` och behöver ingen root-åtkomst.

```bash
sudo cp ../deploy/loralarm.service /etc/systemd/system/
# redigera enheten först (se nedan) och skapa devices.json, mqtt.pass och miljöfilen
sudo systemctl daemon-reload
sudo systemctl enable --now loralarm
journalctl -u loralarm -f     # "service running", sedan en rad per uplink
```

Har du kört `setup.sh` är enheten redan skriven och aktiverad men inte startad – starta den när `devices.json` och token är ifyllda. Vid manuell installation, redigera `/etc/systemd/system/loralarm.service` innan du startar tjänsten: mallen utgår från en annan katalogstruktur. Sätt `WorkingDirectory=/opt/loralarm/loralarm.org/server/python`, peka `ExecStart` på `/opt/loralarm/loralarm.org/server/python/.venv/bin/python3`, byt adressen i `--mqtt` och `--ntfy-url` till din egen server, sätt `--static` till `/opt/loralarm/loralarm.org/PWA/web`, sätt `--web-host` till `127.0.0.1` (eller LAN-adressen, se steg 8), ta bort `--web-insecure-cookie` om du inte kör vanlig HTTP på ett LAN och ändra `ReadOnlyPaths` till `/opt/loralarm`. Skapa `/etc/loralarm/devices.json` och `/etc/loralarm/mqtt.pass` samt `/var/lib/loralarm` som ägs av `loralarm`.

Mer detaljer: [server/python/README.md](https://github.com/tompatulpan/loralarm.org/blob/main/server/python/README.md) och driftsättningsguiden i `server/deploy/`.

## 6. ntfy

```bash
sudo mkdir -p /etc/apt/keyrings
sudo curl -L -o /etc/apt/keyrings/ntfy.gpg https://archive.ntfy.sh/apt/keyring.gpg
sudo apt install apt-transport-https
echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/ntfy.gpg] https://archive.ntfy.sh/apt stable main" \
    | sudo tee /etc/apt/sources.list.d/ntfy.list
sudo apt update && sudo apt install ntfy
sudo systemctl enable --now ntfy
```

```yaml
# /etc/ntfy/server.yml
base-url: "https://ntfy.example.org"

# krävs för push på iOS: ntfy går då via ntfy.sh
upstream-base-url: "https://ntfy.sh"
```

```bash
sudo systemctl restart ntfy
curl -d "Test från LoRaLarm" https://ntfy.example.org/larm-demo
```

ntfy behöver ett eget värdnamn (PWA:n i steg 8 använder ett annat), kopplat till ntfys port i tunnelkonfigurationen nedan.

Kontrollera vilken port ntfy lyssnar på (`ss -tlnp | grep ntfy` – Debian-paketet använder port 80 som standard) och peka tjänstens `--ntfy-url` dit; `setup.sh` detekterar porten automatiskt.

Som standard har ntfy ingen åtkomstkontroll – vem som helst som når servern kan publicera till eller prenumerera på dina topics. Slå på autentisering med ACL:er (`auth-file` i `server.yml`), eller låt ntfy bara vara nåbart via VPN:t/tunneln.

Appen och prenumerationer: se [ntfy](/ntfy/).

## 7. Pushover

Skaffa konto på [pushover.net](https://pushover.net/), skapa en applikation och lägg nycklarna i miljöfilen:

```
LORALARM_PUSHOVER_USER=<din user key>
LORALARM_PUSHOVER_TOKEN=<app-token>
```

Se [Pushover](/pushover/) för appen i telefonen.

## 8. HTTPS och PWA

Statuspanelen fungerar över vanlig HTTP på ditt eget LAN; push i webbläsaren och installation på hemskärmen kräver HTTPS. Lägg till tunneln när du vill ha push eller åtkomst utifrån LAN:et – enklast är en Cloudflare Tunnel mot tjänstens port 8080. Med cloudflared på samma värd kan tjänsten ligga kvar på `127.0.0.1` (standard i `setup.sh`); körs tunneln på en annan maskin, bind tjänsten till serverns LAN-adress med `--web-host <lan-ip>` (aldrig `0.0.0.0`) och peka ingress dit:

```yaml
# ~/.cloudflared/config.yml
tunnel: <tunnel-id>
credentials-file: /home/<användare>/.cloudflared/<tunnel-id>.json

ingress:
  - hostname: larm.example.org       # PWA / statuspanel
    service: http://127.0.0.1:8080
  - hostname: ntfy.example.org       # ntfy (kontrollera porten, steg 6)
    service: http://127.0.0.1:80
  - service: http_status:404         # obligatorisk catch-all, måste vara sist
```

ChirpStacks webbgränssnitt (port 8081) är avsiktligt inte routat här – lägg till ett tredje värdnamn som pekar på `http://127.0.0.1:8081` om du vill ha det bakom tunneln också.

Starta tjänsten med `--web --web-port 8080` (inte 8081 – den används av ChirpStack) och generera push-nycklarna en gång:

```bash
cd /opt/loralarm/loralarm.org/server/python
sudo -u loralarm .venv/bin/python3 -m loralarm.vapid
# klistra in LORALARM_VAPID_* i /etc/loralarm/loralarm.env och starta om tjänsten
```

På iPhone: öppna sidan i Safari → *Dela* → *Lägg till på hemskärmen* → *Notiser* → aktivera push. I en vanlig flik kommer ingen push (iOS 16.4+).

Skydda statuspanelen också: skapa webbanvändare (`web_users` i `devices.json`, med token från `LORALARM_WEB_TOKEN_*` i miljöfilen (en variabel per användare, se `loralarm.env.example`)) så att statussen kräver inloggning – annars kan vem som helst som når porten läsa den. Cloudflare Access framför tunneln är ett annat alternativ.

## Uppgradera

```bash
cd /opt/loralarm/loralarm.org
sudo -H -u loralarm git pull --ff-only
sudo -u loralarm server/python/.venv/bin/pip install -r server/python/requirements.txt -r server/python/requirements-web.txt
sudo systemctl restart loralarm
```

`devices.json` och databasen ligger utanför git – kör aldrig `git clean -fdx` i checkouten.

Granska det du hämtar (`git log` / `git diff`) eller peka på en taggad release – ett larmsystem bör inte följa `main` obemärkt.

## Felsökning

- **Inga uplinks:** `journalctl -u chirpstack-gateway-bridge -u chirpstack -f` – stämmer gatewayens serveradress och port?
- **Tjänsten larmar inte:** `journalctl -u loralarm` – familjenamnet i `devices.json` måste matcha en känd familj, annars larmar ingenting.
- **Ingen notis:** `curl -d "test" https://ntfy.example.org/<topic>`; saknas `LORALARM_VAPID_*` släpps alla web push.
- **502 från tunneln:** `ss -tlnp | grep 8080` – lyssnar tjänsten (på adressen cloudflared pekar mot), och används port 8080 inte av något annat?

## Valfritt och legacy

- **Node-RED (legacy):** de första larmflödena byggdes i Node-RED och fungerar fortfarande som parallell väg ([flöden](https://codeberg.org/loralarm/node-red-applications)). loralarm-tjänsten gör i dag samma jobb, så Node-RED behövs bara om du vill bygga flöden visuellt: `bash <(curl -sL https://raw.githubusercontent.com/node-red/linux-installers/master/deb/update-nodejs-and-nodered)` (Node-RED 5 med Node.js 24) – ladda ner och läs skriptet först i stället för att pipa curl direkt till bash.
- **InfluxDB + Grafana:** dashboard för historik är under arbete och inte färdig – dokumenteras här när den är det.
- **Docker Compose i stället för paket:** [ChirpStacks docker-compose](https://www.chirpstack.io/docs/getting-started/docker.html) startar ChirpStack, Mosquitto, PostgreSQL och Redis i ett svep; uppgradera med `docker compose pull`.
