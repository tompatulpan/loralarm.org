---
title: "About LoRaLarm"
date: 2026-12-20
---


*(Last updated 2026-12-20)*

LoRaLarm is an open and free alarm system – an IoT solution built on LoRaWAN. It is developed by people in their spare time, with open and free software (and hardware) and without a profit motive: anyone can set up the system, review the code and help with improvements. The advantages are low cost, design flexibility, transparency and collaboration.

All code is openly available on [GitHub](https://github.com/tompatulpan/loralarm.org).

More about [open source](https://en.wikipedia.org/wiki/Open_source) and [IoT](https://en.wikipedia.org/wiki/Internet_of_things) here.

## What is LoRaLarm trying to solve?

A complete set of hardware and software for easily setting up an IoT network with LoRaWAN that can be used for different types of monitoring and control, without depending on commercial solutions.

## Some facts about the project

- The project started in the winter of 2023–2024.
- The project is under active development in 2026.
- In 2024, successful field tests of a new proactive theft-protection system were carried out in an association. The system has now entered the production phase.
- The system is built on LoRa devices and one or more shared base units.
- Communication between the LoRa devices and the base unit takes place by radio.
- The range is from a few hundred metres to several kilometres depending on conditions – with one or more base units up to about 15 km in favourable conditions.
- LoRa devices can run on battery power for long periods without battery replacement or charging (typically several years).

{{< gallery >}}
![Gateway (base unit) and a few different LoRa devices](/images/sensorgateway.jpg)
![Sensor mounting on an outboard motor](/images/montagemotor.jpg)
{{< /gallery >}}

## What is LoRaWAN?

LoRaWAN is a long-range, low-power communication network used for the Internet of Things (IoT). Here is a short description of the most important components:

![Signal flow from LoRa devices via a gateway to ChirpStack, which writes decoded fields to InfluxDB (visualised by Grafana) and publishes uplinks via MQTT; the loralarm Python service evaluates alarms, logs to SQLite and sends push notifications to the phone, and Grafana can also alert the phone; Node-RED listens to the same feed as the older parallel path](/images/loralarm-flow.svg "wide")

### Sensors

LoRaWAN sensors, also called nodes or end devices, collect data from their surroundings. They can measure anything from temperature and humidity to motion and water levels. A complete home-built RAK3172 sensor costs about €36 today.

**The LoRa device (the sensor) can consist of the following:**

- LoRa module (868 MHz)
- Some kind of sensor, e.g. temperature or motion
- Software
- Battery
- Enclosure

### Base unit (gateway)

The base unit acts as a bridge between the sensors and the network server. It receives radio signals from the sensors and forwards them to the server via the internet (Ethernet, WiFi or mobile network). A single base unit can handle thousands of sensors and cover large areas, up to about 15 km depending on the environment. A gateway costs about €90 today.

### Server

The network server is the heart of the LoRaWAN system. It handles all data communication, security and network optimisation. The server receives data from the base units, processes it and passes it on to the application server.

### Users

End users get access to the processed data via the application server. This can happen through a web interface, a mobile app or other platforms depending on the specific application. Users can monitor, analyse and act on the information to optimise different processes in for example smart cities, industry or agriculture. The system enables efficient monitoring and control of large IoT networks with low energy consumption and long range, which makes it ideal for many modern applications.

## Easy to get started with LoRaLarm as an end user

### Step 1: Activate and install

Start by registering the LoRa device in the network server (ChirpStack). This is the starting point for your smart monitoring system. Then place the LoRa device strategically for optimal coverage.

### Step 2: Real-time monitoring

Get direct access to important information through:

- **Alarms and data in real time:** Receive alarms and data directly on your mobile or computer. This enables quick reactions to critical events.
- **Status panel:** Monitor the system in real time via an intuitive "dashboard". Visualise data from different sensors to get a complete picture of the situation.

{{< gallery >}}
![Status panel](/images/statuspanel02.png)
![Push notifications on a phone](/images/pushnotiser2.jpg)
<!-- Commented out for now:
![Push notifications on a phone](/images/pushnotiser.png)
![Push notifications on a phone](/images/screenshot20260612171005.png)
-->
{{< /gallery >}}

### More possibilities…

LoRa technology is available to everyone from hobby enthusiasts to small businesses and larger organisations, enabling innovative solutions in a wide range of application areas:

- Create one or more larger areas with more base units/gateways.
- Integrate with The Things Network.
- Integrate with Home Assistant.
- With a portable base unit, devices can be used during for example a trip.
- The choice of sensors is very flexible – anything from temperature to GPS tracking is possible.
- Monitor cars, boats, bicycles, outboard motors, doors and windows, water leakage, the garden (irrigation), power outages, fire, battery status, temperature, storage cellars, electricity meters etc.
- Control external equipment such as lighting, refrigerators, fans, heating etc.

Want to know more or help out? Contact via [GitHub](https://github.com/tompatulpan/loralarm.org) until the email link is in place. <!-- TODO: add email address/link -->
