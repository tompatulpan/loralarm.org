# The fleet row (sensor badge) — structured definition

Source of truth for how a device row is drawn in the Status view. Applies to **both themes**
(Standard and Status panel view): same content, same rules, different scale/typography.
Reference sketch: `PWA/docs/pwa-mockup-v2.html` (boxes 1 and 2). The class names below are
the sketch's (`row2`/`led`/`nm`/`pill`/`rd`/`sig`).

## Zone map

```
         Z0            Z1          Z2: .nm                    Z3: .pill
         ┌3px┐        ┌────┐
ROW 1:   │   │  .led  │  name  <small>· group</small>    <span class="pill …">
         │   │        └────┘
ROW 2:   │   │            .rd — <span class="temp"> · <span class="bat"> ─ <span class="sp"> ─ last seen — <span class="sig">
         └───┘                                                                    ▲
                                                                                  Z5 (last element in .rd)
```

Two text rows, always. No content ever wraps — overflow becomes `…` (ellipsis).

## Zones

### Z0 — Severity bar (the row's left edge)

**Placement:** no box of its own — it is the row's **outer left edge**, a 3 px wide
vertical bar spanning the row's full height, drawn *before* Z1 (the LED/icon).
Implemented as `border-left: 3px solid` on the row. The 3 px are **always
reserved** (the bar is transparent in the normal state) — nothing moves when an
alarm arrives, the row only changes colour in place. The severity bar pairs with
a faint background tint across the whole row; together, problem rows are visible
peripherally, without being read.

| State | Z0 bar | Row background tint | Everything else that follows |
|---|---|---|---|
| normal | transparent (invisible) | none | LED green, pill OK |
| warning | amber | `rgba(251,191,36,.05)` | LED amber, warning pill |
| active alarm | red | `rgba(248,113,113,.06)` | LED red + blink, alarm pill |

```
── NORMAL ────────────────────────────     ─── ALARM (same DOM, other classes) ───
<div class="row2">                         <div class="row2 alarm-r">
│ ┊  border-left: 3px transparent          █   border-left: 3px var(--red)
│ ┊  (3 px always reserved —               █   background: rgba(248,113,113,.06)
│ ┊   nothing moves)                       █
│ ●  .led                → green           █ ● .led            → red, blink 1.4 s
│    .nm + small         → unchanged       █   .nm + small      → unchanged
│    .pill               → .pill.ok  "OK"  █   .pill            → .pill.alarm "TILTLARM"
│    .rd:                →                 █   .rd:             →
│      .temp · .bat      → muted/teal      █     .temp · .bat   → unchanged
│      .sp  (spacer)                       █     .sp
│      last-seen span    → muted           █     last-seen span  → muted
│      .sig i.on ×N      → bars            █     .sig i.on ×N   → bars
</div>                                     </div>

Warning is `.warn-r` (amber bar + .05 tint, `.pill.warn`); a disarmed
device is `.dim` (row opacity .6, `.led` grey, `.pill.off`).
```

In the Standard theme (separate cards) the bar is drawn on the card's left edge; in
the Status panel view on the row edge inside the shared panel.

### Z1 — Status indicator (the left-hand "icon")

| | Standard | Status panel view |
|---|---|---|
| Element | icon box 34×34, kind icon (Lucide): sensor=disk, door=door, water=droplet, button=circle | glowing LED, 9–10 px |
| Background | `#1c2430`, radius 9 px | none (glow via box-shadow) |
| Colour | `currentColor` (theme text) | worst state: **ok** green · **warn** amber · **alarm** red + blink 1.4 s · **off** grey `#3a4654` |
| Vertical | centred across rows 1–2 | aligned with the name (row 1) |

### Z2 — Identity (row 1 left)

| Element | Content | Source (API) |
|---|---|---|
| name | device name, mono in the status panel view, sans (bolder) in standard | `name` |
| group | `· grupp` in smaller/muted grey, **only if the group exists** | `group` |
| no push | `· ingen push` in grey, only when the user has turned off PWA push for the device (per account; ntfy/Pushover are not affected) | `following` |
| Tight | the name is truncated **first** with `…`; the group and no-push texts are hidden rather than the name being cut | — |

