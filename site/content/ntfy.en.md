---
title: "ntfy"
---

## Push notifications to your phone with ntfy

### Monitoring from a mobile phone

To make full use of this information you need to know which [server address] and [Topic] to use.

**Install ntfy**

- iPhone App Store - [here](https://apps.apple.com/us/app/ntfy/id1625396347)
- Android F-Droid - [here](https://f-droid.org/packages/io.heckel.ntfy/)
- Android Google Play - [here](https://play.google.com/store/apps/details?id=io.heckel.ntfy)

---

**iPhone settings**

> Note that ntfy on iOS relies on the ntfy.sh upstream server for push (see `upstream-base-url` on the [installation page](/en/installation/)) and can therefore be less reliable. [Pushover](/en/pushover/) is a more stable alternative on iPhone for now.

- Open the ntfy app
- Set the default server: choose Settings at the bottom of the app -> Default server -> [server address]
- Subscribe to alarms: choose Notifications at the bottom of the app -> tap the plus sign (+) at the top right -> enter [Topic] -> tap Subscribe
- You will now receive alerts and information under each "Topic", plus push notifications for them.

---

**Android settings**

- Open the ntfy app
- Set the default server: tap the three dots at the top right -> choose Settings -> Default server -> [server address]
- Subscribe to alarms: Notifications -> tap the plus sign (+) -> enter [Topic] -> tap Subscribe
- You will now receive alerts and information under each "topic", plus push notifications for them.

---

**Browser settings**

Alt. 1

- Go to [server address]
- Subscribe to alarms: tap + Subscribe to topic -> enter [Topic] -> tap SUBSCRIBE
- Subscribe to information: tap + Subscribe to topic -> enter [Topic] -> tap SUBSCRIBE

Alt. 2

- Type https://[server address]/[Topic] directly in the address bar, e.g. https://example-server.com/topic1

---

**TIP!** Clear all messages (iPhone and Android)

1. Open ntfy
2. Choose the subscription you want to clear
3. Tap the menu at the top right ...
4. Tap Clear all notifications
5. Tap Delete Permanently

Clear messages (browser)

1. Go to [server address]
2. Choose the menu (three vertical dots) for the subscription you want to clear.
3. Choose Clear all notifications

---

ntfy manual: https://docs.ntfy.sh/subscribe/phone/
