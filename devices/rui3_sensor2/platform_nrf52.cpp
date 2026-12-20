/**
 * @file platform_nrf52.cpp
 * @brief Platform implementation for RAK4631 / RAK4631-R (nRF52840).
 *
 * Compiled only for nRF52840 targets. All MCU-specific code for this
 * platform lives here; the rest of the application is device-agnostic.
 *
 * Battery sensing — Mode B (VBAT > VDDA, LDO present on RAK19007/RAK19003):
 *   The SAADC reads the WB_A0 voltage divider pin to measure true VBAT.
 *   nRF52840 SAADC: internal reference 0.6 V, gain 1/6 -> full scale = 3.6 V.
 *   BAT_ADC_DIVIDER absorbs both the hardware resistor ratio and the SAADC
 *   reference offset (empirically calibrated; see constant comment below).
 *
 * Power:
 *   The SAADC is NOT left enabled. analogRead() goes through udrv_adc_read() ->
 *   uhal_adc_read(), which calls nrf_drv_saadc_uninit() -> nrf_saadc_disable()
 *   after every single conversion (rak_rui/nrf52 core,
 *   component/core/mcu/nrf52840/uhal/uhal_adc.c), and api.system.bat.get()
 *   takes the same path. There is no ADC-idle floor to clear, so
 *   platform_pre_sleep() has nothing to do here. Read-only check when chasing
 *   sleep current: NRF_SAADC->ENABLE is 0 before sleep entry.
 *
 * BLE:
 *   This image is a BLE product runtime: the SoftDevice is enabled at boot and
 *   never disabled again. uhal_stop_ble() (uhal_ble.c) only stops advertising
 *   and disconnects — it does not turn the stack off — so api.ble.stop() and
 *   api.ble.advertise.stop() leave the SoftDevice running. That, not the
 *   application, is the structural difference to a non-Bluetooth Arduino
 *   sketch, which runs without a SoftDevice at all.
 *   platform_ble_start() advertises for 30 s at boot: without it the stack is
 *   left half-initialised (~440 uA), and api.ble.advertise.stop() is broken in
 *   this build (it lands in the same state), so the RUI3 timeout is what ends
 *   the window. Advertising runs at APP_ADV_INTERVAL = 100 ms and is the
 *   expensive state; an idle SoftDevice costs only a few uA. platform_ble_rearm()
 *   bounds the timeout-less restart the stack does after every TX to 1 s.
 *   Measure with a scope or PPK2 — advertising shows as periodic spikes, not as
 *   a flat offset — while joined, more than 60 s after boot and after the last
 *   uplink (the 255 s rejoin retry of an unjoined node inflates the average).
 */

// Guard on the CMSIS device define set by the nRF52840 board package.
// NRF52840_XXAA is always defined by the nRF52840 CMSIS headers and is never
// present in the STM32WLE5 toolchain.
#if defined(NRF52840_XXAA)

#include "app.h"
#include "platform.h"

// ── Private constants ─────────────────────────────────────────────────────────
// nRF52840 SAADC internal reference: 0.6 V, gain 1/6 -> full scale 3.6 V.
static const float SAADC_VREF_V = 3.6f;

// Voltage divider calibration for RAK4631-R + RAK19003/RAK19007.
// BAT_ADC_DIVIDER absorbs both the resistor ratio and the SAADC reference offset
// (effective full-scale ~2.73 V in RUI3, not the nominal 3.6 V).
// Calibration procedure: new_divider = current_divider * (code_reading / multimeter_V)
// Last cal: multimeter=4.07 V, code=3.79 V @ 0.63 -> 0.63*(3.79/4.07) = 0.587
static const float BAT_ADC_DIVIDER = 0.587f;

// WB_A0 pin for the voltage divider input.
static const uint8_t BAT_ADC_PIN = WB_A0;

// Number of SAADC samples per reading (odd; the median is used), 2 ms apart.
static const uint8_t BATTERY_SAMPLES = 5;

// Boot-time battery critical threshold (mV). 2.8 V = deeply discharged LiPo.
static const uint16_t BATT_CRITICAL_MV = 2800;

// Sleep-current notes for this platform (RAK4631-R, RUI3 BSP 4.3.0):
//   - The RUI3 ADC driver disables the SAADC after every read, so nothing here
//     writes NRF_SAADC->ENABLE: it would be redundant at best and trips the
//     driver's state machine at worst.
//   - uhal_gpio_suspend() reconfigures no pin in this BSP (its
//     nrf_gpio_cfg_default() call is commented out), so floating WisBlock lines
//     need no parking here — unlike STM32WLE5, which needs the INPUT_PULLDOWN
//     parking in platform_stm32.cpp.