**Replaced in v2:** the "🛡 larm på" chip is gone (armed is the normal state). Disarmed
time is shown in the pill (Z3) instead. The family row (ROW 3 in the old layout) is gone
— the group lives here.

### Z3 — Status pill (row 1 right)

Priority (first match wins):

| Priority | Pill | Colour | Source |
|---|---|---|---|
| 1 | active alarm: the label in capitals, e.g. `DÖRRLARM`, `TILTLARM` | red | `active[]` + `state.alarms` |
| 2 | recently cleared alarm (pulse): label + `· time` | red | `state.recent[]` |
| 3 | `INGEN KONTAKT` (stale alarm active) | red | `active[]: "stale"` |
| 4 | disarmed alarm: `AV · HH:MM` with a bell-off icon in the status panel view | muted/grey | `armed: false` + `armed_until` |
| 5 | otherwise `OK` | green | — |

`white-space: nowrap`, `max-width` with ellipsis as the last resort. For a disarmed
device without `armed_until` ("tills vidare"): just `AV`.

### Z4 — Measurements (row 2)

Grouped left: `temp` `·` `battery` — then a flex spacer — `last seen`.

| Element | Format | Colour | Source |
|---|---|---|---|
| temperature | `3.8°C` (one decimal, no space between value and unit); `—` if missing | teal (status panel) / blue (standard); colour only as a signal value | `temperature` |
| battery | `[batt icon] 2.94V · 57%` — icon (Lucide battery, 14 px) in front; the percentage is always included when available. `—` if no battery is reported | muted normally; **amber when `battery_pct < 20`**; red on `battery_empty` | `battery_voltage`, `battery_pct` |
| last seen | `1 min` · `5 min` · `2 h` · `3 d` (short forms; never wrapped) | muted normally; **red when > 24 h** | `last_seen` |
| colour principle | "Colour only when something is wrong" — normal values should not scream | | |

### Z5 — Signal (row 2 right)

4 bars, 4 px wide, heights 5/8/11/14 px.

| Rule | Value |
|---|---|
| lit bars (RSSI) | ≥ −60 → 4 · ≥ −80 → 3 · ≥ −100 → 2 · otherwise 1 |
| colour (SNR, worst case) | `snr ≥ 5` teal/green · `snr ≥ 0` amber · `snr < 0` red (RSSI thresholds when SNR is missing: ≥ −80 ok, ≥ −100 warn) |
| unlit bars | line colour |
| tooltip | `RSSI −62dBm · SNR 9.1dB` (hover/pause) |
| icon missing | no signal meter at all when `rssi: null` (the element is not rendered) |

## Row level

| Rule | Value |
|---|---|
| height | exactly 2 text rows (~64 px total), `padding 11px 16px` |
| dim | disarmed device: the whole row `opacity .6` **and** a grey Z1 LED |
| sorting | 1) rows with alarm/warning first 2) then name (v2: "alarms first") |
| click target | the whole row ≥ 44 px, navigates to the device detail |

## Theme differences — summary

| Zone | Standard | Status panel view |
|---|---|---|
| Z1 | icon box 34×34 | LED 9 px, state-coloured (red = blink) |
| Z2 name | sans, 600, .82rem | mono, 400, 13 px |
| Z3 pill | filled pill (green/red/… more solid) | outline pill with tinted background, mono 10–11 px |
| Z4 colour signals | blue temp, amber low battery | teal temp, amber low battery |
| Z5 bars | 3 px wide, green/yellow/red | 4 px wide, teal/amber/red |
| background | separate cards with box/border | the rows sit in ONE ultra panel (`#fleet`), separated by hairlines |
| Z0 | (v2) edge bar on the card edge | edge bar on the row edge, more visible against the panel |

## Data sources

Everything from `GET /api/devices` (per row) + `GET /api/state` (global, for recent):
`name, family, kind, group, temperature, battery_voltage, battery_pct, rssi,
snr, last_seen, armed, armed_until, active[], following`.
