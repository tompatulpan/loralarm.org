/*
Sleep backstop and hardware watchdog for the RAK4631.

Both run from the 32.768 kHz low-frequency clock, which FreeRTOS already keeps running for its
tick (RTC1), so neither starts the high-frequency clock while the device sleeps.
*/

#include "main.h"

/** RTC2 runs at 8 Hz (32768 / 4096), the slowest rate the prescaler allows. */
#define BACKSTOP_PRESCALER 4095
#define BACKSTOP_TICKS (SLEEP_BACKSTOP_S * 8UL)

/**
 * @brief Starts a periodic RTC2 interrupt that wakes the CPU every SLEEP_BACKSTOP_S seconds.
 *
 * FreeRTOS tickless idle wakes the CPU with an RTC1 compare event. If that compare is programmed
 * too close to the counter it may never fire, and then nothing wakes the CPU: no ticks, no
 * software timers, no heartbeat, until some other interrupt arrives or RTC1 wraps (4 h 33 min).
 * Any interrupt ends such a freeze, because FreeRTOS then catches its tick count up from RTC1.
 * This interrupt is that "other interrupt", so a freeze lasts at most SLEEP_BACKSTOP_S seconds.
 */
void startSleepBackstop(void)
{
	NRF_RTC2->TASKS_STOP = 1;
	NRF_RTC2->PRESCALER = BACKSTOP_PRESCALER;
	NRF_RTC2->TASKS_CLEAR = 1;
	NRF_RTC2->CC[0] = BACKSTOP_TICKS;
	NRF_RTC2->EVENTS_COMPARE[0] = 0;
	NRF_RTC2->INTENSET = RTC_INTENSET_COMPARE0_Msk;

	NVIC_SetPriority(RTC2_IRQn, 7);
	NVIC_ClearPendingIRQ(RTC2_IRQn);
	NVIC_EnableIRQ(RTC2_IRQn);

	NRF_RTC2->TASKS_START = 1;
}

extern "C" void RTC2_IRQHandler(void)
{
	if (NRF_RTC2->EVENTS_COMPARE[0])
	{
		NRF_RTC2->EVENTS_COMPARE[0] = 0;
		(void)NRF_RTC2->EVENTS_COMPARE[0]; // read back so the clear has taken effect before returning

		// Waking the CPU is the whole job. The next compare is many counts ahead, so it cannot be missed.
		NRF_RTC2->CC[0] = (NRF_RTC2->COUNTER + BACKSTOP_TICKS) & RTC_COUNTER_COUNTER_Msk;
	}
}

/**
 * @brief Starts the hardware watchdog: the device resets after WATCHDOG_TIMEOUT_S without a feed.
 *
 * The watchdog keeps counting while the CPU sleeps and cannot be stopped once started. It also
 * survives a soft reset, in which case the configuration writes are ignored and only the feed
 * takes effect.
 */
void startWatchdog(void)
{
	NRF_WDT->CONFIG = (WDT_CONFIG_SLEEP_Run << WDT_CONFIG_SLEEP_Pos) | (WDT_CONFIG_HALT_Pause << WDT_CONFIG_HALT_Pos);
	NRF_WDT->CRV = (uint32_t)WATCHDOG_TIMEOUT_S * 32768UL - 1;
	NRF_WDT->RREN = WDT_RREN_RR0_Msk;
	NRF_WDT->TASKS_START = 1;
	feedWatchdog();
}

void feedWatchdog(void)
{
	NRF_WDT->RR[0] = WDT_RR_RR_Reload;
}