// ── API implementation ────────────────────────────────────────────────────────

void platform_init(void)
{
    // Serial6 is the BLE/AT UART on RAK4631-R. Must be initialised before any
    // MYLOG call because the nRF52 MYLOG macro writes to Serial6.printf().
    Serial6.begin(115200, RAK_AT_MODE);

    // Full 12-bit ADC range for accurate battery reads.
    analogReadResolution(12);

    // Configure WB_A0 as input for the voltage divider.
    pinMode(BAT_ADC_PIN, INPUT);

    // Enable WisBlock sensor power rail (RAK19007 / RAK19003).
    // Not present on RAK3172 eval board or RAK19009.
    pinMode(WB_IO2, OUTPUT);
    digitalWrite(WB_IO2, HIGH);
}

float platform_battery_get(void)
{
#if MY_DEBUG > 0
    // Debug-only comparison read. api.system.bat.get() triggers an extra SAADC
    // acquisition — skip it in production to avoid the redundant enable/disable cycle.
    float rui3_bat = api.system.bat.get();
    MYLOG("BATT", "nRF52 ModeB: SAADC_VREF=%.1fV DIV=%.3f rui3=%.3fV",
          SAADC_VREF_V, BAT_ADC_DIVIDER, rui3_bat);
#endif

    // Set 12-bit resolution immediately before reads. The RUI3 stack resets
    // analogReadResolution internally (e.g. during api.system.bat.get() for ADR
    // battery reporting), so setting it once in platform_init() does not survive
    // to subsequent calls.
    analogReadResolution(12);
    analogRead(BAT_ADC_PIN);  // warm-up: charge S&H capacitor
    float samples[BATTERY_SAMPLES];
    for (uint8_t i = 0; i < BATTERY_SAMPLES; i++) {
        delay(2);  // allow S&H capacitor to fully recharge between samples
        uint16_t raw = (uint16_t)analogRead(BAT_ADC_PIN);
        float vbat = (raw / 4095.0f) * SAADC_VREF_V / BAT_ADC_DIVIDER;
        MYLOG("BATT", "  sample[%u]: raw=%u  VBAT=%.3fV", i, raw, vbat);
        uint8_t j = i;
        while (j > 0 && samples[j - 1] > vbat) {  // insertion sort
            samples[j] = samples[j - 1];
            j--;
        }
        samples[j] = vbat;
    }

    analogReadResolution(10);  // restore RUI3 default

    // Median, not mean: one 10-bit/glitch sample (~1 V) among the reads would drag a mean
    // down towards the critical threshold, but cannot move the median.
    float result = samples[BATTERY_SAMPLES / 2];

#if MY_DEBUG > 0
    MYLOG("BATT", "nRF52 median=%.3fV rui3=%.3fV  cal_check: DIV=%.3f",
          result, rui3_bat, (result / rui3_bat) * BAT_ADC_DIVIDER);
#else
    MYLOG("BATT", "nRF52 VBAT=%.3fV", result);
#endif

    return result;
}

void platform_pre_sleep(void)
{
    // No-op on nRF52840: the RUI3 ADC driver has already disabled the SAADC
    // after the last read, and this BSP reconfigures no GPIO on sleep entry.
    // Kept as the single per-MCU sleep hook (STM32WLE5 clears ADC ADEN here).
}

void platform_ble_start(void)
{
    // Required: completing the SoftDevice init cycle. Without this call the
    // nRF52840 draws ~440 uA continuously. Do NOT call advertise.stop() — it is
    // broken in the current RUI3 build. The RUI3 timeout ends the window after
    // 30 s; advertising (100 ms interval) is the costly part, not idleness.
    api.ble.advertise.start(30);
}

void platform_ble_rearm(void)
{
    // After each LoRaWAN TX the stack restarts advertising without a timeout
    // (uhal_advertising_start(0) sets always_advertise = 1 and re-arms on every
    // ADV_SET_TERMINATED), which leaves the ~440 uA advertise state running.
    // Re-arm with a 1 s auto-stop instead. One second of advertising per uplink
    // is negligible for battery life.
    api.ble.advertise.start(1);
}

uint16_t platform_batt_critical_default_mv(void)
{
    return BATT_CRITICAL_MV;
}

#endif // NRF52840_XXAA
